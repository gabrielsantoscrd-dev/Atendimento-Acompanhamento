"""
Migrações do banco (Alembic) aplicadas na inicialização da aplicação.

Casos tratados por aplicar_migracoes():
- banco inexistente ou vazio: cria o schema (alembic upgrade head);
- banco com tabelas e SEM alembic_version: NÃO altera nada e falha com mensagem clara
  (o operador confere o schema e roda "alembic stamp head", ou recria o banco);
- banco já versionado: se houver migrações pendentes, faz ANTES o backup (src/db/backup.py)
  e só então aplica; se o backup falhar, a subida é abortada.
"""

from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect
from sqlalchemy.engine import make_url

from src.db.backup import _caminho_do_banco, realizar_backup_banco
from src.db.connection import obter_database_url
from src.logs.logger import logger

RAIZ_PROJETO = Path(__file__).resolve().parents[2]
ALEMBIC_INI = RAIZ_PROJETO / "alembic.ini"


def _config_alembic(url: str) -> Config:
    config = Config(str(ALEMBIC_INI))
    config.set_main_option("script_location", str(RAIZ_PROJETO / "migrations"))
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    return config


def _estado_do_banco(url: str) -> tuple[str, str | None]:
    """Retorna ("vazio" | "sem_versao" | "versionado", revisão atual) sem alterar o banco."""
    engine = create_engine(url)
    try:
        tabelas = set(inspect(engine).get_table_names())
        if "alembic_version" in tabelas:
            with engine.connect() as conexao:
                return "versionado", MigrationContext.configure(conexao).get_current_revision()
        return ("vazio" if not tabelas else "sem_versao"), None
    finally:
        engine.dispose()


def aplicar_migracoes() -> None:
    url = obter_database_url()
    caminho = _caminho_do_banco(url)
    if caminho is not None:
        caminho.parent.mkdir(parents=True, exist_ok=True)

    config = _config_alembic(url)
    head = ScriptDirectory.from_config(config).get_current_head()
    estado, atual = _estado_do_banco(url)

    if estado == "sem_versao":
        raise RuntimeError(
            f"O banco {make_url(url).render_as_string(hide_password=True)} já tem tabelas, mas não tem a tabela "
            "alembic_version (nunca foi versionado). NADA foi alterado. Confira o schema e rode "
            "'alembic stamp head' manualmente (na pasta do projeto, com DATABASE_URL apontando para este banco), "
            "ou recrie o banco."
        )

    if estado == "versionado":
        if atual == head:
            logger.info("Schema do banco já está na versão mais recente.")
            return
        if caminho is not None:
            if realizar_backup_banco() is None:
                raise RuntimeError(
                    "O backup antes da migração do banco falhou: a migração foi abortada e a aplicação não vai subir. "
                    "Corrija o problema do backup (veja o log) e reinicie."
                )
        else:
            logger.warning("Banco que não é um arquivo SQLite: migração aplicada sem backup automático.")

    logger.info(f"Aplicando migrações do banco (estado: {estado}, revisão atual: {atual}, destino: {head}).")
    command.upgrade(config, "head")
