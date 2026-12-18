import asyncio
import os
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request, status, Depends
from fastapi.responses import JSONResponse
from starlette.middleware.sessions import SessionMiddleware
from sqlalchemy.orm import Session
from dotenv import load_dotenv

from src.db.connection import get_db
from src.db import migracoes
from src.core import retencao, whatsapp_worker
from src.core.auth import numero_do_dono
from src.integrations import whatsapp_cloud_client
from src.api.webhooks import router as webhooks_router
from src.api.dashboard import router as dashboard_router
from src.api.login import router as login_router
from src.modules.marketing.reports import relatorio_conversao_por_canal
from src.tools.finance import gerar_relatorio_semanal
from src.core.auth import exigir_login
from src.logs.logger import logger
from src.db.backup import realizar_backup_banco
from src.tools.knowledge_base import validar_base_conhecimento

load_dotenv()

TAMANHO_MINIMO_SESSION_SECRET = 32
SESSAO_MAX_AGE_SEGUNDOS = 8 * 60 * 60  # 8 horas


def _ler_session_secret() -> str:
    """Lê SESSION_SECRET_KEY; sem valor padrão, a aplicação não sobe sem uma chave forte."""
    chave = os.getenv("SESSION_SECRET_KEY", "")
    if len(chave) < TAMANHO_MINIMO_SESSION_SECRET:
        raise RuntimeError(
            f"SESSION_SECRET_KEY ausente ou com menos de {TAMANHO_MINIMO_SESSION_SECRET} caracteres. "
            "Defina uma chave forte e única por instalação no .env, por exemplo com: "
            'python -c "import secrets; print(secrets.token_hex(32))"'
        )
    return chave


INTERVALO_BACKUP_PADRAO_HORAS = 24.0


def _intervalo_backup_segundos() -> float:
    """Lê BACKUP_INTERVAL_HORAS (padrão 24); valor inválido ou não positivo volta ao padrão."""
    bruto = os.getenv("BACKUP_INTERVAL_HORAS", str(INTERVALO_BACKUP_PADRAO_HORAS))
    try:
        horas = float(bruto)
        if horas <= 0:
            raise ValueError("deve ser positivo")
    except ValueError:
        logger.warning(
            f"BACKUP_INTERVAL_HORAS inválido ({bruto!r}); usando {INTERVALO_BACKUP_PADRAO_HORAS:g} horas."
        )
        horas = INTERVALO_BACKUP_PADRAO_HORAS
    return horas * 3600


def _executar_backup_seguro() -> None:
    """Roda o backup; qualquer falha vai para o log e nunca derruba a aplicação."""
    try:
        realizar_backup_banco()
    except Exception as exc:
        logger.error(f"Falha no backup do banco de dados: {exc}")


async def _loop_backup_periodico(intervalo_segundos: float) -> None:
    while True:
        await asyncio.sleep(intervalo_segundos)
        await asyncio.to_thread(_executar_backup_seguro)


# 1. Definição do ciclo de vida (Lifespan)
@asynccontextmanager
async def lifespan(app: FastAPI):
    # Roda ao iniciar o servidor
    if os.getenv("KNOWLEDGE_BASE_VALIDAR", "true").strip().lower() != "false":
        validar_base_conhecimento()  # não sobe com a base ausente, vazia ou em branco
    # aplica as migrações (alembic upgrade head) em thread, antes de aceitar requisições;
    # falha (e a aplicação não sobe) se o banco tiver tabelas sem alembic_version ou se o backup pré-migração falhar
    await asyncio.to_thread(migracoes.aplicar_migracoes)
    try:
        # eventos 'processando' (interrompidos) voltam a 'pendente'; 'a_enviar' seguem no envio
        await asyncio.to_thread(whatsapp_worker.recuperar_eventos)
    except Exception as exc:
        logger.error(f"Falha ao recuperar os eventos do WhatsApp na subida: {type(exc).__name__}")
    if not numero_do_dono():  # falha fechada: sem dono definido, ninguém é reconhecido como dono
        logger.warning(
            "OWNER_WHATSAPP_NUMBER ausente: ninguém é reconhecido como dono; pedidos financeiros pelo WhatsApp "
            "ficam bloqueados e os alertas ao dono não são enviados."
        )
    retencao.registrar_configuracao()  # INFO por variável de retenção desligada, WARNING por valor inválido
    if not os.getenv("WHATSAPP_TEMPLATE_ALERTA_DONO", "").strip():
        logger.warning(
            "WHATSAPP_TEMPLATE_ALERTA_DONO ausente: os alertas ao dono (inclusive os de emergência) só saem com a "
            "janela de 24 h do dono aberta; fora dela não serão enviados."
        )
    try:
        whatsapp_cloud_client.validar_configuracao()
    except RuntimeError as exc:  # só os NOMES das variáveis: sem elas as respostas não podem ser enviadas
        logger.warning(str(exc))
    _executar_backup_seguro()
    tarefas = [
        asyncio.create_task(_loop_backup_periodico(_intervalo_backup_segundos())),
        whatsapp_worker.iniciar_trabalhador(),
    ]
    try:
        yield
    finally:
        # Roda ao desligar: cancela as tarefas (backup e trabalhador do WhatsApp) e espera o término delas
        for tarefa in tarefas:
            tarefa.cancel()
        for tarefa in tarefas:
            try:
                await tarefa
            except asyncio.CancelledError:
                pass

# 2. Criação única do App
DOCS_HABILITADAS = os.getenv("ENABLE_DOCS", "false").strip().lower() == "true"

app = FastAPI(
    title="Funcionário Digital",
    version="1.1.0",
    lifespan=lifespan,
    # /docs, /redoc e /openapi.json só com ENABLE_DOCS=true
    docs_url="/docs" if DOCS_HABILITADAS else None,
    redoc_url="/redoc" if DOCS_HABILITADAS else None,
    openapi_url="/openapi.json" if DOCS_HABILITADAS else None,
)

# 3. Middlewares (Sessão deve vir antes das rotas)
app.add_middleware(
    SessionMiddleware, 
    secret_key=_ler_session_secret(),
    session_cookie="funcionario_digital_session",
    max_age=SESSAO_MAX_AGE_SEGUNDOS,
    same_site="lax",
    https_only=os.getenv("SESSION_HTTPS_ONLY", "false").strip().lower() == "true",
)

# 4. Tratamento de Erros Global
@app.exception_handler(Exception)
async def gerenciador_erros_global(request: Request, exc: Exception):
    error_details = {"path": request.url.path, "method": request.method, "error": type(exc).__name__}
    logger.error(f"ERRO CRÍTICO: {error_details}")
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"status": "erro", "mensagem": "Erro interno no servidor."}
    )

# 5. Inclusão de Roteadores
app.include_router(webhooks_router)
app.include_router(dashboard_router)
app.include_router(login_router)

# 6. Rotas Diretas
@app.get("/relatorio/semanal")
def obter_relatorio_semanal(db: Session = Depends(get_db), _usuario: str = Depends(exigir_login)):
    return gerar_relatorio_semanal(db)

@app.get("/marketing/relatorio/canal")
def obter_relatorio_marketing(db: Session = Depends(get_db), _usuario: str = Depends(exigir_login)):
    return relatorio_conversao_por_canal(db)

@app.get("/")
def raiz():
    return {"status": "ok"}
