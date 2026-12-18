"""
Testes das migrações (Alembic) aplicadas na subida da aplicação. Aqui o alembic roda de
verdade (marcador migracoes_reais); nos demais testes a subida da app não migra.
"""

import hashlib
import sqlite3
from pathlib import Path

import pytest
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect

import src.db.migracoes as migracoes
from src.db.models import Base
from tests.test_webhook_auth import ambiente  # noqa: F401  (fixture: variáveis obrigatórias da app)

pytestmark = pytest.mark.migracoes_reais

RAIZ = Path(__file__).resolve().parents[1]


@pytest.fixture
def banco(tmp_path, monkeypatch):
    caminho = tmp_path / "dados" / "app.db"  # a pasta ainda não existe
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{caminho.as_posix()}")
    return caminho


def _tabelas(caminho: Path) -> set[str]:
    con = sqlite3.connect(caminho)
    try:
        return {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        con.close()


def _versao(caminho: Path):
    con = sqlite3.connect(caminho)
    try:
        return con.execute("SELECT version_num FROM alembic_version").fetchone()
    finally:
        con.close()


def _head() -> str:
    return ScriptDirectory.from_config(migracoes._config_alembic("sqlite://")).get_current_head()


def _impressao_digital(caminho: Path):
    """Bytes do arquivo + dump lógico: se algo for alterado, muda."""
    con = sqlite3.connect(caminho)
    try:
        dump = list(con.iterdump())
    finally:
        con.close()
    return hashlib.sha256(caminho.read_bytes()).hexdigest(), dump


# ---- Banco vazio ----

def test_banco_inexistente_sobe_com_o_schema_completo(banco):
    assert not banco.exists()

    migracoes.aplicar_migracoes()

    assert _tabelas(banco) == set(Base.metadata.tables) | {"alembic_version"}
    assert _versao(banco) == (_head(),)


def test_banco_vazio_existente_tambem_e_migrado(banco):
    banco.parent.mkdir()
    sqlite3.connect(banco).close()  # arquivo vazio, sem tabelas

    migracoes.aplicar_migracoes()

    assert _tabelas(banco) == set(Base.metadata.tables) | {"alembic_version"}


def test_schema_migrado_e_igual_a_metadata_atual(banco):
    migracoes.aplicar_migracoes()

    engine = create_engine(f"sqlite:///{banco.as_posix()}")
    try:
        with engine.connect() as conexao:
            contexto = MigrationContext.configure(conexao, opts={"compare_type": True})
            assert compare_metadata(contexto, Base.metadata) == []
    finally:
        engine.dispose()


# ---- Banco com tabelas e sem alembic_version ----

def test_banco_com_tabelas_sem_alembic_version_falha_e_nao_e_alterado(banco):
    banco.parent.mkdir()
    con = sqlite3.connect(banco)
    con.execute("CREATE TABLE leads (id INTEGER PRIMARY KEY, nome TEXT)")
    con.execute("INSERT INTO leads (nome) VALUES ('Ana')")
    con.commit()
    con.close()
    antes = _impressao_digital(banco)

    with pytest.raises(RuntimeError, match="alembic stamp head") as erro:
        migracoes.aplicar_migracoes()

    assert "NADA foi alterado" in str(erro.value)
    assert "recrie o banco" in str(erro.value)
    assert _impressao_digital(banco) == antes
    assert "alembic_version" not in _tabelas(banco)
    assert not (banco.parent / "backups").exists()


def test_app_nao_sobe_com_banco_sem_alembic_version(banco, ambiente):  # noqa: F811
    banco.parent.mkdir()
    con = sqlite3.connect(banco)
    con.execute("CREATE TABLE leads (id INTEGER PRIMARY KEY, nome TEXT)")
    con.commit()
    con.close()
    antes = _impressao_digital(banco)
    import src.api.main as main_module

    with pytest.raises(RuntimeError, match="alembic stamp head"):
        with TestClient(main_module.app):
            pass

    assert _impressao_digital(banco) == antes


def test_app_sobe_com_banco_novo_e_cria_o_schema(banco, ambiente):  # noqa: F811
    import src.api.main as main_module

    with TestClient(main_module.app) as client:
        assert client.get("/").status_code == 200

    assert _tabelas(banco) == set(Base.metadata.tables) | {"alembic_version"}


# ---- Banco versionado ----

def test_banco_versionado_preserva_os_dados_ao_reiniciar(banco):
    migracoes.aplicar_migracoes()
    con = sqlite3.connect(banco)
    con.execute("INSERT INTO leads (nome, contato) VALUES ('Ana', 'ana@exemplo.com')")
    con.commit()
    con.close()

    migracoes.aplicar_migracoes()  # "reinício"

    con = sqlite3.connect(banco)
    try:
        assert con.execute("SELECT nome, contato FROM leads").fetchall() == [("Ana", "ana@exemplo.com")]
    finally:
        con.close()
    assert _versao(banco) == (_head(),)
    assert not (banco.parent / "backups").exists()  # nada pendente: sem backup extra


def _criar_banco_versionado_com_pendencia(caminho: Path):
    """alembic_version vazia: banco versionado, mas com a migração baseline pendente."""
    caminho.parent.mkdir()
    con = sqlite3.connect(caminho)
    con.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)")
    con.commit()
    con.close()


