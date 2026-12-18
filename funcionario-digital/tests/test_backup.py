"""
Testes do backup do banco SQLite e do agendamento no lifespan da aplicação.
"""

import asyncio
import logging
import os
import sqlite3
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import src.db.backup as backup
from tests.test_auth import APP_SECRET_TESTE, CHAVE_SESSAO_TESTE, TOKEN_VERIFICACAO_TESTE

RAIZ = Path(__file__).resolve().parents[1]


def _criar_banco(caminho: Path) -> Path:
    caminho.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(caminho)
    con.execute("CREATE TABLE clientes (id INTEGER PRIMARY KEY, nome TEXT)")
    con.execute("INSERT INTO clientes (nome) VALUES ('Ana Backup')")
    con.commit()
    con.close()
    return caminho


@pytest.fixture
def banco(tmp_path, monkeypatch):
    caminho = _criar_banco(tmp_path / "dados" / "meubanco.db")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{caminho.as_posix()}")
    return caminho


def _preparar_app(monkeypatch):
    monkeypatch.setenv("SESSION_SECRET_KEY", CHAVE_SESSAO_TESTE)
    monkeypatch.setenv("WHATSAPP_VERIFY_TOKEN", TOKEN_VERIFICACAO_TESTE)
    monkeypatch.setenv("WHATSAPP_APP_SECRET", APP_SECRET_TESTE)
    monkeypatch.setenv("LLM_MOCK", "true")


# ---- Conteúdo e localização ----

def test_backup_gera_arquivo_restauravel(banco):
    copia = backup.realizar_backup_banco()

    assert copia is not None and copia.exists()
    con = sqlite3.connect(copia)
    try:
        assert con.execute("SELECT nome FROM clientes").fetchone() == ("Ana Backup",)
        assert con.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    finally:
        con.close()


def test_backup_nao_deixa_arquivo_temporario(banco):
    backup.realizar_backup_banco()
    assert list((banco.parent / "backups").glob("*.tmp")) == []


def test_pasta_de_backup_fica_ao_lado_do_banco_e_nao_no_diretorio_atual(banco, tmp_path, monkeypatch):
    outro_cwd = tmp_path / "outro_cwd"
    outro_cwd.mkdir()
    monkeypatch.chdir(outro_cwd)

    copia = backup.realizar_backup_banco()

    assert copia.parent == banco.parent / "backups"
    assert not (outro_cwd / "data").exists()


