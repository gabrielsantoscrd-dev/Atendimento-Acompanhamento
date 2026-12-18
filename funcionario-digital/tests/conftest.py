"""
Configuração global dos testes: a suíte NUNCA usa banco real.

Este arquivo é carregado antes de qualquer teste importar src.db.connection,
então define aqui um DATABASE_URL temporário e LLM_MOCK=true. Se o ambiente já
trouxer um DATABASE_URL apontando para dentro de data/ ou clientes/ do projeto,
a execução é abortada.
"""

import atexit
import os
import shutil
import tempfile
from pathlib import Path

import pytest
from sqlalchemy.engine import make_url

PROJETO = Path(__file__).resolve().parents[1]
PASTAS_PROIBIDAS = (PROJETO / "data", PROJETO / "clientes")


def _aponta_para_pasta_proibida(database_url: str | None) -> bool:
    if not database_url:
        return False
    try:
        url = make_url(database_url)
    except Exception:
        return False
    if not url.drivername.startswith("sqlite") or not url.database or url.database == ":memory:":
        return False
    caminho = Path(url.database).resolve()
    return any(caminho == pasta or pasta in caminho.parents for pasta in PASTAS_PROIBIDAS)


if _aponta_para_pasta_proibida(os.environ.get("DATABASE_URL")):
    pytest.exit(
        "DATABASE_URL aponta para dentro de data/ ou clientes/ do projeto (banco real). "
        "A suíte não roda contra bancos reais: remova a variável ou use um caminho temporário.",
        returncode=4,
    )

_pasta_temporaria = tempfile.mkdtemp(prefix="funcionario-digital-testes-")
atexit.register(shutil.rmtree, _pasta_temporaria, ignore_errors=True)

os.environ["DATABASE_URL"] = f"sqlite:///{(Path(_pasta_temporaria) / 'testes.db').as_posix()}"
os.environ["LLM_MOCK"] = "true"
os.environ["KNOWLEDGE_BASE_VALIDAR"] = "false"  # os testes de validação ativam com monkeypatch


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "migracoes_reais: executa o alembic de verdade (por padrão a subida da app não migra nos testes)"
    )
    config.addinivalue_line(
        "markers",
        "trabalhador_real: sobe o trabalhador da caixa do WhatsApp de verdade (por padrão a subida da app não o inicia)",
    )


@pytest.fixture(autouse=True)
def _sem_migracoes_na_subida_da_app(request, monkeypatch):
    """
    As fixtures criam tabelas pela metadata (rápido) e a subida da app nos testes não roda o
    alembic. Os testes de migração são marcados com migracoes_reais e usam o alembic de verdade.
    """
    if request.node.get_closest_marker("migracoes_reais"):
        return
    import src.db.migracoes as migracoes

    monkeypatch.setattr(migracoes, "aplicar_migracoes", lambda: None)


@pytest.fixture(autouse=True)
def _sem_trabalhador_do_whatsapp_na_subida_da_app(request, monkeypatch):
    """
    Por padrão a subida da app nos testes não recupera eventos nem processa a caixa do WhatsApp
    (as fixtures usam bancos próprios). Os testes do trabalhador usam o marcador trabalhador_real.
    """
    if request.node.get_closest_marker("trabalhador_real"):
        return
    import asyncio

    import src.core.whatsapp_worker as trabalhador

    async def _dormir():
        await asyncio.sleep(3600)

    monkeypatch.setattr(trabalhador, "recuperar_eventos", lambda: 0)
    monkeypatch.setattr(trabalhador, "iniciar_trabalhador", lambda: asyncio.create_task(_dormir()))


@pytest.fixture(autouse=True)
def _reinicia_o_estado_em_memoria_compartilhado():
    """
    Estado global em memória da aplicação que um teste pode deixar para o seguinte (a ordem da suíte não pode importar):
    cache da base de conhecimento e das tags de campanha, tentativas de login por IP, avisos únicos de configuração e os
    controles de tempo do trabalhador do WhatsApp. Só mexe nos módulos JÁ importados (não força imports).
    """
    import sys

    def reiniciar():
        for nome, atributo, valor in (
            ("src.tools.knowledge_base", "_cache", None),
            ("src.tools.campaign_tracking", "_cache", None),
            ("src.core.whatsapp_worker", "_ultima_limpeza", None),
            ("src.core.whatsapp_worker", "_ultimo_alerta_de_erros", None),
        ):
            modulo = sys.modules.get(nome)
            if modulo is not None:
                setattr(modulo, atributo, valor)
        login = sys.modules.get("src.api.login")
        if login is not None:
            login._tentativas_login.clear()
        fuso = sys.modules.get("src.core.fuso")
        if fuso is not None:
            fuso._ja_avisadas.clear()

    reiniciar()
    yield
    reiniciar()


@pytest.fixture(autouse=True)
def _zera_alertas_identicos_em_memoria():
    """O controle de alertas idênticos (10 min) é global em memória: cada teste começa do zero."""
    import src.tools.notifications as notificacoes

    notificacoes._zerar_controles()
    yield
    notificacoes._zerar_controles()
