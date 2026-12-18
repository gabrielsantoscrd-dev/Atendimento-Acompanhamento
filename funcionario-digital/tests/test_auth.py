"""
Testes de autenticação.

O dashboard usa login por sessão (cookie), com página própria (/login).
Os endpoints /relatorio/semanal e /marketing/* continuam com HTTP Basic
Auth, pensados para chamadas de script/cron.
"""

import base64
import importlib
import json

import itsdangerous
import pytest
from fastapi.testclient import TestClient

CHAVE_SESSAO_TESTE = "k" * 40
TOKEN_VERIFICACAO_TESTE = "v" * 40
APP_SECRET_TESTE = "segredo-do-app-da-meta-de-teste"
NOME_COOKIE_SESSAO = "funcionario_digital_session"


def _cookie_de_sessao(chave: str, dados: dict) -> str:
    """Monta um cookie de sessão no mesmo formato do SessionMiddleware do Starlette."""
    bruto = base64.b64encode(json.dumps(dados).encode("utf-8"))
    return itsdangerous.TimestampSigner(chave).sign(bruto).decode("utf-8")


def _recarregar_main():
    import src.api.main as main_module
    return importlib.reload(main_module)


@pytest.fixture
def client_com_auth_configurada(monkeypatch, tmp_path):
    db_file = tmp_path / "test_auth.db"
    monkeypatch.setenv("SESSION_SECRET_KEY", CHAVE_SESSAO_TESTE)
    monkeypatch.setenv("WHATSAPP_VERIFY_TOKEN", TOKEN_VERIFICACAO_TESTE)
    monkeypatch.setenv("WHATSAPP_APP_SECRET", APP_SECRET_TESTE)
    monkeypatch.delenv("SESSION_HTTPS_ONLY", raising=False)
    monkeypatch.delenv("ENABLE_DOCS", raising=False)
    monkeypatch.setenv("DASHBOARD_USER", "admin")
    monkeypatch.setenv("DASHBOARD_PASSWORD", "senha-teste-123")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    monkeypatch.setenv("LLM_MOCK", "true")

    # Força criação de tabelas no banco de teste
    from src.db.connection import engine
    from src.db.models import Base
    Base.metadata.create_all(bind=engine)

    # Recarrega para aplicar monkeypatch
    import importlib
    import src.core.auth as auth_module
    import src.api.login as login_module
    importlib.reload(auth_module)
    importlib.reload(login_module)

    from src.api.main import app
    from fastapi.testclient import TestClient
    with TestClient(app) as c:
        yield c


# ---- Dashboard (sessão / página de login) ----

def test_dashboard_redireciona_sem_sessao(client_com_auth_configurada):
    r = client_com_auth_configurada.get("/dashboard", follow_redirects=False)
    assert r.status_code == 307
    assert "/login" in r.headers["location"]


def test_pagina_login_abre(client_com_auth_configurada):
    r = client_com_auth_configurada.get("/login")
    assert r.status_code == 200
    assert "<form" in r.text


def test_login_credenciais_erradas(client_com_auth_configurada):
    r = client_com_auth_configurada.post("/login", data={"username": "admin", "password": "errada"})
    assert r.status_code == 401


def test_login_credenciais_corretas_libera_dashboard(client_com_auth_configurada):
    r_login = client_com_auth_configurada.post(
        "/login", data={"username": "admin", "password": "senha-teste-123"}, follow_redirects=False
    )
    assert r_login.status_code == 303

    r_dashboard = client_com_auth_configurada.get("/dashboard")
    assert r_dashboard.status_code == 200


def test_logout_bloqueia_dashboard_de_novo(client_com_auth_configurada):
    client_com_auth_configurada.post("/login", data={"username": "admin", "password": "senha-teste-123"})
    client_com_auth_configurada.get("/logout")
    r = client_com_auth_configurada.get("/dashboard", follow_redirects=False)
    assert r.status_code == 307


# ---- Endpoints de API (Basic Auth) ----

def test_relatorio_semanal_protegido(client_com_auth_configurada):
    r = client_com_auth_configurada.get("/relatorio/semanal")
    assert r.status_code == 401


def test_relatorio_semanal_libera_com_basic_auth(client_com_auth_configurada):
    r = client_com_auth_configurada.get("/relatorio/semanal", auth=("admin", "senha-teste-123"))
    assert r.status_code == 200


def test_marketing_protegido(client_com_auth_configurada):
    r = client_com_auth_configurada.get("/marketing/relatorio/canal")
    assert r.status_code == 401


