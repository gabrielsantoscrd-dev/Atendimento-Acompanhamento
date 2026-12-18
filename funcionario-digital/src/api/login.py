"""
Login do dashboard — autenticação por sessão (cookie), com identidade visual
própria (mesma linguagem do dashboard: "quadro de operação").

Diferente do HTTP Basic Auth usado em /relatorio/semanal e /marketing/*
(pensado para chamadas de script/cron via curl), esta é a porta de entrada
pensada para o cliente acessar pelo navegador — em vez do popup genérico e
sem identidade do navegador, ele vê uma tela de login com a cara do produto.
"""

import html
import secrets
from datetime import datetime, timedelta, timezone
from fastapi import APIRouter, Request, Form
from fastapi.responses import HTMLResponse, RedirectResponse

from src.core.auth import DASHBOARD_USER, DASHBOARD_PASSWORD, comparar_seguro
from src.config.business_config import NOME_EMPRESA

router = APIRouter()

# Controle simples de tentativas de login por IP (Proteção contra Força Bruta)
# Estrutura: { ip: {"tentativas": int, "bloqueado_ate": datetime_utc} }
_tentativas_login: dict[str, dict] = {}
MAX_TENTATIVAS = 5
TEMPO_BLOQUEIO_MINUTOS = 15


def _verificar_bloqueio(ip: str) -> tuple[bool, int]:
    """Verifica se o IP está bloqueado. Retorna (bloqueado: bool, minutos_restantes: int)"""
    if ip not in _tentativas_login:
        return False, 0
    
    registro = _tentativas_login[ip]
    bloqueado_ate = registro.get("bloqueado_ate")
    
    if bloqueado_ate:
        agora = datetime.now(timezone.utc)
        if agora < bloqueado_ate:
            delta = bloqueado_ate - agora
            minutos = int(delta.total_seconds() // 60) + 1
            return True, minutos
        else:
            # Expirou o bloqueio, reseta
            del _tentativas_login[ip]
            
    return False, 0


def _registrar_falha(ip: str):
    """Registra uma tentativa falha para o IP, bloqueando se atingir o limite."""
    agora = datetime.now(timezone.utc)
    if ip not in _tentativas_login:
        _tentativas_login[ip] = {"tentativas": 1, "bloqueado_ate": None}
    else:
        _tentativas_login[ip]["tentativas"] += 1
        
    if _tentativas_login[ip]["tentativas"] >= MAX_TENTATIVAS:
        _tentativas_login[ip]["bloqueado_ate"] = agora + timedelta(minutes=TEMPO_BLOQUEIO_MINUTOS)


def _limpar_sucesso(ip: str):
    """Limpa o registro de falhas após um login bem-sucedido."""
    if ip in _tentativas_login:
        del _tentativas_login[ip]


DESTINO_PADRAO = "/dashboard"


def _next_seguro(next_url: str | None) -> str:
    """Aceita só caminho relativo ("/..." e não "//..."); qualquer outra coisa vira /dashboard."""
    if (
        not next_url
        or not next_url.startswith("/")
        or next_url.startswith("//")
        or "\\" in next_url  # navegadores tratam "/\" como "//"
        or any(ord(c) < 32 or ord(c) == 127 for c in next_url)  # caracteres de controle
    ):
        return DESTINO_PADRAO
    return next_url


def _pagina_login(erro: str | None = None, next_url: str = DESTINO_PADRAO) -> str:
    next_url = html.escape(_next_seguro(next_url), quote=True)
    erro_html = f'<div class="erro">{erro}</div>' if erro else ""
    return f"""
<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Entrar — {html.escape(NOME_EMPRESA)}</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Space+Grotesk:wght@500;700&family=IBM+Plex+Sans:wght@400;500;600&display=swap" rel="stylesheet">
<style>
  :root {{
    --ink: #1B2430; --ink-soft: #5B6470; --paper: #F1F3ED; --card: #FFFFFF;
    --line: #DCE1D8; --teal: #2F7864; --terra: #C1503F;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; min-height: 100vh; display: flex; align-items: center; justify-content: center;
    background: var(--paper); color: var(--ink); font-family: 'IBM Plex Sans', sans-serif;
    -webkit-font-smoothing: antialiased;
  }}
  .card {{
    background: var(--card); border: 1px solid var(--line); border-top: 3px solid var(--teal);
    padding: 32px 28px; width: 100%; max-width: 340px;
  }}
  h1 {{ font-family: 'Space Grotesk', sans-serif; font-weight: 700; font-size: 20px; margin: 0 0 4px; }}
  .sub {{ font-size: 13px; color: var(--ink-soft); margin-bottom: 24px; }}
  label {{
    font-size: 11px; text-transform: uppercase; letter-spacing: .05em;
    color: var(--ink-soft); display: block; margin-bottom: 4px; font-weight: 600;
  }}
  input {{
    width: 100%; padding: 10px 12px; margin-bottom: 16px; border: 1px solid var(--line);
    font-family: 'IBM Plex Sans', sans-serif; font-size: 14px; background: var(--paper); color: var(--ink);
  }}
  input:focus {{ outline: 2px solid var(--teal); outline-offset: -1px; }}
  button {{
    width: 100%; padding: 11px; background: var(--ink); color: var(--paper); border: none;
    font-family: 'IBM Plex Sans', sans-serif; font-weight: 600; font-size: 14px; cursor: pointer;
  }}
  button:hover {{ background: var(--teal); }}
  .erro {{
    background: #FBEAE7; color: var(--terra); border: 1px solid var(--terra);
    padding: 8px 12px; font-size: 13px; margin-bottom: 16px;
  }}
</style>
</head>
<body>
  <form class="card" method="post" action="/login?next={next_url}">
    <h1>{html.escape(NOME_EMPRESA)}</h1>
    <div class="sub">Painel de operação</div>
    {erro_html}
    <label for="username">Usuário</label>
    <input id="username" name="username" type="text" autocomplete="username" required autofocus>
    <label for="password">Senha</label>
    <input id="password" name="password" type="password" autocomplete="current-password" required>
    <button type="submit">Entrar</button>
  </form>
</body>
</html>
"""


@router.get("/login", response_class=HTMLResponse)
def pagina_login(next: str = "/dashboard"):
    return HTMLResponse(_pagina_login(next_url=next))


@router.post("/login")
def autenticar(request: Request, username: str = Form(...), password: str = Form(...), next: str = "/dashboard"):
    next = _next_seguro(next)

    # Identifica o IP do cliente só por client.host (nunca por header enviado pelo cliente).
    # Atrás de proxy reverso confiável, o uvicorn ajusta client.host (FORWARDED_ALLOW_IPS).
    client_ip = request.client.host if request.client else "unknown"

    # 1. Verifica se o IP está temporariamente bloqueado por força bruta
    bloqueado, minutos = _verificar_bloqueio(client_ip)
    if bloqueado:
        return HTMLResponse(
            _pagina_login(
                erro=f"Muitas tentativas incorretas. Acesso bloqueado temporariamente. Tente novamente em {minutos} minuto(s).",
                next_url=next,
            ),
            status_code=429, # Too Many Requests
        )

    if not DASHBOARD_USER or not DASHBOARD_PASSWORD:
        return HTMLResponse(
            _pagina_login(
                erro="Acesso não configurado. Defina DASHBOARD_USER e DASHBOARD_PASSWORD no .env.",
                next_url=next,
            ),
            status_code=500,
        )

    usuario_ok = comparar_seguro(username, DASHBOARD_USER)
    senha_ok = comparar_seguro(password, DASHBOARD_PASSWORD)

    if not (usuario_ok and senha_ok):
        _registrar_falha(client_ip)
        return HTMLResponse(
            _pagina_login(erro="Usuário ou senha incorretos.", next_url=next),
            status_code=401,
        )

    # Login bem-sucedido: limpa o contador de falhas do IP
    _limpar_sucesso(client_ip)

    request.session["autenticado"] = True
    return RedirectResponse(url=next, status_code=303)


@router.get("/logout")
def sair(request: Request):
    request.session.clear()
    return RedirectResponse(url="/login")