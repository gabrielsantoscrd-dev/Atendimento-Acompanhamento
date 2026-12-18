"""
Relatórios de marketing: mostra de onde vêm os leads e quais canais/campanhas
convertem melhor, pra ajudar o cliente a decidir onde investir tráfego pago.
"""

from datetime import datetime, timedelta, timezone
from sqlalchemy import func
from src.db.models import Lead


def relatorio_conversao_por_canal(db, dias: int = 30) -> dict:
    """
    Agrupa leads por origem (canal) e calcula quantos foram gerados vs.
    quantos converteram, nos últimos `dias` dias.
    """
    inicio = datetime.now(timezone.utc) - timedelta(days=dias)

    leads = db.query(Lead).filter(Lead.criado_em >= inicio).all()

    por_canal = {}
    for lead in leads:
        canal = lead.origem or "não informado"
        if canal not in por_canal:
            por_canal[canal] = {"total_leads": 0, "convertidos": 0, "qualificados": 0}
        por_canal[canal]["total_leads"] += 1
        if lead.status == "convertido":
            por_canal[canal]["convertidos"] += 1
        if lead.status == "qualificado":
            por_canal[canal]["qualificados"] += 1

    for canal, dados in por_canal.items():
        dados["taxa_conversao"] = (
            round(dados["convertidos"] / dados["total_leads"], 2) if dados["total_leads"] else 0
        )

    return {"periodo_dias": dias, "por_canal": por_canal}


def relatorio_conversao_por_campanha(db, dias: int = 30) -> dict:
    """Mesmo cálculo, mas agrupado por campanha específica (mais granular que canal)."""
    inicio = datetime.now(timezone.utc) - timedelta(days=dias)

    leads = (
        db.query(Lead)
        .filter(Lead.criado_em >= inicio, Lead.campanha.isnot(None))
        .all()
    )

    por_campanha = {}
    for lead in leads:
        campanha = lead.campanha
        if campanha not in por_campanha:
            por_campanha[campanha] = {"total_leads": 0, "convertidos": 0}
        por_campanha[campanha]["total_leads"] += 1
        if lead.status == "convertido":
            por_campanha[campanha]["convertidos"] += 1

    for campanha, dados in por_campanha.items():
        dados["taxa_conversao"] = (
            round(dados["convertidos"] / dados["total_leads"], 2) if dados["total_leads"] else 0
        )

    return {"periodo_dias": dias, "por_campanha": por_campanha}
