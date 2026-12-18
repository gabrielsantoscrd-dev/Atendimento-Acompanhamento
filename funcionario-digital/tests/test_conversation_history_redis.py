"""
Redis opcional no histórico de conversas: só é usado se REDIS_HOST estiver definida e
não vazia. Sem ela, nenhum cliente Redis é criado e o histórico funciona só pelo banco.
"""

import logging

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import src.tools.conversation_history as ch
from src.db.models import Base, MensagemConversa
from tests.test_conversation_history import FakeRedis, RedisIndisponivel

CONTATO = "5511999990000"


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    sessao = sessionmaker(bind=engine)()
    yield sessao
    sessao.close()


@pytest.fixture
def construtor_espiao(monkeypatch):
    """Substitui redis.Redis por um espião que registra cada criação de cliente."""
    criacoes = []

    def _redis(**kwargs):
        criacoes.append(kwargs)
        return FakeRedis()

    monkeypatch.setattr(ch.redis, "Redis", _redis)
    return criacoes


# ---- Sem REDIS_HOST: nenhum cliente Redis ----

@pytest.mark.parametrize("valor", [None, "", "   "], ids=["ausente", "vazia", "so-espacos"])
def test_sem_redis_host_nao_cria_cliente(monkeypatch, construtor_espiao, valor):
    if valor is None:
        monkeypatch.delenv("REDIS_HOST", raising=False)
    else:
        monkeypatch.setenv("REDIS_HOST", valor)
    monkeypatch.setenv("REDIS_PORT", "6379")

    assert ch._criar_cliente_redis() is None
    assert construtor_espiao == []  # nem sequer o construtor foi chamado


def test_sem_redis_host_o_historico_funciona_so_pelo_banco(monkeypatch, db, construtor_espiao):
    monkeypatch.delenv("REDIS_HOST", raising=False)
    monkeypatch.setattr(ch, "_redis_client", ch._criar_cliente_redis())
    assert ch._redis_client is None

    for papel, texto in (("user", "oi"), ("assistant", "olá!"), ("user", "tudo bem?")):
        ch.salvar_turno(db, CONTATO, papel, texto)

    assert db.query(MensagemConversa).count() == 3
    assert ch.carregar_historico(db, CONTATO) == [
        {"role": "user", "content": "oi"},
        {"role": "assistant", "content": "olá!"},
        {"role": "user", "content": "tudo bem?"},
    ]
    assert ch.contar_mensagens_recentes(db, CONTATO, segundos=60) == 2
    assert construtor_espiao == []


# ---- Com REDIS_HOST: comportamento atual ----

def test_com_redis_host_cria_o_cliente_como_antes(monkeypatch, construtor_espiao):
    monkeypatch.setenv("REDIS_HOST", "meu-redis")
    monkeypatch.setenv("REDIS_PORT", "6380")

    assert ch._criar_cliente_redis() is not None
    assert construtor_espiao == [
        {"host": "meu-redis", "port": 6380, "db": 0, "decode_responses": True, "socket_timeout": 1}
    ]


def test_com_redis_o_historico_continua_vindo_do_redis_com_as_mesmas_chaves(monkeypatch, db):
    fake = FakeRedis()
    monkeypatch.setattr(ch, "_redis_client", fake)

    ch.salvar_turno(db, CONTATO, "user", "oi")

    assert list(fake.listas) == [f"chat:{CONTATO}"]  # sem prefixo de cliente
    assert db.query(MensagemConversa).count() == 1  # e também gravado no banco
    assert ch.carregar_historico(db, CONTATO) == [{"role": "user", "content": "oi"}]


# ---- Redis configurado e falhando: WARNING com o tipo, nunca o conteúdo ----

def test_falha_do_redis_registra_warning_so_com_o_tipo_e_cai_para_o_banco(monkeypatch, db, caplog):
    monkeypatch.setattr(ch, "_redis_client", RedisIndisponivel())
    segredo = "mensagem-confidencial-do-cliente"

    with caplog.at_level(logging.WARNING, logger="funcionario-digital"):
        ch.salvar_turno(db, CONTATO, "user", segredo)
        historico = ch.carregar_historico(db, CONTATO)
        ch.contar_mensagens_recentes(None, CONTATO)

    assert historico == [{"role": "user", "content": segredo}]  # fallback para o banco
    avisos = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(avisos) >= 3
    assert all("ConnectionError" in a for a in avisos)
    assert not any(segredo in a or "Redis fora do ar" in a or CONTATO in a for a in avisos)
