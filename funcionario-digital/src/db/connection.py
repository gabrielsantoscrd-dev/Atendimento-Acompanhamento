"""
Configuração da conexão com o banco de dados.
Usa SQLite por padrão (zero configuração), fácil de trocar por Postgres
via variável de ambiente DATABASE_URL.
"""

import os
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from dotenv import load_dotenv

from src.db.models import Base

load_dotenv()

def obter_database_url() -> str:
    """URL do banco lida do ambiente no momento da chamada (também usada pelas migrações)."""
    return os.getenv("DATABASE_URL", "sqlite:///./data/funcionario_digital.db")


DATABASE_URL = obter_database_url()

# connect_args necessário apenas para SQLite (permite uso em múltiplas threads)
connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}

engine = create_engine(DATABASE_URL, connect_args=connect_args)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def init_db():
    """Cria todas as tabelas caso não existam."""
    Base.metadata.create_all(bind=engine)


def get_db():
    """Dependency injection para uso em endpoints FastAPI."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
