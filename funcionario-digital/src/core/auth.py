import os
import re
import secrets
from fastapi import Depends, HTTPException, status, Request
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.responses import RedirectResponse
from dotenv import load_dotenv

load_dotenv()

_security = HTTPBasic(auto_error=False) # auto_error=False para podermos tratar o redirecionamento manualmente

DASHBOARD_USER = os.getenv("DASHBOARD_USER")
DASHBOARD_PASSWORD = os.getenv("DASHBOARD_PASSWORD")

def numero_do_dono() -> str:
    """Só os dígitos de OWNER_WHATSAPP_NUMBER (lida no uso); vazio se ausente."""
    return re.sub(r"\D", "", os.getenv("OWNER_WHATSAPP_NUMBER", ""))


def variantes_do_numero(numero) -> set[str]:
    """
    Só dígitos. Para número brasileiro (começa com 55), devolve também a outra forma do nono dígito:
    55 + DDD + 9 + 8 dígitos equivale a 55 + DDD + 8 dígitos. Vazio se não houver dígitos.
    """
    digitos = re.sub(r"\D", "", str(numero or ""))
    if not digitos:
        return set()
    variantes = {digitos}
    if digitos.startswith("55") and len(digitos) in (12, 13):
        ddd, assinante = digitos[2:4], digitos[4:]
        if len(assinante) == 9 and assinante[0] == "9":
            variantes.add("55" + ddd + assinante[1:])
        elif len(assinante) == 8:
            variantes.add("55" + ddd + "9" + assinante)
    return variantes


def contato_eh_dono(contato) -> bool:
    """True só se o contato for o OWNER_WHATSAPP_NUMBER (com ou sem o nono dígito). Sem a variável: False (falha fechada)."""
    dono = variantes_do_numero(numero_do_dono())
    return bool(dono) and bool(dono & variantes_do_numero(contato))


def comparar_seguro(recebido: str, esperado: str) -> bool:
    """secrets.compare_digest em bytes (UTF-8): aceita caracteres não ASCII sem lançar TypeError."""
    return secrets.compare_digest(recebido.encode("utf-8"), esperado.encode("utf-8"))

def exigir_login(request: Request, credentials: HTTPBasicCredentials = Depends(_security)) -> str:
    """
    Dependency híbrida: aceita sessão (cookie) ou Basic Auth.
    Se não houver nenhum, redireciona para /login (no dashboard) ou pede Basic Auth.
    """
    # 1. Verifica se existe sessão ativa (Login via formulário)
    if request.session.get("autenticado"):
        return "usuario_sessao"

    # 2. Verifica se foram passadas credenciais Basic Auth (Scripts/APIs)
    if credentials:
        # import tardio: login.py importa este módulo (evita ciclo) e guarda o contador
        # de tentativas, que é o MESMO usado pelo login por formulário
        from src.api.login import _verificar_bloqueio, _registrar_falha, _limpar_sucesso

        client_ip = request.client.host if request.client else "unknown"
        bloqueado, minutos = _verificar_bloqueio(client_ip)
        if bloqueado:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Muitas tentativas incorretas. Tente novamente em {minutos} minuto(s).",
            )

        if not DASHBOARD_USER or not DASHBOARD_PASSWORD:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Acesso não configurado no servidor."
            )

        usuario_ok = comparar_seguro(credentials.username, DASHBOARD_USER)
        senha_ok = comparar_seguro(credentials.password, DASHBOARD_PASSWORD)

        if usuario_ok and senha_ok:
            _limpar_sucesso(client_ip)
            return credentials.username

        _registrar_falha(client_ip)

    # 3. Se não houver nada e for a rota do dashboard, redireciona para login
    if request.url.path == "/dashboard":
        # Usamos 307 para manter o método, mas 303 é comum para redirecionar GETs
        raise HTTPException(
            status_code=status.HTTP_307_TEMPORARY_REDIRECT,
            headers={"Location": "/login"}
        )

    # 4. Caso contrário, exige Basic Auth (comportamento padrão de API)
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Usuário ou senha incorretos.",
        headers={"WWW-Authenticate": "Basic"},
    )