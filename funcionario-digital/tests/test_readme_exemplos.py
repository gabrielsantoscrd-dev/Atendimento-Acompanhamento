"""
Os exemplos de curl do README precisam funcionar de verdade com a aplicação, e o README
não pode citar rotas que não existem nesta versão.
"""

import re
from pathlib import Path

import pytest

from tests.test_auth import CREDENCIAIS_OK, client_com_auth_configurada  # noqa: F401  (fixture)

README = Path(__file__).resolve().parents[1] / "README.md"
ROTAS_PUBLICAS = {"/", "/login", "/logout"}


def _curls_da_aplicacao() -> list[str]:
    return [
        linha.strip()
        for linha in README.read_text(encoding="utf-8").splitlines()
        if linha.strip().startswith("curl ") and "localhost:8000" in linha
    ]


def _caminho(curl: str) -> str:
    return re.search(r"localhost:8000(/[^\s\"']*)", curl).group(1)


def _metodo(curl: str) -> str:
    achado = re.search(r"-X\s+(\w+)", curl)
    return achado.group(1).upper() if achado else "GET"


def test_readme_tem_exemplos_de_curl_para_as_rotas_de_relatorio():
    caminhos = {_caminho(c) for c in _curls_da_aplicacao()}
    assert {"/relatorio/semanal", "/marketing/relatorio/canal"} <= caminhos


@pytest.mark.parametrize("curl", _curls_da_aplicacao())
def test_exemplo_de_curl_usa_autenticacao_e_funciona(client_com_auth_configurada, curl):  # noqa: F811
    caminho, metodo = _caminho(curl), _metodo(curl)
    if caminho not in ROTAS_PUBLICAS:
        assert '-u "USUARIO:SENHA"' in curl, f"exemplo sem autenticação: {curl}"

    resposta = client_com_auth_configurada.request(
        metodo, caminho, auth=(CREDENCIAIS_OK["username"], CREDENCIAIS_OK["password"])
    )
    assert resposta.status_code == 200, f"{metodo} {caminho} -> {resposta.status_code}"


def test_exemplo_sem_credenciais_realmente_nao_funcionaria(client_com_auth_configurada):  # noqa: F811
    # confirma que o -u é necessário: sem ele a rota responde 401
    assert client_com_auth_configurada.get("/relatorio/semanal").status_code == 401


@pytest.mark.parametrize("trecho", [
    "/mensagem", "/marketing/relatorio/campanha", "/marketing/followup/executar", "/marketing/*",
    "crontab", "Agendador de Tarefas",
])
def test_readme_nao_cita_rotas_inexistentes_nem_cron_dependente_delas(trecho):
    assert trecho not in README.read_text(encoding="utf-8")


def test_readme_ensina_a_conectar_o_whatsapp_pela_cloud_api_e_nao_pela_evolution():
    texto = README.read_text(encoding="utf-8")
    secao = texto[texto.index("### 3. Conectar o WhatsApp"):texto.index("### 4. Rodar a API")]

    assert "Cloud API da Meta" in secao and "/webhook/whatsapp" in secao
    for variavel in ("WHATSAPP_ACCESS_TOKEN", "WHATSAPP_PHONE_NUMBER_ID", "WHATSAPP_APP_SECRET", "WHATSAPP_VERIFY_TOKEN",
                     "OWNER_WHATSAPP_NUMBER"):
        assert variavel in secao
    assert "Evolution" not in secao and "QR code" not in secao
    assert "seção 3 acima (Cloud API da Meta)" in texto and "seção 3 acima (Evolution API)" not in texto
    assert "Migrar de Evolution API" not in texto