def test_backup_roda_antes_de_aplicar_as_pendencias(banco, monkeypatch):
    _criar_banco_versionado_com_pendencia(banco)
    tabelas_no_backup = []
    backup_real = migracoes.realizar_backup_banco

    def backup_espiao():
        tabelas_no_backup.append(_tabelas(banco))  # schema no momento do backup
        return backup_real()

    monkeypatch.setattr(migracoes, "realizar_backup_banco", backup_espiao)

    migracoes.aplicar_migracoes()

    assert tabelas_no_backup == [{"alembic_version"}]  # antes de criar as tabelas
    assert len(list((banco.parent / "backups").glob("backup_app_*.db"))) == 1
    assert _tabelas(banco) == set(Base.metadata.tables) | {"alembic_version"}


def test_falha_de_backup_aborta_a_migracao(banco, monkeypatch):
    _criar_banco_versionado_com_pendencia(banco)
    antes = _impressao_digital(banco)
    monkeypatch.setattr(migracoes, "realizar_backup_banco", lambda: None)  # backup falhou

    with pytest.raises(RuntimeError, match="backup"):
        migracoes.aplicar_migracoes()

    assert _impressao_digital(banco) == antes
    assert _tabelas(banco) == {"alembic_version"}  # nenhuma tabela foi criada


def test_falha_de_backup_impede_a_app_de_subir(banco, ambiente, monkeypatch):  # noqa: F811
    _criar_banco_versionado_com_pendencia(banco)
    monkeypatch.setattr(migracoes, "realizar_backup_banco", lambda: None)
    import src.api.main as main_module

    with pytest.raises(RuntimeError, match="backup"):
        with TestClient(main_module.app):
            pass


# ---- Arquivos e configuração ----

def test_create_all_nao_e_usado_na_subida_da_app():
    codigo = (RAIZ / "src" / "api" / "main.py").read_text(encoding="utf-8")
    assert "create_all" not in codigo and "init_db" not in codigo
    assert "aplicar_migracoes" in codigo


def test_arquivos_do_alembic_existem_e_a_baseline_nao_tem_dados():
    assert (RAIZ / "alembic.ini").is_file()
    env = (RAIZ / "migrations" / "env.py").read_text(encoding="utf-8")
    assert "render_as_batch=True" in env and "Base.metadata" in env and "obter_database_url" in env
    versoes = sorted((RAIZ / "migrations" / "versions").glob("*.py"))
    assert [v.name for v in versoes] == ["0001_baseline.py", "0002_whatsapp_eventos.py", "0003_atendimentos_motivo.py",
                                         "0004_contato_em_atendimentos_e_logs.py", "0005_contatos.py"]
    for versao in versoes:  # só DDL: nenhuma migração carrega dados ou seed
        conteudo = versao.read_text(encoding="utf-8").lower()
        assert "bulk_insert" not in conteudo and "op.execute" not in conteudo and "insert" not in conteudo
    assert _head() == "0005"
    assert "down_revision = '0001'" in versoes[1].read_text(encoding="utf-8")
    assert "down_revision = '0002'" in versoes[2].read_text(encoding="utf-8")
    assert "down_revision = '0003'" in versoes[3].read_text(encoding="utf-8")
    assert "down_revision = '0004'" in versoes[4].read_text(encoding="utf-8")


def test_dockerignore_nao_exclui_as_migracoes():
    exclusoes = [l.strip() for l in (RAIZ / ".dockerignore").read_text(encoding="utf-8").splitlines()]
    assert not any(l.strip("/*") in ("migrations", "alembic.ini") or l.startswith(("migrations", "alembic")) for l in exclusoes)


def test_alembic_esta_fixado_no_requirements():
    linhas = (RAIZ / "requirements.txt").read_text(encoding="utf-8").splitlines()
    assert any(l.startswith("alembic==") for l in linhas)