# ---- SESSION_SECRET_KEY obrigatória, expiração e cookie seguro ----

def _sem_dotenv(monkeypatch):
    """Impede que o .env do projeto reponha variáveis removidas durante o reload."""
    import dotenv
    monkeypatch.setattr(dotenv, "load_dotenv", lambda *a, **k: False)


@pytest.mark.parametrize("chave", [None, "", "curta-demais"])
def test_app_nao_sobe_sem_session_secret_valida(monkeypatch, client_com_auth_configurada, chave):
    _sem_dotenv(monkeypatch)
    if chave is None:
        monkeypatch.delenv("SESSION_SECRET_KEY", raising=False)
    else:
        monkeypatch.setenv("SESSION_SECRET_KEY", chave)

    with pytest.raises(RuntimeError, match="SESSION_SECRET_KEY"):
        _recarregar_main()

    # restaura o módulo com uma chave válida para não afetar outros testes
    monkeypatch.setenv("SESSION_SECRET_KEY", CHAVE_SESSAO_TESTE)
    _recarregar_main()


def test_cookie_assinado_com_chave_antiga_e_rejeitado(client_com_auth_configurada):
    client = client_com_auth_configurada

    # controle: o mesmo formato de cookie, assinado com a chave correta, é aceito
    client.cookies.set(NOME_COOKIE_SESSAO, _cookie_de_sessao(CHAVE_SESSAO_TESTE, {"autenticado": True}))
    assert client.get("/dashboard", follow_redirects=False).status_code == 200

    client.cookies.clear()
    client.cookies.set(NOME_COOKIE_SESSAO, _cookie_de_sessao("chave-secreta-de-teste", {"autenticado": True}))
    r = client.get("/dashboard", follow_redirects=False)
    assert r.status_code == 307
    assert "/login" in r.headers["location"]


def test_sessao_expira_em_8_horas(client_com_auth_configurada):
    r = client_com_auth_configurada.post(
        "/login", data={"username": "admin", "password": "senha-teste-123"}, follow_redirects=False
    )
    assert "Max-Age=28800" in r.headers["set-cookie"]


def test_session_https_only_e_lido_do_ambiente(monkeypatch, client_com_auth_configurada):
    monkeypatch.setenv("SESSION_HTTPS_ONLY", "true")
    main_module = _recarregar_main()
    try:
        with TestClient(main_module.app) as c:
            r = c.post(
                "/login", data={"username": "admin", "password": "senha-teste-123"}, follow_redirects=False
            )
            assert "secure" in r.headers["set-cookie"].lower()
    finally:
        monkeypatch.delenv("SESSION_HTTPS_ONLY", raising=False)
        _recarregar_main()


# ---- Parâmetro "next" do login ----

