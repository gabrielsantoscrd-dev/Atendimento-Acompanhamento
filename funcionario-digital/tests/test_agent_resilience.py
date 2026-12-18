"""
Testes do agente orquestrador — foco em resiliência: rate limiting e
garantia de que sempre retorna uma resposta utilizável.
"""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.db.models import Base
from src.core.agent import processar_mensagem
import src.core.agent as agent_module
import src.tools.conversation_history as ch

# --- Mock do Redis para evitar timeouts e dependência de infra externa ---
class FakeRedis:
    def __init__(self):
        self.listas = {}

    def rpush(self, chave, valor):
        self.listas.setdefault(chave, []).append(valor)

    def lrange(self, chave, ini, fim):
        lista = self.listas.get(chave, [])
        if fim == -1:
            return lista[ini:]
        return lista[ini:fim + 1]

    def ltrim(self, chave, ini, fim):
        lista = self.listas.get(chave, [])
        if fim == -1:
            self.listas[chave] = lista[ini:]
        else:
            self.listas[chave] = lista[ini:fim + 1]

    def expire(self, chave, ttl):
        pass

@pytest.fixture(autouse=True)
def redis_fake(monkeypatch):
    fake = FakeRedis()
    # Mocka o cliente de redis dentro do módulo de histórico
    monkeypatch.setattr(ch, "_redis_client", fake)
    yield fake

@pytest.fixture
def db_session(monkeypatch):
    # Garante modo mock do LLM
    monkeypatch.setattr("src.core.llm_client.MOCK_MODE", True)

    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    yield session
    session.close()


def test_sempre_retorna_resposta(db_session):
    resultado = processar_mensagem(db_session, "Qual o horário de vocês?")
    assert "resposta" in resultado
    assert resultado["resposta"]


def test_financeiro_sempre_retorna_resposta(db_session):
    resultado = processar_mensagem(db_session, "Lançamento: compra de material, valor R$ 50,00")
    assert "resposta" in resultado
    assert resultado["resposta"]


def test_rate_limit_bloqueia_apos_limite(db_session, monkeypatch):
    # Diminuímos o limite para o teste ser rápido
    monkeypatch.setattr(agent_module, "LIMITE_MENSAGENS_POR_MINUTO", 2)
    contato = "5511911112222"

    # Duas mensagens permitidas
    r1 = processar_mensagem(db_session, "mensagem 1", contato=contato)
    r2 = processar_mensagem(db_session, "mensagem 2", contato=contato)
    
    # Terceira deve ser bloqueada
    r3 = processar_mensagem(db_session, "mensagem 3", contato=contato)

    assert r1["modulo"] != "rate_limit"
    assert r2["modulo"] != "rate_limit"
    assert r3["modulo"] == "rate_limit"
    assert r3["resposta"]