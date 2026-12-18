"""Testes do script que cria a pasta de um novo cliente a partir do template."""

import re
import shutil
from pathlib import Path

import scripts.novo_cliente as novo_cliente

TEMPLATE_REAL = Path(novo_cliente.__file__).resolve().parents[1] / "clientes" / "_template"


def _criar_cliente(monkeypatch, tmp_path, nome):
    clientes = tmp_path / "clientes"
    if not (clientes / "_template").exists():
        shutil.copytree(TEMPLATE_REAL, clientes / "_template")
    monkeypatch.setattr(novo_cliente, "CLIENTES_DIR", clientes)
    monkeypatch.setattr(novo_cliente, "TEMPLATE", clientes / "_template")
    respostas = iter([nome, ""])
    monkeypatch.setattr("builtins.input", lambda *_: next(respostas))
    novo_cliente.main()
    return (clientes / novo_cliente.slugify(nome) / ".env").read_text(encoding="utf-8")


def _chave_de_sessao(conteudo: str) -> str:
    return re.search(r"^SESSION_SECRET_KEY=(.*)$", conteudo, flags=re.MULTILINE).group(1)


def test_novo_cliente_gera_session_secret_aleatoria_por_cliente(monkeypatch, tmp_path):
    chave_a = _chave_de_sessao(_criar_cliente(monkeypatch, tmp_path, "Cliente A"))
    chave_b = _chave_de_sessao(_criar_cliente(monkeypatch, tmp_path, "Cliente B"))

    assert len(chave_a) >= 32
    assert len(chave_b) >= 32
    assert chave_a != chave_b


def test_novo_cliente_nao_duplica_linhas_de_sessao_do_template(monkeypatch, tmp_path):
    conteudo = _criar_cliente(monkeypatch, tmp_path, "Cliente C")

    assert len(re.findall(r"^SESSION_SECRET_KEY=", conteudo, flags=re.MULTILINE)) == 1
    assert len(re.findall(r"^SESSION_HTTPS_ONLY=", conteudo, flags=re.MULTILINE)) == 1
    assert len(_chave_de_sessao(conteudo)) >= 32


def _valor(conteudo: str, nome: str) -> str:
    return re.search(rf"^{nome}=(.*)$", conteudo, flags=re.MULTILINE).group(1)


def test_novo_cliente_gera_verify_token_aleatorio_por_cliente(monkeypatch, tmp_path):
    conteudo_a = _criar_cliente(monkeypatch, tmp_path, "Cliente D")
    conteudo_b = _criar_cliente(monkeypatch, tmp_path, "Cliente E")

    token_a = _valor(conteudo_a, "WHATSAPP_VERIFY_TOKEN")
    token_b = _valor(conteudo_b, "WHATSAPP_VERIFY_TOKEN")
    assert len(token_a) >= 32 and len(token_b) >= 32
    assert token_a != token_b
    assert token_a != _valor(conteudo_a, "SESSION_SECRET_KEY")


def test_novo_cliente_nao_duplica_verify_token_do_template(monkeypatch, tmp_path):
    conteudo = _criar_cliente(monkeypatch, tmp_path, "Cliente F")
    assert len(re.findall(r"^WHATSAPP_VERIFY_TOKEN=", conteudo, flags=re.MULTILINE)) == 1


def test_novo_cliente_acrescenta_verify_token_se_template_nao_tem(monkeypatch, tmp_path):
    clientes = tmp_path / "clientes"
    (clientes / "_template").mkdir(parents=True)
    (clientes / "_template" / ".env.example").write_text("HOST_PORT=8001\n", encoding="utf-8")
    monkeypatch.setattr(novo_cliente, "CLIENTES_DIR", clientes)
    monkeypatch.setattr(novo_cliente, "TEMPLATE", clientes / "_template")
    respostas = iter(["Cliente G", ""])
    monkeypatch.setattr("builtins.input", lambda *_: next(respostas))
    novo_cliente.main()

    conteudo = (clientes / "cliente-g" / ".env").read_text(encoding="utf-8")
    assert len(_valor(conteudo, "WHATSAPP_VERIFY_TOKEN")) >= 32
    assert len(re.findall(r"^WHATSAPP_VERIFY_TOKEN=", conteudo, flags=re.MULTILINE)) == 1


def test_novo_cliente_deixa_os_dados_da_cloud_api_vazios_para_o_operador(monkeypatch, tmp_path):
    conteudo = _criar_cliente(monkeypatch, tmp_path, "Cliente H")

    for variavel in ("WHATSAPP_APP_SECRET", "WHATSAPP_ACCESS_TOKEN", "WHATSAPP_PHONE_NUMBER_ID"):
        assert _valor(conteudo, variavel) == "", variavel
    assert "WEBHOOK_SECRET_TOKEN" not in conteudo
