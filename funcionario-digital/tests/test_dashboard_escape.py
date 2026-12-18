"""
Testes de escape de HTML no dashboard: dados vindos do banco/usuário
(nome, contato, pergunta, descrição, categoria, origem, status, nome da
empresa) nunca podem entrar como HTML ativo.
"""

import html
import importlib
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.db.models import Atendimento, Base, Despesa, Lead, Receita
from tests.test_auth import (
    APP_SECRET_TESTE, CHAVE_SESSAO_TESTE, NOME_COOKIE_SESSAO, TOKEN_VERIFICACAO_TESTE, _cookie_de_sessao,
)


def _payload(campo: str) -> str:
    return f"<script>{campo}</script>"


CAMPOS = [
    "lead_nome", "lead_contato", "lead_origem", "lead_status",
    "receita_descricao", "receita_categoria", "receita_origem",
    "despesa_categoria", "atendimento_pergunta", "nome_empresa",
]


@pytest.fixture
def html_dashboard(monkeypatch):
    monkeypatch.setenv("SESSION_SECRET_KEY", CHAVE_SESSAO_TESTE)
    monkeypatch.setenv("WHATSAPP_VERIFY_TOKEN", TOKEN_VERIFICACAO_TESTE)
    monkeypatch.setenv("WHATSAPP_APP_SECRET", APP_SECRET_TESTE)
    monkeypatch.setenv("LLM_MOCK", "true")

    import src.api.dashboard as dashboard_module
    import src.api.main as main_module
    from src.db.connection import get_db

    monkeypatch.setattr(dashboard_module, "NOME_EMPRESA", _payload("nome_empresa"))
    main_module = importlib.reload(main_module)

    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()

    agora = datetime.now(timezone.utc)
    db.add_all([
        Lead(nome=_payload("lead_nome"), contato=_payload("lead_contato"),
             origem=_payload("lead_origem"), status=_payload("lead_status")),
        Receita(descricao_original=_payload("receita_descricao"), categoria=_payload("receita_categoria"),
                valor=10.0, origem_lancamento=_payload("receita_origem"), data_receita=agora),
        Despesa(descricao_original="despesa", categoria=_payload("despesa_categoria"),
                valor=5.0, data_despesa=agora),
        Atendimento(canal="whatsapp", pergunta=_payload("atendimento_pergunta"),
                    escalado_para_humano=True),
    ])
    db.commit()

    def _get_db_teste():
        yield db

    main_module.app.dependency_overrides[get_db] = _get_db_teste
    try:
        with TestClient(main_module.app) as client:
            client.cookies.set(NOME_COOKIE_SESSAO, _cookie_de_sessao(CHAVE_SESSAO_TESTE, {"autenticado": True}))
            resposta = client.get("/dashboard")
            assert resposta.status_code == 200
            yield resposta.text
    finally:
        main_module.app.dependency_overrides.clear()
        db.close()


@pytest.mark.parametrize("campo", CAMPOS)
def test_dashboard_escapa_cada_campo(html_dashboard, campo):
    assert html.escape(_payload(campo)) in html_dashboard
    assert _payload(campo) not in html_dashboard


def test_dashboard_nao_injeta_tag_script(html_dashboard):
    assert "<script" not in html_dashboard.lower()


# ---- Página de login: NOME_EMPRESA (título e cabeçalho) ----

@pytest.fixture
def html_login(monkeypatch):
    monkeypatch.setenv("SESSION_SECRET_KEY", CHAVE_SESSAO_TESTE)
    monkeypatch.setenv("WHATSAPP_VERIFY_TOKEN", TOKEN_VERIFICACAO_TESTE)
    monkeypatch.setenv("WHATSAPP_APP_SECRET", APP_SECRET_TESTE)
    monkeypatch.setenv("LLM_MOCK", "true")

    import src.api.login as login_module
    import src.api.main as main_module

    monkeypatch.setattr(login_module, "NOME_EMPRESA", _payload("nome_empresa"))
    main_module = importlib.reload(main_module)

    with TestClient(main_module.app) as client:
        resposta = client.get("/login")
        assert resposta.status_code == 200
        yield resposta.text


def test_login_escapa_nome_da_empresa(html_login):
    assert html.escape(_payload("nome_empresa")) in html_login
    assert _payload("nome_empresa") not in html_login


def test_login_nao_injeta_tag_script(html_login):
    assert "<script" not in html_login.lower()
