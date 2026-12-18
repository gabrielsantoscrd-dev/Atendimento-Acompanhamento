"""
Testes de memória de conversa (backend Redis) — usa um Redis "falso" em
memória, sem precisar de um servidor Redis de verdade rodando durante os
testes.
"""

import pytest
import src.tools.conversation_history as ch


class FakeRedis:
    """Simula o suficiente da API do Redis (listas) para testar a lógica."""

    def __init__(self):
        self.listas = {}

    def rpush(self, chave, valor):
        self.listas.setdefault(chave, []).append(valor)

    def lrange(self, chave, ini, fim):
        lista = self.listas.get(chave, [])
        return lista[ini:] if fim == -1 else lista[ini:fim + 1]

    def ltrim(self, chave, ini, fim):
        lista = self.listas.get(chave, [])
        self.listas[chave] = lista[ini:] if fim == -1 else lista[ini:fim + 1]

    def expire(self, chave, ttl):
        pass


class RedisIndisponivel:
    """Simula uma falha de conexão, para testar degradação graciosa."""

    def lrange(self, *a, **kw):
        raise ConnectionError("Redis fora do ar")

    def rpush(self, *a, **kw):
        raise ConnectionError("Redis fora do ar")


@pytest.fixture(autouse=True)
def redis_fake(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr(ch, "_redis_client", fake)
    yield fake


def test_historico_vazio_para_contato_novo():
    assert ch.carregar_historico(None, "5511999999999") == []


def test_salvar_e_carregar_turnos_em_ordem():
    ch.salvar_turno(None, "5511999999999", "user", "oi")
    ch.salvar_turno(None, "5511999999999", "assistant", "olá!")
    ch.salvar_turno(None, "5511999999999", "user", "tudo bem?")

    historico = ch.carregar_historico(None, "5511999999999")

    assert len(historico) == 3
    assert historico[0] == {"role": "user", "content": "oi"}
    assert historico[1] == {"role": "assistant", "content": "olá!"}
    assert historico[2] == {"role": "user", "content": "tudo bem?"}


def test_historico_isolado_por_contato():
    ch.salvar_turno(None, "contato-a", "user", "mensagem de A")
    ch.salvar_turno(None, "contato-b", "user", "mensagem de B")

    historico_a = ch.carregar_historico(None, "contato-a")
    assert len(historico_a) == 1
    assert historico_a[0]["content"] == "mensagem de A"


def test_contar_mensagens_recentes_so_conta_role_user():
    ch.salvar_turno(None, "5511988887777", "user", "pergunta 1")
    ch.salvar_turno(None, "5511988887777", "assistant", "resposta 1")
    ch.salvar_turno(None, "5511988887777", "user", "pergunta 2")

    total = ch.contar_mensagens_recentes(None, "5511988887777", segundos=60)
    assert total == 2


def test_degradacao_graciosa_quando_redis_indisponivel(monkeypatch):
    monkeypatch.setattr(ch, "_redis_client", RedisIndisponivel())

    assert ch.carregar_historico(None, "5511999998888") == []
    ch.salvar_turno(None, "5511999998888", "user", "isso não deve quebrar")  # não levanta exceção
    assert ch.contar_mensagens_recentes(None, "5511999998888") == 0
