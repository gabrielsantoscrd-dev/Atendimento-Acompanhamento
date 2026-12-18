"""
Alertas ao dono do negócio via WhatsApp Cloud API.

Sem isso, o único jeito do dono saber que algo precisa de atenção (um caso escalado, uma falha
do sistema, mensagens sem resposta) é abrir o dashboard manualmente. Todos os alertas passam por
UMA função interna (_enviar_alerta) e o conteúdo NUNCA traz texto, nome nem telefone de cliente:
só um motivo fixo (constantes abaixo) dentro do texto padrão do alerta.

Envio: se a janela de 24 horas do próprio dono estiver aberta (ele escreveu para o número do
negócio nas últimas 24 h), vai texto livre; senão, vai o template de WHATSAPP_TEMPLATE_ALERTA_DONO
(idioma em WHATSAPP_TEMPLATE_IDIOMA, padrão pt_BR) com o motivo como único parâmetro do corpo.

Configuração: OWNER_WHATSAPP_NUMBER (formato internacional, ex: 5511999999999). A janela do dono procura
mensagens recebidas das duas formas do número (com e sem o nono dígito, via variantes_do_numero).
Nenhuma função daqui levanta exceção: falhas vão para o log (só o tipo da exceção e o código do Graph).

Alertas idênticos: o mesmo motivo PARA A MESMA CONVERSA (chave = motivo + identificador curto da conversa; sem
conversa, só o motivo), dentro de 10 minutos (INTERVALO_ENTRE_ALERTAS_IGUAIS_SEGUNDOS), é descartado com um INFO.
Dois clientes diferentes com o mesmo motivo geram dois alertas. O identificador NUNCA vai no texto do alerta.

Teto global: no máximo LIMITE_ALERTAS_POR_HORA (20) alertas comuns por hora por instância. Ao exceder, sai UM único
alerta "há vários atendimentos aguardando" por hora e os demais são descartados. Emergência e crise emocional
NUNCA são descartadas pelo teto (e não contam nele). Todo o controle fica só em memória (zera ao reiniciar).
"""

import os
from datetime import datetime, timezone
from time import monotonic

from dotenv import load_dotenv

from src.core.auth import numero_do_dono, variantes_do_numero
from src.db import connection
from src.integrations import whatsapp_cloud_client as cloud
from src.logs.logger import identificador_conversa, logger
from src.tools.conversation_history import ultima_mensagem_recebida_em

load_dotenv()

MOTIVO_ESCALONAMENTO = "um atendimento aguarda uma pessoa"
MOTIVO_FALHA = "houve uma falha no atendimento automático"
MOTIVO_MENSAGENS_COM_ERRO = "há mensagens que não foram respondidas"
MOTIVO_ALERTA_EMERGENCIA = "um cliente relatou uma possível emergência de saúde"
MOTIVO_ALERTA_CRISE = "um cliente demonstrou sinais de crise emocional"
MOTIVO_ALERTA_VARIOS = "há vários atendimentos aguardando"
MOTIVO_LIMITE_DA_INSTANCIA = "o limite diário de respostas da instância foi atingido"
MOTIVOS_URGENTES = (MOTIVO_ALERTA_EMERGENCIA, MOTIVO_ALERTA_CRISE)  # nunca descartados pelo teto
TEXTO_DO_ALERTA = "Alerta do Funcionário Digital: {motivo}. Abra o painel para ver os detalhes."
IDIOMA_PADRAO_DO_TEMPLATE = "pt_BR"
INTERVALO_ENTRE_ALERTAS_IGUAIS_SEGUNDOS = 10 * 60
LIMITE_ALERTAS_POR_HORA = 20
JANELA_DO_TETO_SEGUNDOS = 3600
_ultimo_envio_por_motivo: dict[tuple[str, str | None], float] = {}  # (motivo, conversa ou None) -> instante
_envios_comuns: list[float] = []  # instantes dos alertas comuns na última hora (conta o teto)
_ultimo_resumo: list[float] = []  # instante do último "há vários atendimentos aguardando" (lista de 0 ou 1)


def _zerar_controles() -> None:
    """Zera todo o controle em memória (usado pelos testes)."""
    _ultimo_envio_por_motivo.clear()
    _envios_comuns.clear()
    _ultimo_resumo.clear()


