"""
Trabalhador em segundo plano da caixa de entrada do WhatsApp (tabela whatsapp_eventos).

O webhook só grava a mensagem na caixa e acorda este trabalhador; aqui, um evento por vez:
pendente -> processando (agente em thread) -> a_enviar -> concluido (texto e resposta anulados).

Falhas em fases separadas:
- processamento: no máximo 1 nova tentativa e depois 'erro';
- envio: até 3 tentativas com espera crescente, SEM reexecutar o agente (evita duplicar
  lançamentos financeiros e leads); esgotadas, 'erro'.
Na subida, eventos 'processando' voltam a 'pendente' e eventos 'a_enviar' seguem no envio.

Nenhum log contém texto de mensagem, resposta, número completo, payload ou token.
"""

import asyncio
import os
import time
from datetime import datetime, timedelta, timezone
from time import monotonic

from src.config.business_config import MENSAGEM_APENAS_TEXTO
from src.core.agent import atender_limite_diario, processar_mensagem
from src.core.limite_diario import limite_excedido
from src.core import retencao
from src.db import connection
from src.db.models import WhatsAppEvento
from src.integrations import whatsapp_cloud_client as cloud
from src.logs.logger import identificador_conversa, logger
from src.tools.conversation_history import salvar_turno, ultima_mensagem_recebida_em
from src.tools.notifications import notificar_mensagens_com_erro

VARREDURA_SEGUNDOS = 5
MAX_TENTATIVAS_PROCESSAMENTO = 2  # 1 execução + 1 nova tentativa
MAX_TENTATIVAS_ENVIO = 3
ESPERAS_ENVIO_SEGUNDOS = (2, 5)  # espera crescente entre as tentativas de envio

# Alerta ao dono quando um evento termina em 'erro': no máximo 1 por hora. O limite fica só em memória
# (zera quando o servidor reinicia).
INTERVALO_ENTRE_ALERTAS_SEGUNDOS = 3600
_ultimo_alerta_de_erros: float | None = None

# Retenção da caixa (no máximo 1 limpeza a cada 24 h, limite em memória). A Meta pode reenviar o mesmo evento
# por até 7 dias: um evento NUNCA é apagado com menos de 8 dias. Os eventos 'erro' têm texto e resposta anulados
# cedo (a linha com o wamid fica, para a deduplicação) e são apagados inteiros no mesmo prazo dos concluídos.
RETENCAO_MINIMA_CONCLUIDOS_DIAS = 8
RETENCAO_MINIMA_ERRO_DIAS = 1
RETENCAO_ERRO_DIAS_PADRAO = 7
RETENCAO_CONCLUIDOS_DIAS_PADRAO = 14
INTERVALO_ENTRE_LIMPEZAS_SEGUNDOS = 24 * 3600
_ultima_limpeza: float | None = None

_evento_de_despertar: asyncio.Event | None = None


def acordar_trabalhador() -> None:
    """Chamado pelo webhook depois de gravar a caixa de entrada."""
    if _evento_de_despertar is not None:
        _evento_de_despertar.set()


def recuperar_eventos() -> int:
    """Na subida: eventos 'processando' (interrompidos) voltam a 'pendente'; 'a_enviar' continuam no envio."""
    db = connection.SessionLocal()
    try:
        quantidade = (
            db.query(WhatsAppEvento)
            .filter(WhatsAppEvento.status == "processando")
            .update({"status": "pendente"}, synchronize_session=False)
        )
        db.commit()
        return quantidade
    finally:
        db.close()


def _utc(instante: datetime) -> datetime:
    return instante.replace(tzinfo=timezone.utc) if instante.tzinfo is None else instante.astimezone(timezone.utc)


def _proximo_evento(db) -> WhatsAppEvento | None:
    """Envios em andamento primeiro; depois o 'pendente' mais antigo (por enviado_em e id)."""
    for status in ("a_enviar", "pendente"):
        evento = (
            db.query(WhatsAppEvento)
            .filter(WhatsAppEvento.status == status)
            .order_by(WhatsAppEvento.enviado_em.asc(), WhatsAppEvento.id.asc())
            .first()
        )
        if evento is not None:
            return evento
    return None


def _alertar_mensagens_com_erro() -> None:
    """Avisa o dono (no máximo 1 vez por hora; limite em memória). Roda na thread do trabalhador, fora do event loop."""
    global _ultimo_alerta_de_erros
    agora = monotonic()
    if _ultimo_alerta_de_erros is not None and agora - _ultimo_alerta_de_erros < INTERVALO_ENTRE_ALERTAS_SEGUNDOS:
        return
    _ultimo_alerta_de_erros = agora
    notificar_mensagens_com_erro()


