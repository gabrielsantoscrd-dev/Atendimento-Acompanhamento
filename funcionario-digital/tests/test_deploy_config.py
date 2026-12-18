"""
Testes dos arquivos de deploy: contexto de build sem segredos, container sem
root com healthcheck, porta do cliente só em loopback e dependências fixadas.
"""

import re
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]


def _linhas_sem_comentarios(caminho: Path) -> list[str]:
    return [
        linha.strip()
        for linha in caminho.read_text(encoding="utf-8").splitlines()
        if linha.strip() and not linha.strip().startswith("#")
    ]


def test_dockerignore_exclui_segredos_dados_e_testes():
    exclusoes = set(_linhas_sem_comentarios(RAIZ / ".dockerignore"))
    obrigatorias = {
        ".env", ".env.*", "clientes/", "data/", "venv/", ".venv/", "tests/",
        "*.db", ".git", "__pycache__", ".pytest_cache", ".vscode",
    }
    assert obrigatorias <= exclusoes
    assert not any(linha.startswith("!") for linha in exclusoes)  # nenhuma reinclusão


def test_dockerfile_roda_sem_root():
    instrucoes = _linhas_sem_comentarios(RAIZ / "Dockerfile")
    usuarios = [i.split(None, 1)[1] for i in instrucoes if i.upper().startswith("USER ")]
    assert usuarios, "Dockerfile precisa definir USER"
    assert usuarios[-1] not in ("root", "0")
    # USER vem antes do CMD, então o processo da aplicação não roda como root
    posicao_user = max(n for n, i in enumerate(instrucoes) if i.upper().startswith("USER "))
    posicao_cmd = max(n for n, i in enumerate(instrucoes) if i.upper().startswith("CMD "))
    assert posicao_user < posicao_cmd


def test_dockerfile_tem_healthcheck_sem_curl():
    texto = (RAIZ / "Dockerfile").read_text(encoding="utf-8")
    instrucoes = _linhas_sem_comentarios(RAIZ / "Dockerfile")
    assert any(i.upper().startswith("HEALTHCHECK") for i in instrucoes)
    assert "curl" not in "\n".join(instrucoes).lower()
    assert "urllib.request" in texto


def test_healthcheck_usa_rota_existente_sem_login():
    codigo_main = (RAIZ / "src" / "api" / "main.py").read_text(encoding="utf-8")
    assert '@app.get("/")' in codigo_main
    assert "http://127.0.0.1:8000/'" in (RAIZ / "Dockerfile").read_text(encoding="utf-8")


def test_template_publica_porta_so_em_loopback_e_usa_env_file():
    linhas = _linhas_sem_comentarios(RAIZ / "clientes" / "_template" / "docker-compose.yml")
    portas = [l for l in linhas if re.match(r'^- "?[\d$]', l) and ":8000" in l]
    assert portas == ['- "127.0.0.1:${HOST_PORT:-8001}:8000"']
    assert "env_file:" in linhas
    assert "environment:" not in linhas  # variáveis só via env_file


def _pacotes(caminho: Path) -> list[str]:
    return [l for l in _linhas_sem_comentarios(caminho) if not l.startswith("-r ")]


def test_requirements_com_versoes_fixadas_e_sem_pytest():
    pacotes = _pacotes(RAIZ / "requirements.txt")
    assert pacotes
    assert all("==" in p for p in pacotes), pacotes
    assert not any(p.lower().startswith("pytest") for p in pacotes)


def test_requirements_dev_inclui_runtime_e_pytest_fixado():
    linhas = _linhas_sem_comentarios(RAIZ / "requirements-dev.txt")
    assert "-r requirements.txt" in linhas
    assert any(re.fullmatch(r"pytest==[\d.]+", p) for p in _pacotes(RAIZ / "requirements-dev.txt"))


def test_dockerfile_cmd_usa_proxy_headers_com_forwarded_allow_ips_sem_default_aberto():
    cmd = [i for i in _linhas_sem_comentarios(RAIZ / "Dockerfile") if i.upper().startswith("CMD ") and "uvicorn" in i]
    assert len(cmd) == 1
    comando = cmd[0]
    assert "--proxy-headers" in comando
    assert "--forwarded-allow-ips" in comando
    assert "${FORWARDED_ALLOW_IPS-}" in comando  # sem variável, vazio = nenhum proxy confiável
    assert "*" not in comando
    assert "--reload" not in comando


def test_template_documenta_forwarded_allow_ips_vazio():
    linhas = (RAIZ / "clientes" / "_template" / ".env.example").read_text(encoding="utf-8").splitlines()
    assert linhas.count("FORWARDED_ALLOW_IPS=") == 1
    comentarios = "\n".join(l for l in linhas[: linhas.index("FORWARDED_ALLOW_IPS=")][-3:] if l.startswith("#"))
    assert "proxy reverso" in comentarios
