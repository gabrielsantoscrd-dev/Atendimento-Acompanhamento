"""
Testes do módulo de vendas/CRM — foco na camada de dados (não depende de rede).
"""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.db.models import Base
from src.tools import crm


@pytest.fixture
def db_session():
    """Banco SQLite em memória, isolado por teste."""
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    yield session
    session.close()


def test_registrar_lead_cria_registro(db_session):
    resultado = crm.registrar_lead(db_session, {
        "nome": "Teste da Silva",
        "contato": "teste@email.com",
        "origem": "site",
        "necessidade": "Quer saber sobre pacotes",
    })
    assert "lead_id" in resultado
    assert resultado["status"] == "registrado com sucesso"


def test_atualizar_qualificacao_lead(db_session):
    reg = crm.registrar_lead(db_session, {
        "nome": "Fulano",
        "contato": "fulano@email.com",
        "necessidade": "Interessado em procedimento a laser",
    })
    resultado = crm.atualizar_qualificacao_lead(db_session, {
        "lead_id": reg["lead_id"],
        "score_qualificacao": 0.85,
        "status": "qualificado",
    })
    assert resultado["status_atualizado"] == "qualificado"


def test_atualizar_qualificacao_lead_inexistente(db_session):
    resultado = crm.atualizar_qualificacao_lead(db_session, {
        "lead_id": 9999,
        "score_qualificacao": 0.5,
        "status": "novo",
    })
    assert "erro" in resultado
