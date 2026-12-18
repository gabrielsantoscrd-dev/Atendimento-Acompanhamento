"""
Motivo gravado: migração 0003 (coluna atendimentos.motivo), escalonamento e trava de emergência gravam o motivo
(truncado a 100 caracteres) e o dashboard o mostra escapado, com emergência e crise primeiro.
"""

import importlib
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import src.core.agent as agent
import src.db.migracoes as migracoes
from src.config.business_config import MOTIVO_CRISE, MOTIVO_EMERGENCIA
from src.db.models import Atendimento, Base
from src.tools import escalate
from tests.test_auth import (
    APP_SECRET_TESTE, CHAVE_SESSAO_TESTE, NOME_COOKIE_SESSAO, TOKEN_VERIFICACAO_TESTE, _cookie_de_sessao,
)
from tests.test_webhook_auth import ambiente  # noqa: F401  (fixture)

CLIENTE = "5511987654321"


# ---- Migração 0003 ----

@pytest.mark.migracoes_reais
def test_0003_aplica_sobre_um_banco_na_revisao_0002_com_dados_e_os_preserva(tmp_path, monkeypatch):
    caminho = tmp_path / "dados" / "app.db"
    url = f"sqlite:///{caminho.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    caminho.parent.mkdir()
    command.upgrade(migracoes._config_alembic(url), "0002")  # banco como estava antes desta migração

    con = sqlite3.connect(caminho)
    colunas_antes = [r[1] for r in con.execute("PRAGMA table_info(atendimentos)")]
    con.execute("INSERT INTO leads (nome, contato) VALUES ('Ana', '5511900001111')")
    con.execute("INSERT INTO atendimentos (lead_id, canal, pergunta, escalado_para_humano) "
                "VALUES (1, 'whatsapp', 'pergunta antiga', 1)")
    con.execute("INSERT INTO atendimentos (canal, pergunta, escalado_para_humano) VALUES ('chat', 'outra', 0)")
    con.commit()
    con.close()
    assert "motivo" not in colunas_antes

    migracoes.aplicar_migracoes()  # versionado e com pendência: backup antes, depois o upgrade

    con = sqlite3.connect(caminho)
    try:
        info = {r[1]: r for r in con.execute("PRAGMA table_info(atendimentos)")}
        assert "motivo" in info and info["motivo"][2].upper().startswith("VARCHAR(100)") and info["motivo"][3] == 0  # anulável
        linhas = con.execute("SELECT lead_id, canal, pergunta, escalado_para_humano, motivo FROM atendimentos ORDER BY id").fetchall()
        assert linhas == [(1, "whatsapp", "pergunta antiga", 1, None), (None, "chat", "outra", 0, None)]
        assert con.execute("SELECT nome, contato FROM leads").fetchall() == [("Ana", "5511900001111")]
        assert con.execute("SELECT version_num FROM alembic_version").fetchone() == (ScriptDirectory.from_config(migracoes._config_alembic("sqlite://")).get_current_head(),)
    finally:
        con.close()
    assert len(list((caminho.parent / "backups").glob("backup_app_*.db"))) == 1  # o backup pré-migração existe


@pytest.mark.migracoes_reais
def test_0003_tem_downgrade_que_preserva_os_dados(tmp_path, monkeypatch):
    caminho = tmp_path / "app.db"
    url = f"sqlite:///{caminho.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    config = migracoes._config_alembic(url)
    command.upgrade(config, "head")
    con = sqlite3.connect(caminho)
    con.execute("INSERT INTO atendimentos (canal, pergunta, motivo) VALUES ('chat', 'p', 'm')")
    con.commit()
    con.close()

    command.downgrade(config, "0002")

    con = sqlite3.connect(caminho)
    try:
        assert "motivo" not in [r[1] for r in con.execute("PRAGMA table_info(atendimentos)")]
        assert con.execute("SELECT pergunta FROM atendimentos").fetchall() == [("p",)]
    finally:
        con.close()


# ---- Gravação do motivo ----

@pytest.fixture
def db(monkeypatch):
    monkeypatch.setattr("src.tools.conversation_history._redis_client", None)
    monkeypatch.setattr("src.tools.escalate.notificar_escalonamento", lambda *a, **k: None)
    monkeypatch.setattr("src.tools.escalate.notificar_emergencia", lambda *a, **k: None)
    monkeypatch.setattr("src.tools.escalate.notificar_crise", lambda *a, **k: None)
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    sessao = sessionmaker(bind=engine)()
    yield sessao
    sessao.close()


def test_escalonamento_comum_grava_o_motivo(db):
    escalate.escalar_para_humano(db, {"motivo": "reclamação", "pergunta_original": "p"})

    assert db.query(Atendimento).one().motivo == "reclamação"