def _encerrar_com_erro(db, evento: WhatsAppEvento, tipo_do_erro: str) -> None:
    evento.status = "erro"
    evento.erro_tipo = tipo_do_erro
    db.commit()
    logger.error(
        f"Evento {evento.wamid} (conversa {identificador_conversa(evento.contato)}) terminou em erro: {tipo_do_erro}"
    )
    _alertar_mensagens_com_erro()


def _dias_de_retencao(nome: str, padrao: int, minimo: int) -> int:
    """Lê a variável (dias); inválida volta ao padrão e abaixo do mínimo é elevada ao mínimo, com aviso."""
    bruto = os.getenv(nome, "").strip()
    try:
        dias = int(bruto) if bruto else padrao
    except ValueError:
        logger.warning(f"{nome} inválida; usando {padrao} dias.")
        return padrao
    if dias < minimo:
        logger.warning(
            f"{nome}={dias} abaixo do mínimo de {minimo} dia(s) (a Meta pode reenviar o mesmo evento por até "
            f"7 dias); usando {minimo}."
        )
        return minimo
    return dias


def limpar_caixa(db, agora: datetime | None = None) -> tuple[int, int]:
    """
    Eventos 'erro' com mais de WHATSAPP_RETENCAO_ERRO_DIAS (padrão 7) têm texto e resposta anulados;
    eventos 'concluido' e 'erro' com mais de WHATSAPP_RETENCAO_CONCLUIDOS_DIAS (padrão 14) são APAGADOS, e esse
    prazo nunca é menor que 8 dias (valores menores são elevados a 8, com aviso). Idade = recebido_em.
    Devolve (anulados, apagados).
    """
    agora = (agora or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(tzinfo=None)
    limite_erro = agora - timedelta(
        days=_dias_de_retencao("WHATSAPP_RETENCAO_ERRO_DIAS", RETENCAO_ERRO_DIAS_PADRAO, RETENCAO_MINIMA_ERRO_DIAS)
    )
    limite_concluidos = agora - timedelta(
        days=_dias_de_retencao(
            "WHATSAPP_RETENCAO_CONCLUIDOS_DIAS", RETENCAO_CONCLUIDOS_DIAS_PADRAO, RETENCAO_MINIMA_CONCLUIDOS_DIAS
        )
    )
    anulados = (
        db.query(WhatsAppEvento)
        .filter(
            WhatsAppEvento.status == "erro",
            WhatsAppEvento.recebido_em < limite_erro,
            (WhatsAppEvento.texto.isnot(None)) | (WhatsAppEvento.resposta.isnot(None)),
        )
        .update({"texto": None, "resposta": None}, synchronize_session=False)
    )
    # concluídos E em erro saem inteiros depois do mesmo prazo (padrão 14 dias, nunca menos de 8): como a Meta só
    # reenvia por até 7 dias, apagar a linha (e o wamid) com 8 dias ou mais não reabre a deduplicação.
    apagados = (
        db.query(WhatsAppEvento)
        .filter(WhatsAppEvento.status.in_(("concluido", "erro")), WhatsAppEvento.recebido_em < limite_concluidos)
        .delete(synchronize_session=False)
    )
    db.commit()
    return anulados, apagados


def _limpar_se_devido() -> None:
    """Roda a retenção no máximo 1 vez a cada 24 horas (limite em memória)."""
    global _ultima_limpeza
    agora = monotonic()
    if _ultima_limpeza is not None and agora - _ultima_limpeza < INTERVALO_ENTRE_LIMPEZAS_SEGUNDOS:
        return
    _ultima_limpeza = agora
    db = connection.SessionLocal()
    try:
        anulados, apagados = limpar_caixa(db)
        retencao.aplicar_retencao(db)  # retenção por prazo dos demais dados pessoais (no mesmo ciclo de 24 h)
    finally:
        db.close()
    if anulados or apagados:
        logger.info(f"Retenção da caixa do WhatsApp: {anulados} evento(s) com dados anulados, {apagados} apagado(s).")


def _fase_processamento(db, evento: WhatsAppEvento) -> None:
    if evento.tentativas_processamento >= MAX_TENTATIVAS_PROCESSAMENTO:
        _encerrar_com_erro(db, evento, "TentativasEsgotadas")
        return

    evento.status = "processando"
    evento.tentativas_processamento += 1
    db.commit()

    try:
        if evento.tipo == "text" and evento.texto:
            resultado = processar_mensagem(db, evento.texto, canal="whatsapp", contato=evento.contato)
        else:
            # mensagem que não é texto: não chama a IA, mas a resposta fixa TAMBÉM conta no teto diário
            qual_limite = limite_excedido(db, evento.contato)
            if qual_limite:
                resultado = atender_limite_diario(db, f"[mensagem do tipo {str(evento.tipo)[:30]}]", evento.contato, qual_limite)
            else:
                # O turno é registrado no histórico (como o agente faz com as de texto) para que a janela de 24 horas
                # conte essa mensagem do cliente.
                salvar_turno(db, evento.contato, "user", f"[mensagem do tipo {str(evento.tipo)[:30]}]")
                salvar_turno(db, evento.contato, "assistant", MENSAGEM_APENAS_TEXTO)
                resultado = {"resposta": MENSAGEM_APENAS_TEXTO}
        if resultado.get("sem_resposta"):
            # teto diário já atingido e o aviso já foi dado: nada a enviar. Encerra o evento como concluído com ZERO
            # tentativas de envio (é assim que a contagem do teto sabe que nenhuma resposta saiu)
            evento.status = "concluido"
            evento.texto = None
            evento.resposta = None
            evento.erro_tipo = None
            db.commit()
            logger.info(f"Evento {evento.wamid} encerrado sem resposta (teto diário, conversa {identificador_conversa(evento.contato)}).")
            return
        resposta = resultado["resposta"]
    except Exception as exc:
        db.rollback()
        evento.erro_tipo = type(exc).__name__
        if evento.tentativas_processamento < MAX_TENTATIVAS_PROCESSAMENTO:
            evento.status = "pendente"
            db.commit()
            logger.warning(f"Falha no processamento do evento {evento.wamid}: {type(exc).__name__}; nova tentativa.")
        else:
            _encerrar_com_erro(db, evento, type(exc).__name__)
        return

    evento.resposta = resposta
    evento.erro_tipo = None
    evento.status = "a_enviar"
    db.commit()


def _fase_envio(db, evento: WhatsAppEvento) -> None:
    conversa = identificador_conversa(evento.contato)
    if not evento.resposta:
        _encerrar_com_erro(db, evento, "SemResposta")
        return

    # a própria mensagem recebida também é do cliente: conta para a janela mesmo que o agente não tenha gravado o turno
    ultima = ultima_mensagem_recebida_em(db, evento.contato)
    candidatos = [_utc(i) for i in (ultima, evento.enviado_em) if i is not None]
    if not cloud.janela_aberta(max(candidatos) if candidatos else None, datetime.now(timezone.utc)):
        _encerrar_com_erro(db, evento, "JanelaFechada")  # texto livre fora da janela de 24 h não é permitido
        return

    while evento.tentativas_envio < MAX_TENTATIVAS_ENVIO:
        evento.tentativas_envio += 1
        db.commit()
        try:
            wamid_resposta = cloud.enviar_texto(evento.contato, evento.resposta)
        except Exception as exc:
            evento.erro_tipo = type(exc).__name__
            db.commit()
            logger.warning(
                f"Falha no envio da resposta do evento {evento.wamid} (conversa {conversa}, "
                f"tentativa {evento.tentativas_envio}/{MAX_TENTATIVAS_ENVIO}): {type(exc).__name__}"
            )
            if evento.tentativas_envio < MAX_TENTATIVAS_ENVIO:
                time.sleep(ESPERAS_ENVIO_SEGUNDOS[min(evento.tentativas_envio - 1, len(ESPERAS_ENVIO_SEGUNDOS) - 1)])
            continue
        evento.status = "concluido"
        evento.texto = None  # dados pessoais não ficam na caixa
        evento.resposta = None
        evento.erro_tipo = None
        db.commit()
        logger.info(f"Evento {evento.wamid} concluído (conversa {conversa}, resposta {wamid_resposta}).")
        return

    _encerrar_com_erro(db, evento, evento.erro_tipo or "EnvioEsgotado")


def _executar_passo() -> bool:
    """Trata UM evento (em thread). Devolve False se não havia nada a fazer."""
    _limpar_se_devido()
    db = connection.SessionLocal()
    try:
        evento = _proximo_evento(db)
        if evento is None:
            return False
        if evento.status == "pendente":
            _fase_processamento(db, evento)
        if evento.status == "a_enviar":
            _fase_envio(db, evento)
        return True
    finally:
        db.close()


async def _loop_trabalhador(despertar: asyncio.Event) -> None:
    global _evento_de_despertar
    try:
        while True:
            try:
                trabalhou = await asyncio.to_thread(_executar_passo)
            except Exception as exc:  # mesmo guarda de erro do backup: nunca derruba a aplicação
                logger.error(f"Falha no trabalhador do WhatsApp: {type(exc).__name__}")
                trabalhou = False
            if trabalhou:
                continue
            try:
                await asyncio.wait_for(despertar.wait(), timeout=VARREDURA_SEGUNDOS)
            except asyncio.TimeoutError:
                pass  # varredura de segurança
            despertar.clear()
    finally:
        _evento_de_despertar = None


def iniciar_trabalhador() -> asyncio.Task:
    """Cria a tarefa do trabalhador (chamar com o event loop rodando, no lifespan) e o evento que a acorda."""
    global _evento_de_despertar
    despertar = asyncio.Event()
    _evento_de_despertar = despertar
    return asyncio.create_task(_loop_trabalhador(despertar))
