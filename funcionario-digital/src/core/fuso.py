"""
Fuso horário de EXIBIÇÃO e de AGRUPAMENTO POR DIA (FUSO_HORARIO, padrão America/Sao_Paulo), em um só lugar.

Os instantes no banco continuam em UTC (naive, como o SQLAlchemy os devolve). A conversão para o fuso só acontece aqui, e só
para (1) mostrar data e hora ao usuário (painel, ficha) e (2) agrupar por dia (gráfico de fluxo de caixa, teto diário).
As janelas de N dias ("últimos 7 dias", "30 dias") continuam rolantes em UTC: não passam por este módulo.

Sempre zoneinfo, nunca um deslocamento fixo. FUSO_HORARIO ausente ou inválido volta ao padrão, com um WARNING uma vez, só com
o nome da variável (nunca o valor).
"""

import os
from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo

from src.logs.logger import logger

FUSO_PADRAO = "America/Sao_Paulo"
VARIAVEL_FUSO = "FUSO_HORARIO"
ROTULO_DO_PADRAO = "horário de Brasília"

_ja_avisadas: set[str] = set()  # nomes de variáveis já avisadas (compartilhado com limite_diario.py)


def fuso_do_dia() -> ZoneInfo:
    """O fuso configurado em FUSO_HORARIO (nome da base de fusos, ex.: America/Sao_Paulo); inválido volta ao padrão."""
    nome = (os.getenv(VARIAVEL_FUSO) or "").strip()
    if nome:
        try:
            return ZoneInfo(nome)
        except Exception:  # nome desconhecido, formato inválido ou base de fusos ausente
            if VARIAVEL_FUSO not in _ja_avisadas:
                _ja_avisadas.add(VARIAVEL_FUSO)
                logger.warning(f"{VARIAVEL_FUSO} inválida: usando o padrão {FUSO_PADRAO}.")
    return ZoneInfo(FUSO_PADRAO)


def agora() -> datetime:
    """Instante atual, com fuso, no fuso configurado (os testes trocam esta função por um relógio falso)."""
    return datetime.now(fuso_do_dia())


def para_o_fuso(instante: datetime | None) -> datetime | None:
    """Converte um instante UTC para o fuso configurado. Sem fuso (como o banco devolve) conta como UTC; com fuso, converte."""
    if instante is None:
        return None
    if instante.tzinfo is None:
        instante = instante.replace(tzinfo=timezone.utc)
    return instante.astimezone(fuso_do_dia())


def dia_local(instante: datetime | None) -> date | None:
    """O dia (data) em que o instante UTC caiu no fuso configurado."""
    convertido = para_o_fuso(instante)
    return convertido.date() if convertido else None


def formatar(instante: datetime | None, formato: str = "%d/%m %H:%M", vazio: str = "—") -> str:
    """O instante UTC escrito no fuso configurado; `vazio` quando não há instante."""
    convertido = para_o_fuso(instante)
    return convertido.strftime(formato) if convertido else vazio


def meia_noite_utc(dia: date, fuso: ZoneInfo | None = None) -> datetime:
    """A meia-noite do `dia` no fuso, em UTC sem fuso (como o banco guarda): a fronteira para consultar por dia local."""
    fuso = fuso or fuso_do_dia()
    return datetime.combine(dia, time.min, tzinfo=fuso).astimezone(timezone.utc).replace(tzinfo=None)


def rotulo_do_fuso() -> str:
    """Como o fuso aparece para o usuário: "horário de Brasília" para America/Sao_Paulo; nos demais casos, o nome do fuso."""
    chave = fuso_do_dia().key
    return ROTULO_DO_PADRAO if chave == FUSO_PADRAO else chave