def _passa_pelo_teto(agora: float, motivo: str) -> str | None:
    """Motivo a enviar (o original, ou o resumo "há vários...") ou None se o alerta deve ser descartado."""
    if motivo in MOTIVOS_URGENTES:
        return motivo  # emergência e crise nunca são descartadas e não contam no teto
    _envios_comuns[:] = [t for t in _envios_comuns if agora - t < JANELA_DO_TETO_SEGUNDOS]
    if len(_envios_comuns) < LIMITE_ALERTAS_POR_HORA:
        _envios_comuns.append(agora)
        return motivo
    if _ultimo_resumo and agora - _ultimo_resumo[0] < JANELA_DO_TETO_SEGUNDOS:
        logger.info(f"Alerta descartado pelo teto de {LIMITE_ALERTAS_POR_HORA} alertas por hora: {motivo}.")
        return None
    _ultimo_resumo[:] = [agora]
    logger.warning(f"Teto de {LIMITE_ALERTAS_POR_HORA} alertas por hora atingido: enviando um único alerta de resumo.")
    return MOTIVO_ALERTA_VARIOS


def _enviar_alerta(motivo: str, contato: str | None = None) -> None:
    """Envia o alerta ao dono (texto livre com a janela aberta, template com ela fechada). Nunca levanta exceção.
    `contato` só chaveia a deduplicação (via identificador curto); nada dele vai no texto."""
    rotulo = "Alerta de emergência" if motivo in MOTIVOS_URGENTES else "Alerta ao dono"
    try:
        agora = monotonic()
        chave = (motivo, identificador_conversa(contato) if contato else None)
        ultimo = _ultimo_envio_por_motivo.get(chave)
        if ultimo is not None and agora - ultimo < INTERVALO_ENTRE_ALERTAS_IGUAIS_SEGUNDOS:
            logger.info(f"Alerta idêntico descartado (menos de 10 minutos desde o último): {motivo}.")
            return
        _ultimo_envio_por_motivo[chave] = agora

        motivo = _passa_pelo_teto(agora, motivo)
        if motivo is None:
            return

        dono = numero_do_dono()
        if not dono:
            logger.error(f"{rotulo} não enviado: variável ausente: OWNER_WHATSAPP_NUMBER.")
            return

        db = connection.SessionLocal()
        try:
            recebidas = [ultima_mensagem_recebida_em(db, variante) for variante in variantes_do_numero(dono)]
            ultima = max((r for r in recebidas if r is not None), default=None)
        finally:
            db.close()

        if cloud.janela_aberta(ultima, datetime.now(timezone.utc)):
            cloud.enviar_texto(dono, TEXTO_DO_ALERTA.format(motivo=motivo))
            return

        template = os.getenv("WHATSAPP_TEMPLATE_ALERTA_DONO", "").strip()
        if not template:
            logger.error(
                f"{rotulo} não enviado: janela de 24 h fechada e variável ausente: WHATSAPP_TEMPLATE_ALERTA_DONO."
            )
            return
        idioma = os.getenv("WHATSAPP_TEMPLATE_IDIOMA", "").strip() or IDIOMA_PADRAO_DO_TEMPLATE
        cloud.enviar_template(dono, template, idioma, [motivo])
    except Exception as exc:
        codigo = getattr(exc, "codigo", None)  # error.code do Graph (WhatsAppAPIError)
        detalhe = f" (código do Graph: {codigo})" if codigo is not None else ""
        logger.error(f"Falha ao enviar o alerta ao dono do negócio: {type(exc).__name__}{detalhe}")


def notificar_escalonamento(pergunta: str | None = None, contato: str | None = None) -> None:
    """Um atendimento foi escalado para uma pessoa. `pergunta` NÃO é usada; `contato` só chaveia a deduplicação."""
    _enviar_alerta(MOTIVO_ESCALONAMENTO, contato)


def notificar_emergencia(contato: str | None = None) -> None:
    """Um cliente relatou uma possível emergência de saúde (trava de emergência). Nunca descartada pelo teto."""
    _enviar_alerta(MOTIVO_ALERTA_EMERGENCIA, contato)


def notificar_crise(contato: str | None = None) -> None:
    """Um cliente demonstrou sinais de crise emocional (trava de emergência). Nunca descartada pelo teto."""
    _enviar_alerta(MOTIVO_ALERTA_CRISE, contato)


def notificar_falha_sistema(erro: str | None = None) -> None:
    """O atendimento automático falhou. O argumento é mantido por compatibilidade e NÃO é usado."""
    _enviar_alerta(MOTIVO_FALHA)


def notificar_mensagens_com_erro() -> None:
    """Há mensagens recebidas que não foram respondidas (evento da caixa do WhatsApp terminou em erro)."""
    _enviar_alerta(MOTIVO_MENSAGENS_COM_ERRO)


def notificar_limite_da_instancia() -> None:
    """O teto diário de respostas da instância foi atingido (quem chama garante um único alerta por dia)."""
    _enviar_alerta(MOTIVO_LIMITE_DA_INSTANCIA)

