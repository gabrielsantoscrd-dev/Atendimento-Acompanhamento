"""
Testes do módulo de marketing — foco na camada de dados (não depende de rede).
"""

import pytest
from datetime import datetime, timedelta, timezone
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.db.models import Base, Lead
from src.modules.marketing.reports import relatorio_conversao_por_canal, relatorio_conversao_por_campanha
from src.modules.marketing.follow_up import identificar_leads_para_followup


@pytest.fixture
def db_session():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    yield session
    session.close()


def test_relatorio_conversao_por_canal(db_session):
    db_session.add(Lead(nome="A", contato="a@x.com", origem="whatsapp", status="convertido"))
    db_session.add(Lead(nome="B", contato="b@x.com", origem="whatsapp", status="novo"))
    db_session.add(Lead(nome="C", contato="c@x.com", origem="instagram-ads", status="convertido"))
    db_session.commit()

    relatorio = relatorio_conversao_por_canal(db_session, dias=30)

    assert relatorio["por_canal"]["whatsapp"]["total_leads"] == 2
    assert relatorio["por_canal"]["whatsapp"]["convertidos"] == 1
    assert relatorio["por_canal"]["whatsapp"]["taxa_conversao"] == 0.5
    assert relatorio["por_canal"]["instagram-ads"]["taxa_conversao"] == 1.0


def test_relatorio_conversao_por_campanha(db_session):
    db_session.add(Lead(nome="A", contato="a@x.com", origem="instagram-ads", campanha="promo-verao", status="convertido"))
    db_session.add(Lead(nome="B", contato="b@x.com", origem="instagram-ads", campanha="promo-verao", status="novo"))
    db_session.commit()

    relatorio = relatorio_conversao_por_campanha(db_session, dias=30)

    assert relatorio["por_campanha"]["promo-verao"]["total_leads"] == 2
    assert relatorio["por_campanha"]["promo-verao"]["convertidos"] == 1


def test_identificar_leads_para_followup(db_session):
    agora = datetime.now(timezone.utc)

    # lead frio: sem contato há 5 dias, ainda não convertido, sem follow-up ainda
    lead_frio = Lead(
        nome="Lead Frio", contato="frio@x.com", status="novo",
        ultimo_contato_em=agora - timedelta(days=5), follow_ups_enviados=0,
    )
    # lead recente: não deve entrar
    lead_recente = Lead(
        nome="Lead Recente", contato="recente@x.com", status="novo",
        ultimo_contato_em=agora, follow_ups_enviados=0,
    )
    # lead já convertido: não deve entrar mesmo estando frio
    lead_convertido = Lead(
        nome="Lead Convertido", contato="conv@x.com", status="convertido",
        ultimo_contato_em=agora - timedelta(days=10), follow_ups_enviados=0,
    )
    db_session.add_all([lead_frio, lead_recente, lead_convertido])
    db_session.commit()

    resultado = identificar_leads_para_followup(db_session, dias_sem_contato=3)

    nomes = [l.nome for l in resultado]
    assert "Lead Frio" in nomes
    assert "Lead Recente" not in nomes
    assert "Lead Convertido" not in nomes
