"""
Teto DIÁRIO de respostas, por contato e por instância (custo e abuso). Complementa o limite por minuto do agente.

Variáveis (opcionais, por cliente): LIMITE_RESPOSTAS_DIA_POR_CONTATO (padrão 60) e LIMITE_RESPOSTAS_DIA_INSTANCIA
(padrão 600). Valor ausente, 0, negativo ou inválido volta ao padrão, com um WARNING (uma vez por variável).

O que conta: as respostas ENVIADAS no dia corrido (da meia-noite à meia-noite do fuso FUSO_HORARIO, padrão
America/Sao_Paulo, via zoneinfo), sejam da IA, fixas ou de pedido de pessoa. A contagem vem de uma consulta ao banco, nos eventos da caixa do WhatsApp (`whatsapp_eventos`)
concluídos com pelo menos uma tentativa de envio; por isso sobrevive a reinício e não precisa de tabela nova. As
mensagens do dono nunca contam nem são limitadas. NÃO é proteção contra todas as formas de abuso: só limita quantas
respostas o sistema envia por dia.

"Primeira vez no dia" também vem do banco: o atendimento com o motivo fixo do limite, criado hoje, é a marca.
Os instantes no banco continuam em UTC: o fuso só entra no cálculo do início e do fim do dia (inclusive o da marca de
"primeira vez no dia"). Nenhuma função daqui grava texto de cliente nem o escreve no log.
"""

import os
from datetime import datetime, timedelta

from src.core import fuso
from src.core.auth import numero_do_dono, variantes_do_numero
from src.core.fuso import FUSO_PADRAO, VARIAVEL_FUSO, _ja_avisadas, fuso_do_dia, meia_noite_utc  # noqa: F401  (reexportados)
from src.db.models import Atendimento, MensagemConversa, WhatsAppEvento
from src.logs.logger import logger

LIMITE_POR_CONTATO_PADRAO = 60
LIMITE_POR_INSTANCIA_PADRAO = 600
VARIAVEL_POR_CONTATO = "LIMITE_RESPOSTAS_DIA_POR_CONTATO"
VARIAVEL_INSTANCIA = "LIMITE_RESPOSTAS_DIA_INSTANCIA"
# faixa acima da qual o conferir_cliente avisa (o teto deixaria de proteger)
FAIXA_MAXIMA_POR_CONTATO = 1000
FAIXA_MAXIMA_INSTANCIA = 20000

def _agora() -> datetime:
    """Instante atual no fuso do dia (os testes trocam esta função, ou fuso.agora, por um relógio falso)."""
    return fuso.agora()


def inicio_do_dia_utc() -> datetime:
    """Meia-noite de hoje no fuso do dia, em UTC sem fuso (como o banco guarda as datas)."""
    fuso = fuso_do_dia()
    return meia_noite_utc(_agora().astimezone(fuso).date(), fuso)


def fim_do_dia_utc() -> datetime:
    """Meia-noite do dia seguinte no fuso do dia, em UTC sem fuso (o fim do dia corrido, exclusivo)."""
    fuso = fuso_do_dia()
    return meia_noite_utc(_agora().astimezone(fuso).date() + timedelta(days=1), fuso)


def ler_limite(variavel: str, padrao: int) -> int:
    """O valor da variável; 0, negativo, vazio ou inválido volta ao padrão com um WARNING (só o nome da variável)."""
    bruto = os.getenv(variavel)
    if bruto is None or bruto.strip() == "":
        return padrao
    try:
        valor = int(bruto.strip())
        if valor > 0:
            return valor
    except ValueError:
        pass
    if variavel not in _ja_avisadas:
        _ja_avisadas.add(variavel)
        logger.warning(f"{variavel} inválida ou zero: usando o padrão {padrao}.")
    return padrao


def limite_por_contato() -> int:
    return ler_limite(VARIAVEL_POR_CONTATO, LIMITE_POR_CONTATO_PADRAO)


def limite_da_instancia() -> int:
    return ler_limite(VARIAVEL_INSTANCIA, LIMITE_POR_INSTANCIA_PADRAO)


def _enviadas_hoje(db):
    """Eventos concluídos hoje em que a resposta de fato foi enviada (os encerrados em silêncio têm 0 tentativas de envio)."""
    return db.query(WhatsAppEvento).filter(
        WhatsAppEvento.status == "concluido",
        WhatsAppEvento.tentativas_envio >= 1,
        WhatsAppEvento.recebido_em >= inicio_do_dia_utc(),
        WhatsAppEvento.recebido_em < fim_do_dia_utc(),
    )


def formas_do_numero(contato: str) -> set[str]:
    return variantes_do_numero(contato) | {str(contato).strip()}


def respostas_do_contato_hoje(db, contato: str) -> int:
    return _enviadas_hoje(db).filter(WhatsAppEvento.contato.in_(formas_do_numero(contato))).count()


def respostas_da_instancia_hoje(db) -> int:
    """Respostas enviadas hoje a todos os contatos, menos o dono (que nunca conta)."""
    consulta = _enviadas_hoje(db)
    dono = numero_do_dono()
    if dono:
        consulta = consulta.filter(WhatsAppEvento.contato.notin_(formas_do_numero(dono)))
    return consulta.count()


def limite_excedido(db, contato: str | None) -> str | None:
    """"contato" ou "instancia" se o teto do dia já foi atingido (o do contato vale primeiro); None caso contrário.
    O dono nunca é limitado. Se o banco falhar, NÃO bloqueia (a rede de segurança não pode derrubar o atendimento)."""
    if not contato:
        return None
    try:
        if numero_do_dono() and contato in formas_do_numero(numero_do_dono()):
            return None
        if respostas_do_contato_hoje(db, contato) >= limite_por_contato():
            return "contato"
        if respostas_da_instancia_hoje(db) >= limite_da_instancia():
            return "instancia"
    except Exception as exc:
        db.rollback()
        logger.error(f"Não foi possível consultar o teto diário de respostas ({type(exc).__name__}); não bloqueando.")
    return None


def _atendimento_de_hoje(db, motivo: str, contato: str | None = None) -> bool:
    consulta = db.query(Atendimento.id).filter(
        Atendimento.motivo == motivo, Atendimento.criado_em >= inicio_do_dia_utc(), Atendimento.criado_em < fim_do_dia_utc())
    if contato:
        consulta = consulta.filter(Atendimento.contato.in_(formas_do_numero(contato)))
    return consulta.first() is not None


def ja_avisou_o_contato_hoje(db, contato: str, motivo: str) -> bool:
    """True se a resposta fixa do limite já foi dada a este contato hoje (há um atendimento com o motivo, de hoje)."""
    return _atendimento_de_hoje(db, motivo, contato)


def ja_alertou_a_instancia_hoje(db, motivo: str) -> bool:
    """True se algum contato já teve o aviso do limite da instância hoje (o alerta ao dono sai só uma vez por dia)."""
    return _atendimento_de_hoje(db, motivo)


def ja_respondeu_pedido_de_pessoa_hoje(db, contato: str, mensagem_fixa: str) -> bool:
    """True se a resposta fixa de pedido de pessoa já foi dada a este contato hoje (está no histórico do assistente)."""
    return (
        db.query(MensagemConversa.id)
        .filter(MensagemConversa.contato.in_(formas_do_numero(contato)), MensagemConversa.role == "assistant",
                MensagemConversa.conteudo == mensagem_fixa, MensagemConversa.criado_em >= inicio_do_dia_utc(),
                MensagemConversa.criado_em < fim_do_dia_utc())
        .first() is not None
    )
