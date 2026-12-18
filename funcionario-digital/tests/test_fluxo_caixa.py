"""
Testes do fluxo de caixa: receitas, despesas, relatório combinado e
gráfico diário.
"""

import pytest
from datetime import datetime, timedelta
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.db.models import Base, Lead
from src.tools.finance import (
    categorizar_despesa, registrar_receita, gerar_relatorio_semanal, gerar_fluxo_caixa_diario,
)


@pytest.fixture
def db_session():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    yield session
    session.close()


def test_registrar_receita_cria_registro(db_session):
    resultado = registrar_receita(db_session, {
        "descricao_original": "venda de consultoria",
        "categoria": "Venda de serviço",
        "valor": 500.0,
        "confianca_categorizacao": 0.9,
    })
    assert resultado["receita_id"]
    assert resultado["valor"] == 500.0


def test_registrar_receita_manual_tem_origem_correta(db_session):
    registrar_receita(db_session, {
        "descricao_original": "venda presencial", "categoria": "Outros",
        "valor": 100.0, "confianca_categorizacao": 1.0,
    }, origem_lancamento="manual")

    from src.db.models import Receita
    receita = db_session.query(Receita).first()
    assert receita.origem_lancamento == "manual"


def test_registrar_receita_vinculada_a_lead(db_session):
    lead = Lead(nome="Roberto", contato="roberto@x.com", status="convertido")
    db_session.add(lead)
    db_session.commit()

    registrar_receita(db_session, {
        "descricao_original": "venda", "categoria": "Outros",
        "valor": 200.0, "lead_id": lead.id, "confianca_categorizacao": 0.9,
    })

    from src.db.models import Receita
    receita = db_session.query(Receita).first()
    assert receita.lead_id == lead.id


def test_relatorio_semanal_calcula_saldo(db_session):
    registrar_receita(db_session, {"descricao_original": "a", "categoria": "Outros", "valor": 500.0, "confianca_categorizacao": 0.9})
    categorizar_despesa(db_session, {"descricao_original": "b", "categoria": "Outros", "valor": 150.0, "confianca_categorizacao": 0.9})

    relatorio = gerar_relatorio_semanal(db_session)

    assert relatorio["total_receitas"] == 500.0
    assert relatorio["total_despesas"] == 150.0
    assert relatorio["saldo"] == 350.0


def test_fluxo_caixa_diario_preenche_todos_os_dias(db_session):
    fluxo = gerar_fluxo_caixa_diario(db_session, dias=7)
    assert len(fluxo) == 7
    assert all("entrada" in d and "saida" in d and "saldo" in d for d in fluxo)


def test_fluxo_caixa_diario_reflete_lancamentos_de_hoje(db_session):
    registrar_receita(db_session, {"descricao_original": "a", "categoria": "Outros", "valor": 300.0, "confianca_categorizacao": 0.9})
    categorizar_despesa(db_session, {"descricao_original": "b", "categoria": "Outros", "valor": 50.0, "confianca_categorizacao": 0.9})

    fluxo = gerar_fluxo_caixa_diario(db_session, dias=7)
    hoje = fluxo[-1]  # último dia da lista é hoje

    assert hoje["entrada"] == 300.0
    assert hoje["saida"] == 50.0
    assert hoje["saldo"] == 250.0