@pytest.mark.parametrize("next_externo", ["https://evil.example", "//evil.example", "/\\evil.example", "evil.example", ""])
def test_login_ignora_next_externo(client_com_auth_configurada, next_externo):
    r = client_com_auth_configurada.post(
        "/login",
        params={"next": next_externo},
        data={"username": "admin", "password": "senha-teste-123"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert r.headers["location"] == "/dashboard"


def test_login_respeita_next_relativo(client_com_auth_configurada):
    r = client_com_auth_configurada.post(
        "/login",
        params={"next": "/relatorio/semanal"},
        data={"username": "admin", "password": "senha-teste-123"},
        follow_redirects=False,
    )
    assert r.headers["location"] == "/relatorio/semanal"


def test_pagina_login_escapa_next_com_aspas(client_com_auth_configurada):
    r = client_com_auth_configurada.get("/login", params={"next": '/x" onmouseover="alert(1)'})
    assert r.status_code == 200
    assert 'onmouseover="alert(1)' not in r.text
    assert 'action="/login?next=/x&quot; onmouseover=&quot;alert(1)"' in r.text


def test_pagina_login_next_externo_vira_dashboard(client_com_auth_configurada):
    r = client_com_auth_configurada.get("/login", params={"next": "https://evil.example"})
    assert 'action="/login?next=/dashboard"' in r.text


# ---- Rotas protegidas, rota "/" mínima e documentação desativada ----

ROTAS_PUBLICAS = {"/login", "/logout", "/webhook/whatsapp", "/"}
CREDENCIAIS_OK = {"username": "admin", "password": "senha-teste-123"}


def test_toda_rota_exceto_publicas_exige_sessao(client_com_auth_configurada):
    client = client_com_auth_configurada
    # o esquema OpenAPI lista todas as rotas (inclusive as de routers incluídos), mesmo com /docs desativado
    esquema = client.app.openapi()
    verificadas = []
    for caminho, metodos in esquema["paths"].items():
        if caminho in ROTAS_PUBLICAS:
            continue
        for metodo in metodos:
            r = client.request(metodo.upper(), caminho, follow_redirects=False)
            assert r.status_code in (401, 307), f"{metodo.upper()} {caminho} -> {r.status_code}"
            verificadas.append((metodo.upper(), caminho))

    assert ("GET", "/dashboard") in verificadas
    assert ("POST", "/financeiro/lancamento-manual") in verificadas
    assert ("GET", "/relatorio/semanal") in verificadas
    assert ("GET", "/marketing/relatorio/canal") in verificadas


def test_raiz_responde_2xx_sem_login_e_sem_dados(client_com_auth_configurada):
    r = client_com_auth_configurada.get("/")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


@pytest.mark.parametrize("caminho", ["/docs", "/redoc", "/openapi.json"])
def test_docs_desativadas_por_padrao(client_com_auth_configurada, caminho):
    main_module = _recarregar_main()
    with TestClient(main_module.app) as c:
        assert c.get(caminho).status_code == 404


def test_docs_reativadas_com_enable_docs(monkeypatch, client_com_auth_configurada):
    monkeypatch.setenv("ENABLE_DOCS", "true")
    main_module = _recarregar_main()
    try:
        with TestClient(main_module.app) as c:
            for caminho in ("/docs", "/redoc", "/openapi.json"):
                assert c.get(caminho).status_code == 200, caminho
    finally:
        monkeypatch.delenv("ENABLE_DOCS", raising=False)
        _recarregar_main()


# ---- Bloqueio por tentativas: X-Forwarded-For não contorna ----

def test_xff_nao_contorna_bloqueio_do_login(client_com_auth_configurada):
    client = client_com_auth_configurada
    for i in range(5):
        r = client.post(
            "/login", data={"username": "admin", "password": "errada"},
            headers={"X-Forwarded-For": f"10.0.0.{i}"},
        )
        assert r.status_code == 401
    r = client.post("/login", data=CREDENCIAIS_OK, headers={"X-Forwarded-For": "203.0.113.9"})
    assert r.status_code == 429


def test_xff_nao_contorna_bloqueio_do_basic_auth(client_com_auth_configurada):
    client = client_com_auth_configurada
    for i in range(5):
        r = client.get(
            "/dashboard", auth=("admin", "errada"),
            headers={"X-Forwarded-For": f"10.0.0.{i}"}, follow_redirects=False,
        )
        assert r.status_code == 307
    r = client.get(
        "/dashboard", auth=("admin", "senha-teste-123"),
        headers={"X-Forwarded-For": "203.0.113.9"}, follow_redirects=False,
    )
    assert r.status_code == 429


def test_basic_auth_e_login_compartilham_o_mesmo_contador(client_com_auth_configurada):
    client = client_com_auth_configurada
    for _ in range(5):
        assert client.get("/relatorio/semanal", auth=("admin", "errada")).status_code == 401
    assert client.post("/login", data=CREDENCIAIS_OK).status_code == 429


def test_basic_auth_correto_zera_o_contador(client_com_auth_configurada):
    client = client_com_auth_configurada
    for _ in range(4):
        client.get("/relatorio/semanal", auth=("admin", "errada"))
    assert client.get("/relatorio/semanal", auth=("admin", "senha-teste-123")).status_code == 200
    for _ in range(4):
        client.get("/relatorio/semanal", auth=("admin", "errada"))
    assert client.post("/login", data=CREDENCIAIS_OK, follow_redirects=False).status_code == 303


def test_basic_auth_com_caracteres_nao_ascii_retorna_401(client_com_auth_configurada):
    r = client_com_auth_configurada.get("/relatorio/semanal", auth=("admin", "sénha"))
    assert r.status_code == 401


def test_login_nao_le_x_forwarded_for():
    from pathlib import Path
    codigo = (Path(__file__).resolve().parents[1] / "src" / "api" / "login.py").read_text(encoding="utf-8")
    assert "x-forwarded" not in codigo.lower()


# ---- Cookie de sessão ----

def test_cookie_de_sessao_tem_samesite_lax(client_com_auth_configurada):
    r = client_com_auth_configurada.post("/login", data=CREDENCIAIS_OK, follow_redirects=False)
    cookie = r.headers["set-cookie"].lower()
    assert "samesite=lax" in cookie
    assert "httponly" in cookie


# ---- "next" com caracteres de controle e mensagens de erro ----

@pytest.mark.parametrize("next_ruim", ["/dash\nboard", "/a\tb", "/x\x7fy", "/\x00a", "/a\rb"])
def test_next_com_caractere_de_controle_vai_para_dashboard(client_com_auth_configurada, next_ruim):
    from src.api.login import _next_seguro
    assert _next_seguro(next_ruim) == "/dashboard"

    r = client_com_auth_configurada.post(
        "/login", params={"next": next_ruim}, data=CREDENCIAIS_OK, follow_redirects=False
    )
    assert r.status_code == 303
    assert r.headers["location"] == "/dashboard"


def test_erro_do_login_nunca_inclui_dado_do_usuario():
    """Todas as chamadas de _pagina_login passam texto fixo (só {minutos}, calculado no servidor)."""
    import re
    from pathlib import Path
    codigo = (Path(__file__).resolve().parents[1] / "src" / "api" / "login.py").read_text(encoding="utf-8")
    erros = re.findall(r'erro=(f?"[^"]*")', codigo)
    assert len(erros) == 4 - 1  # bloqueio, não configurado, senha incorreta
    for literal in erros:
        assert set(re.findall(r"\{([^}]*)\}", literal)) <= {"minutos"}


# ---- Comparação de credenciais e tokens com caracteres não ASCII ----

def _definir_credenciais(monkeypatch, usuario: str, senha: str):
    """Troca as credenciais do dashboard por variáveis de ambiente e recarrega os módulos que as leem."""
    import src.api.login as login_module
    import src.core.auth as auth_module

    monkeypatch.setenv("DASHBOARD_USER", usuario)
    monkeypatch.setenv("DASHBOARD_PASSWORD", senha)
    importlib.reload(auth_module)
    importlib.reload(login_module)


def test_csrf_com_acento_retorna_403_e_nao_500(client_com_auth_configurada):
    client = client_com_auth_configurada
    client.post("/login", data=CREDENCIAIS_OK)
    client.get("/dashboard")  # cria o token CSRF na sessão

    r = client.post(
        "/financeiro/lancamento-manual",
        data={"csrf_token": "tóken-é-ç", "tipo": "entrada", "valor": "10", "categoria": "x", "descricao": "y"},
        follow_redirects=False,
    )
    assert r.status_code == 403


def test_comparar_seguro_aceita_nao_ascii():
    from src.core.auth import comparar_seguro

    assert comparar_seguro("sénha-çãõ", "sénha-çãõ") is True
    assert comparar_seguro("sénha-çãõ", "senha-cao") is False
    assert comparar_seguro("ascii", "sénha") is False


def test_login_acentuado_e_errado_falha_normalmente_e_consome_tentativa(client_com_auth_configurada):
    client = client_com_auth_configurada
    for _ in range(5):
        r = client.post("/login", data={"username": "usuárió", "password": "sénha-errada-çã"})
        assert r.status_code == 401  # falha normal, nunca 500

    assert client.post("/login", data=CREDENCIAIS_OK).status_code == 429  # as 5 tentativas foram contadas


def test_login_com_senha_acentuada_correta_funciona_no_formulario(monkeypatch, client_com_auth_configurada):
    client = client_com_auth_configurada
    _definir_credenciais(monkeypatch, "admín", "sénha-çãõ-123")

    errado = client.post("/login", data={"username": "admín", "password": "senha-cao-123"})
    assert errado.status_code == 401

    r = client.post("/login", data={"username": "admín", "password": "sénha-çãõ-123"}, follow_redirects=False)
    assert r.status_code == 303
    assert client.get("/dashboard").status_code == 200


def test_basic_auth_com_credenciais_configuradas_acentuadas_nao_gera_500(monkeypatch, client_com_auth_configurada):
    """
    O HTTPBasic do FastAPI instalado só decodifica o cabeçalho Authorization em ASCII
    (fastapi/security/http.py): credenciais Basic acentuadas nunca chegam a exigir_login
    e retornam 401. Com a credencial CONFIGURADA acentuada, uma tentativa ASCII é comparada
    em bytes: falha normal (401), contada no contador, nunca 500.
    """
    client = client_com_auth_configurada
    _definir_credenciais(monkeypatch, "admín", "sénha-çãõ-123")

    assert client.get("/relatorio/semanal", auth=("admín", "sénha-çãõ-123")).status_code == 401  # rejeitada pelo HTTPBasic
    for _ in range(5):
        assert client.get("/relatorio/semanal", auth=("admin", "senha-ascii")).status_code == 401
    assert client.get("/relatorio/semanal", auth=("admin", "senha-ascii")).status_code == 429
