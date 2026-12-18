"""
Geração de relatórios financeiros/operacionais.
Reexporta a função determinística de src/tools/finance.py para manter
a organização por módulo de negócio (financeiro) consistente com os
outros módulos (atendimento, vendas).
"""

from src.tools.finance import gerar_relatorio_semanal


def relatorio_semanal(db) -> dict:
    return gerar_relatorio_semanal(db)
