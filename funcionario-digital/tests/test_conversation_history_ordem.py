"""
Histórico no banco: desempate por id quando mensagens têm o MESMO criado_em, mantendo a
seleção das últimas N e a ordem cronológica de saída.
"""

from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import src.tools.conversation_history as ch
from src.db.models import Base, MensagemConversa

CONTATO = "5511999990000"
INICIO = datetime(2026, 1, 1, 12, 0, 0)


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setattr(ch, "_redis_client", None)  # só o banco
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    sessao = sessionmaker(bind=engine)()
    yield sessao
    sessao.close()


def _gravar(db, role, conteudo, criado_em, contato=CONTATO):
    db.add(MensagemConversa(contato=contato, role=role, conteudo=conteudo, criado_em=criado_em))
    db.commit()


def _conteudos(db):
    return [m["content"] for m in ch.carregar_historico(db, CONTATO)]


def test_usuario_e_resposta_com_o_mesmo_criado_em_voltam_na_ordem_de_gravacao(db):
    instante = INICIO
    _gravar(db, "user", "pergunta 1", instante)
    _gravar(db, "assistant", "resposta 1", instante)
    _gravar(db, "user", "pergunta 2", instante + timedelta(seconds=5))
    _gravar(db, "assistant", "resposta 2", instante + timedelta(seconds=5))  # empata com a pergunta 2

    historico = ch.carregar_historico(db, CONTATO)

    assert [m["content"] for m in historico] == ["pergunta 1", "resposta 1", "pergunta 2", "resposta 2"]
    assert [m["role"] for m in historico] == ["user", "assistant", "user", "assistant"]


def test_empate_no_mesmo_instante_para_todas_as_mensagens(db):
    for i in range(6):
        _gravar(db, "user" if i % 2 == 0 else "assistant", f"m{i}", INICIO)

    assert _conteudos(db) == [f"m{i}" for i in range(6)]


def test_limite_das_ultimas_n_continua_selecionando_as_mais_recentes(db):
    # 7 pares (usuário, resposta) com instantes crescentes e empate dentro de cada par = 14 mensagens
    for par in range(7):
        instante = INICIO + timedelta(minutes=par)
        _gravar(db, "user", f"p{par}", instante)
        _gravar(db, "assistant", f"r{par}", instante)

    esperado = [f"{letra}{par}" for par in range(1, 7) for letra in ("p", "r")]  # as 12 mais recentes
    assert ch.LIMITE_MENSAGENS_HISTORICO == 12
    assert _conteudos(db) == esperado


def test_limite_com_instantes_distintos_nao_mudou(db):
    for i in range(30):
        _gravar(db, "user", f"m{i}", INICIO + timedelta(seconds=i))

    assert _conteudos(db) == [f"m{i}" for i in range(18, 30)]


def test_criado_em_continua_tendo_prioridade_sobre_o_id(db):
    _gravar(db, "user", "mais nova (id 1)", INICIO + timedelta(seconds=10))
    _gravar(db, "assistant", "mais antiga (id 2)", INICIO)

    assert _conteudos(db) == ["mais antiga (id 2)", "mais nova (id 1)"]


def test_historico_de_outro_contato_nao_entra(db):
    _gravar(db, "user", "meu", INICIO)
    _gravar(db, "user", "de outro", INICIO, contato="5511888880000")

    assert _conteudos(db) == ["meu"]