def test_banco_relativo_gera_backup_ao_lado_do_banco(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _criar_banco(tmp_path / "data" / "rel.db")
    monkeypatch.setenv("DATABASE_URL", "sqlite:///./data/rel.db")

    copia = backup.realizar_backup_banco()

    assert copia is not None
    assert copia.resolve().parent == (tmp_path / "data" / "backups").resolve()


# ---- Interpretação das URLs ----

def test_url_absoluta_estilo_windows_e_interpretada():
    caminho = backup._caminho_do_banco("sqlite:///D:/pasta/arquivo.db")
    assert str(caminho).replace("\\", "/") == "D:/pasta/arquivo.db"
    if os.name == "nt":
        assert caminho.is_absolute()


def test_url_absoluta_unix_e_relativa():
    assert backup._caminho_do_banco("sqlite:////app/data/x.db") == Path("/app/data/x.db")
    assert backup._caminho_do_banco("sqlite:///./data/x.db") == Path("./data/x.db")


@pytest.mark.parametrize("url", ["postgresql://u:p@host/db", "sqlite://", "sqlite:///:memory:"])
def test_banco_que_nao_e_arquivo_sqlite_gera_aviso_e_nao_faz_nada(url, tmp_path, monkeypatch, caplog):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", url)

    with caplog.at_level(logging.WARNING, logger="funcionario-digital"):
        assert backup.realizar_backup_banco() is None

    assert any(r.levelno == logging.WARNING for r in caplog.records)
    assert list(tmp_path.iterdir()) == []


# ---- Rotação ----

def test_mantem_exatamente_7_copias_e_as_mais_recentes(banco):
    pasta = banco.parent / "backups"
    pasta.mkdir()
    for i in range(10):
        (pasta / f"backup_meubanco_20260101_00000{i}_000000.db").write_bytes(b"antigo")

    nova = backup.realizar_backup_banco()

    copias = sorted(pasta.glob("backup_meubanco_*.db"))
    assert len(copias) == backup.COPIAS_MANTIDAS == 7
    assert nova in copias
    assert not (pasta / "backup_meubanco_20260101_000000_000000.db").exists()  # a mais antiga saiu
    assert (pasta / "backup_meubanco_20260101_000005_000000.db").exists()


def test_rotacao_nao_apaga_backups_de_outros_bancos(tmp_path, monkeypatch):
    banco = _criar_banco(tmp_path / "dados" / "test.db")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{banco.as_posix()}")
    pasta = banco.parent / "backups"
    pasta.mkdir()
    outros = [pasta / f"backup_test_auth_20260101_00000{i}.db" for i in range(9)]
    for arquivo in outros:
        arquivo.write_bytes(b"de outro banco")

    backup.realizar_backup_banco()

    assert all(a.exists() for a in outros)


class _RelogioQueAvanca:
    """Relógio falso de backup.datetime: cada leitura avança 1 microssegundo (o nome do arquivo leva microssegundos)."""

    def __init__(self):
        self.n = 0

    def now(self, tz=None):
        self.n += 1
        return datetime(2026, 11, 21, 12, 0, 0, self.n, tzinfo=tz)


def test_varios_backups_seguidos_geram_arquivos_distintos(banco, monkeypatch):
    monkeypatch.setattr(backup, "datetime", _RelogioQueAvanca())  # sem sleep: a resolução do relógio real não importa
    copias = set()
    for _ in range(3):
        copias.add(backup.realizar_backup_banco())
    assert len(copias) == 3


async def _esperar_condicao(condicao, limite: float = 15.0):
    """Espera por uma CONDIÇÃO (não por um tempo fixo): sai assim que ela vale; falha só se passar do limite de segurança."""
    fim = asyncio.get_running_loop().time() + limite
    while not condicao():
        if asyncio.get_running_loop().time() > fim:
            raise AssertionError("a condição não foi atendida dentro do limite de segurança")
        await asyncio.sleep(0.01)


# ---- Com DATABASE_URL temporário nada vai para ./data/backups do diretório atual ----

def test_inicio_da_app_com_banco_temporario_nao_grava_em_data_backups_do_cwd(banco, tmp_path, monkeypatch):
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    _preparar_app(monkeypatch)
    import src.api.main as main_module

    with TestClient(main_module.app):
        pass

    assert not (cwd / "data").exists()
    assert (banco.parent / "backups").is_dir()


# ---- Agendamento no lifespan ----

def test_intervalo_padrao_e_24_horas_e_valor_invalido_volta_ao_padrao(monkeypatch):
    _preparar_app(monkeypatch)
    import src.api.main as main_module

    monkeypatch.delenv("BACKUP_INTERVAL_HORAS", raising=False)
    assert main_module._intervalo_backup_segundos() == 24 * 3600
    monkeypatch.setenv("BACKUP_INTERVAL_HORAS", "6")
    assert main_module._intervalo_backup_segundos() == 6 * 3600
    for invalido in ("abc", "0", "-3"):
        monkeypatch.setenv("BACKUP_INTERVAL_HORAS", invalido)
        assert main_module._intervalo_backup_segundos() == 24 * 3600


def test_tarefa_periodica_roda_e_e_cancelada_no_encerramento(banco, monkeypatch):
    _preparar_app(monkeypatch)
    monkeypatch.setenv("BACKUP_INTERVAL_HORAS", "0.00002")  # ~72 ms
    import src.api.main as main_module

    async def cenario():
        async with main_module.lifespan(main_module.app):
            pendentes = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
            # a tarefa de backup (a do trabalhador do WhatsApp é um dublê ocioso nos testes)
            assert sum(1 for t in pendentes if t.get_coro().__name__ == "_loop_backup_periodico") == 1
            await _esperar_condicao(lambda: len(list((banco.parent / "backups").glob("backup_meubanco_*.db"))) >= 2)
        return [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]

    sobraram = asyncio.run(cenario())

    assert sobraram == []
    assert len(list((banco.parent / "backups").glob("backup_meubanco_*.db"))) >= 2  # inicial + periódico


def test_falha_de_backup_nao_derruba_a_aplicacao(banco, monkeypatch, caplog):
    _preparar_app(monkeypatch)
    monkeypatch.setenv("BACKUP_INTERVAL_HORAS", "0.00002")
    import src.api.main as main_module

    def _falha():
        raise RuntimeError("disco cheio")

    monkeypatch.setattr(main_module, "realizar_backup_banco", _falha)

    async def cenario():
        async with main_module.lifespan(main_module.app):
            await _esperar_condicao(  # espera a tarefa periódica falhar (e registrar), sem tempo fixo
                lambda: sum("disco cheio" in r.getMessage() for r in caplog.records) >= 2)

    with caplog.at_level(logging.ERROR, logger="funcionario-digital"):
        asyncio.run(cenario())  # não pode levantar exceção

    assert any("disco cheio" in r.getMessage() for r in caplog.records)

    with TestClient(main_module.app) as client:  # a aplicação continua respondendo
        assert client.get("/").status_code == 200


# ---- conftest: aborta se DATABASE_URL apontar para banco real ----

def test_conftest_aborta_com_database_url_dentro_de_data_do_projeto(tmp_path):
    env = {**os.environ, "DATABASE_URL": f"sqlite:///{(RAIZ / 'data' / 'funcionario_digital.db').as_posix()}"}
    resultado = subprocess.run(
        [sys.executable, "-m", "pytest", str(RAIZ / "tests" / "test_deploy_config.py"),
         "--collect-only", "-q", "-p", "no:cacheprovider", "--rootdir", str(tmp_path)],
        env=env, cwd=tmp_path, capture_output=True, text=True, timeout=120,
    )
    assert resultado.returncode != 0
    assert "banco real" in (resultado.stdout + resultado.stderr)


# ---- .env.example ----

@pytest.mark.parametrize("caminho", [
    RAIZ.parent / ".env.example",
    RAIZ / ".env.example",
    RAIZ / "clientes" / "_template" / ".env.example",
])
def test_env_example_documenta_backup_interval_horas(caminho):
    linhas = caminho.read_text(encoding="utf-8").splitlines()
    assert linhas.count("BACKUP_INTERVAL_HORAS=24") == 1
    anteriores = linhas[: linhas.index("BACKUP_INTERVAL_HORAS=24")]
    assert anteriores[-1].startswith("#") and "horas" in "\n".join(anteriores[-3:])
