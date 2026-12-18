"""
Testes do módulo financeiro — categorização e relatório (camada de dados).
"""

import pytest
from datetime import datetime, timezone
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.db.models import Base, Despesa, Lead, Atendimento
from src.tools import finance


@pytest.fixture
def db_session():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    yield session
    session.close()


def test_categorizar_despesa_cria_registro(db_session):
    resultado = finance.categorizar_despesa(db_session, {
        "descricao_original": "Compra de luvas descartáveis",
        "categoria": "Insumos",
        "valor": 150.0,
        "confianca_categorizacao": 0.9,
    })
    assert resultado["categoria"] == "Insumos"
    assert "despesa_id" in resultado


def test_relatorio_semanal_estrutura(db_session):
    db_session.add(Despesa(
        descricao_original="teste", categoria="Marketing", valor=100.0,
        data_despesa=datetime.now(timezone.utc), confianca_categorizacao=0.9,
    ))
    db_session.add(Lead(nome="Lead Teste", contato="x", status="qualificado"))
    db_session.add(Atendimento(pergunta="oi", resolvido_automaticamente=True))
    db_session.commit()

    relatorio = finance.gerar_relatorio_semanal(db_session)

    assert relatorio["total_leads"] == 1
    assert relatorio["leads_qualificados"] == 1
    assert relatorio["total_atendimentos"] == 1
    assert relatorio["taxa_resolucao_automatica"] == 1.0
    assert "Marketing" in relatorio["despesas_por_categoria"]
