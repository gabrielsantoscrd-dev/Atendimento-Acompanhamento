"""
Ambiente do Alembic: usa a metadata de src.db.models e a URL do banco lida de
DATABASE_URL (mesma lógica de src/db/connection.py). render_as_batch=True permite
alterar tabelas no SQLite.
"""

from alembic import context
from sqlalchemy import create_engine

from src.db.connection import obter_database_url
from src.db.models import Base

config = context.config
target_metadata = Base.metadata


def _url() -> str:
    # a URL pode vir da própria aplicação (aplicar_migracoes); na linha de comando vem do ambiente
    return config.get_main_option("sqlalchemy.url") or obter_database_url()


def run_migrations_offline() -> None:
    context.configure(
        url=_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        render_as_batch=True,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = create_engine(_url())
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=True,
            compare_type=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