def test_o_motivo_e_truncado_a_100_caracteres(db):
    escalate.escalar_para_humano(db, {"motivo": "m" * 250, "pergunta_original": "p"})

    assert db.query(Atendimento).one().motivo == "m" * 100


def test_motivo_ausente_ou_vazio_fica_nulo(db):
    escalate.escalar_para_humano(db, {"motivo": "   ", "pergunta_original": "p"})
    escalate.escalar_para_humano(db, {"pergunta_original": "q"})

    assert [a.motivo for a in db.query(Atendimento).order_by(Atendimento.id)] == [None, None]


def test_pela_ferramenta_do_remetente_o_motivo_tambem_e_gravado(db):
    escalate.escalar_para_humano_do_remetente(db, {"motivo": "pedido de agendamento", "pergunta_original": "p"}, CLIENTE)

    assert db.query(Atendimento).one().motivo == "pedido de agendamento"


@pytest.mark.parametrize("mensagem, motivo", [
    ("estou com dor no peito", MOTIVO_EMERGENCIA),
    ("quero me matar", MOTIVO_CRISE),
])
def test_a_trava_grava_o_motivo_fixo(db, mensagem, motivo):
    agent.processar_mensagem(db, mensagem, contato=CLIENTE)

    atendimento = db.query(Atendimento).one()
    assert atendimento.motivo == motivo and len(motivo) <= 100


# ---- Dashboard ----

@pytest.fixture
def html_dashboard(monkeypatch):
    monkeypatch.setenv("SESSION_SECRET_KEY", CHAVE_SESSAO_TESTE)
    monkeypatch.setenv("WHATSAPP_VERIFY_TOKEN", TOKEN_VERIFICACAO_TESTE)
    monkeypatch.setenv("WHATSAPP_APP_SECRET", APP_SECRET_TESTE)
    monkeypatch.setenv("LLM_MOCK", "true")

    import src.api.main as main_module
    from src.db.connection import get_db

    main_module = importlib.reload(main_module)
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    sessao = sessionmaker(bind=engine)()
    agora = datetime.now(timezone.utc)

    def _atendimento(minutos_atras, pergunta, motivo):
        sessao.add(Atendimento(canal="whatsapp", pergunta=pergunta, motivo=motivo, escalado_para_humano=True,
                               criado_em=agora - timedelta(minutes=minutos_atras)))

    _atendimento(1, "COMUM-RECENTE", "reclamação")
    _atendimento(30, "EMERGENCIA-ANTIGA", MOTIVO_EMERGENCIA)
    _atendimento(20, "COMUM-MEIO", "<script>motivo</script>")
    _atendimento(60, "CRISE-MAIS-ANTIGA", MOTIVO_CRISE)
    _atendimento(5, "COMUM-SEM-MOTIVO", None)
    sessao.commit()

    def _get_db_teste():
        yield sessao

    main_module.app.dependency_overrides[get_db] = _get_db_teste
    try:
        with TestClient(main_module.app) as client:
            client.cookies.set(NOME_COOKIE_SESSAO, _cookie_de_sessao(CHAVE_SESSAO_TESTE, {"autenticado": True}))
            resposta = client.get("/dashboard")
            assert resposta.status_code == 200
            yield resposta.text
    finally:
        main_module.app.dependency_overrides.clear()
        sessao.close()


def test_dashboard_mostra_a_coluna_motivo_e_os_motivos(html_dashboard):
    assert "<th>Motivo</th>" in html_dashboard
    assert "reclamação" in html_dashboard and MOTIVO_EMERGENCIA in html_dashboard and MOTIVO_CRISE in html_dashboard


def test_motivo_com_script_sai_escapado(html_dashboard):
    assert "<script>motivo</script>" not in html_dashboard
    assert "&lt;script&gt;motivo&lt;/script&gt;" in html_dashboard
    assert "<script" not in html_dashboard.lower()


def test_emergencia_e_crise_aparecem_primeiro_depois_os_mais_recentes(html_dashboard):
    ordem = [html_dashboard.index(p) for p in (
        "EMERGENCIA-ANTIGA",  # urgente, 30 min atrás
        "CRISE-MAIS-ANTIGA",  # urgente, 60 min atrás
        "COMUM-RECENTE",  # comum, 1 min atrás
        "COMUM-SEM-MOTIVO",  # comum, 5 min atrás
        "COMUM-MEIO",  # comum, 20 min atrás
    )]

    assert ordem == sorted(ordem)  # urgentes primeiro (do mais recente), depois os comuns (do mais recente)


def test_o_resto_do_dashboard_continua_com_as_mesmas_secoes(html_dashboard):
    for secao in ("Atendimentos Escalados para Humano", "Pergunta", "aguardando humano"):
        assert secao in html_dashboard
