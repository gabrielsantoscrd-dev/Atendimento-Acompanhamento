"""
Consistência dos .env.example (raiz, funcionario-digital/ e clientes/_template/) e
do script novo_cliente.py (sem linhas duplicadas).
"""

import re
import shutil
from pathlib import Path

import pytest

import scripts.novo_cliente as novo_cliente

RAIZ = Path(__file__).resolve().parents[1]
RAIZ_REPO = RAIZ.parent
TEMPLATE = RAIZ / "clientes" / "_template" / ".env.example"
COMPLETO = RAIZ / ".env.example"
ARQUIVO_RAIZ = RAIZ_REPO / ".env.example"


def _linhas(caminho: Path) -> list[str]:
    return caminho.read_text(encoding="utf-8").splitlines()


def _comentario_antes(caminho: Path, variavel: str) -> list[str]:
    """Linhas de comentário contíguas imediatamente acima de VARIAVEL=..."""
    linhas = _linhas(caminho)
    posicao = next(i for i, linha in enumerate(linhas) if linha.startswith(variavel + "="))
    comentario = []
    for linha in reversed(linhas[:posicao]):
        if not linha.startswith("#"):
            break
        comentario.insert(0, linha)
    return comentario


@pytest.mark.parametrize("variavel", [
    "OWNER_WHATSAPP_NUMBER", "RATE_LIMIT_MENSAGENS_POR_MINUTO", "FORWARDED_ALLOW_IPS", "REDIS_HOST",
])
def test_template_contem_as_variaveis(variavel):
    linhas = _linhas(TEMPLATE)
    assert sum(1 for linha in linhas if linha.startswith(variavel + "=")) == 1
    assert _comentario_antes(TEMPLATE, variavel), f"{variavel} sem comentário no template"


def test_template_usa_os_mesmos_comentarios_e_padroes_do_arquivo_completo():
    for variavel in ("OWNER_WHATSAPP_NUMBER", "RATE_LIMIT_MENSAGENS_POR_MINUTO"):
        assert _comentario_antes(TEMPLATE, variavel) == _comentario_antes(COMPLETO, variavel)
    assert "RATE_LIMIT_MENSAGENS_POR_MINUTO=10" in _linhas(TEMPLATE)
    assert "OWNER_WHATSAPP_NUMBER=" in _linhas(TEMPLATE)  # vazio = desativado


def test_template_documenta_que_redis_host_fica_vazia():
    assert "REDIS_HOST=" in _linhas(TEMPLATE)
    comentario = " ".join(_comentario_antes(TEMPLATE, "REDIS_HOST"))
    assert "VAZIA" in comentario and "próprio Redis" in comentario


@pytest.mark.parametrize("arquivo", [ARQUIVO_RAIZ, COMPLETO], ids=["raiz", "funcionario-digital"])
def test_forwarded_allow_ips_nos_outros_exemplos_com_o_comentario_do_template(arquivo):
    assert _linhas(arquivo).count("FORWARDED_ALLOW_IPS=") == 1
    assert _comentario_antes(arquivo, "FORWARDED_ALLOW_IPS") == _comentario_antes(TEMPLATE, "FORWARDED_ALLOW_IPS")


def _criar_cliente(monkeypatch, tmp_path, nome):
    clientes = tmp_path / "clientes"
    if not (clientes / "_template").exists():
        shutil.copytree(TEMPLATE.parent, clientes / "_template")
    monkeypatch.setattr(novo_cliente, "CLIENTES_DIR", clientes)
    monkeypatch.setattr(novo_cliente, "TEMPLATE", clientes / "_template")
    respostas = iter([nome, ""])
    monkeypatch.setattr("builtins.input", lambda *_: next(respostas))
    novo_cliente.main()
    return (clientes / novo_cliente.slugify(nome) / ".env").read_text(encoding="utf-8")


def test_novo_cliente_nao_duplica_nenhuma_variavel(monkeypatch, tmp_path):
    conteudo = _criar_cliente(monkeypatch, tmp_path, "Cliente Dup")
    nomes = re.findall(r"^([A-Z][A-Z0-9_]*)=", conteudo, flags=re.MULTILINE)

    repetidas = sorted({n for n in nomes if nomes.count(n) > 1})
    assert repetidas == []
    for variavel in ("OWNER_WHATSAPP_NUMBER", "RATE_LIMIT_MENSAGENS_POR_MINUTO", "FORWARDED_ALLOW_IPS", "REDIS_HOST"):
        assert variavel in nomes
