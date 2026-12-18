"""
Endpoints do módulo de marketing: relatórios de conversão e disparo de follow-up.
"""

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from src.db.connection import get_db
from src.modules.marketing.reports import relatorio_conversao_por_canal, relatorio_conversao_por_campanha
from src.modules.marketing.follow_up import executar_followups
from src.core.auth import exigir_login

router = APIRouter(prefix="/marketing", tags=["marketing"])


@router.get("/relatorio/canal")
def relatorio_canal(
    dias: int = Query(30, ge=1, le=365),
    db: Session = Depends(get_db),
    _usuario: str = Depends(exigir_login),
):
    """Conversão de leads por canal de origem (whatsapp, site, instagram-ads, etc.)."""
    return relatorio_conversao_por_canal(db, dias=dias)


@router.get("/relatorio/campanha")
def relatorio_campanha(
    dias: int = Query(30, ge=1, le=365),
    db: Session = Depends(get_db),
    _usuario: str = Depends(exigir_login),
):
    """Conversão de leads por campanha específica."""
    return relatorio_conversao_por_campanha(db, dias=dias)


@router.post("/followup/executar")
def disparar_followup(
    dias_sem_contato: int = Query(3, ge=1, le=90),
    enviar_de_verdade: bool = Query(True),
    db: Session = Depends(get_db),
    _usuario: str = Depends(exigir_login),
):
    """
    Executa o ciclo de follow-up automático: identifica leads frios, gera
    mensagem personalizada e envia via WhatsApp.

    Chame este endpoint periodicamente via cron/agendador de tarefas
    (ex: uma vez por dia) — ele não roda sozinho. Como a rota agora exige
    autenticação, inclua o usuário/senha na chamada agendada:
    curl -u usuario:senha -X POST ".../marketing/followup/executar"

    Use enviar_de_verdade=false para testar sem realmente mandar mensagem.
    """
    resultados = executar_followups(db, dias_sem_contato=dias_sem_contato, enviar_de_verdade=enviar_de_verdade)
    return {"total_processados": len(resultados), "detalhes": resultados}
