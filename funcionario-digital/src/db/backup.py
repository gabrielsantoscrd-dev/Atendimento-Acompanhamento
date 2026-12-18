"""
Rotina de backup automático do banco de dados (focado em SQLite local).
Gera uma cópia consistente do banco (API de backup do sqlite3) em uma pasta
"backups" ao lado do próprio arquivo .db, mantendo apenas as cópias mais
recentes para evitar consumo excessivo de disco.
"""

import glob
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy.engine import make_url

from src.logs.logger import logger

COPIAS_MANTIDAS = 7
NOME_PASTA_BACKUPS = "backups"


def _caminho_do_banco(database_url: str) -> Path | None:
    """
    Caminho do arquivo SQLite descrito pela URL, ou None se o banco não for um
    arquivo SQLite. Entende caminho relativo (sqlite:///./data/x.db), absoluto
    Unix (sqlite:////app/data/x.db) e absoluto Windows (sqlite:///D:/pasta/x.db).
    """
    url = make_url(database_url)
    if not url.drivername.startswith("sqlite"):
        return None
    if not url.database or url.database == ":memory:":
        return None
    return Path(url.database)


def _copiar_com_api_sqlite(origem_path: Path, destino: Path) -> None:
    """Copia o banco com sqlite3.Connection.backup (consistente mesmo com o banco em uso)."""
    temporario = destino.with_name(destino.name + ".tmp")
    origem = sqlite3.connect(f"{origem_path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        copia = sqlite3.connect(temporario)
        try:
            origem.backup(copia)
        finally:
            copia.close()
        os.replace(temporario, destino)
    except BaseException:
        temporario.unlink(missing_ok=True)
        raise
    finally:
        origem.close()


def realizar_backup_banco() -> Path | None:
    """
    Faz o backup do banco ativo (se for SQLite) em <pasta do banco>/backups/.
    Retorna o caminho da cópia criada, ou None se nada foi feito. Se falhar,
    apenas registra o erro, sem quebrar a aplicação.
    """
    database_url = os.getenv("DATABASE_URL", "sqlite:///./data/funcionario_digital.db")

    try:
        db_path = _caminho_do_banco(database_url)
        if db_path is None:
            logger.warning("Backup automático ignorado: o banco não é um arquivo SQLite.")
            return None

        if not db_path.exists():
            # Banco ainda não foi criado (será criado pelo init_db logo em seguida)
            return None

        backup_dir = db_path.parent / NOME_PASTA_BACKUPS
        backup_dir.mkdir(parents=True, exist_ok=True)

        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
        backup_filepath = backup_dir / f"backup_{db_path.stem}_{timestamp}.db"

        _copiar_com_api_sqlite(db_path, backup_filepath)
        logger.info(f"Backup automático do banco realizado com sucesso: {backup_filepath}")

        # Limpeza: mantém apenas as cópias mais recentes DESTE banco (nome com timestamp)
        backups = sorted(
            backup_dir.glob(f"backup_{glob.escape(db_path.stem)}_[0-9]*.db"),
            key=lambda arquivo: arquivo.name,
            reverse=True,
        )
        for old_backup in backups[COPIAS_MANTIDAS:]:
            old_backup.unlink()
            logger.info(f"Backup antigo removido por rotação: {old_backup}")

        return backup_filepath

    except Exception as e:
        logger.error(f"Erro ao realizar backup automático do banco de dados: {str(e)}")
        return None
