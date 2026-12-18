"""scripts/conferir_cliente: mostra só o que falta adicionar (nomes, nunca valores) para um cliente ir ao ar."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import conferir_cliente as cc
from scripts.novo_cliente import TEMPLATE

RAIZ = Path(__file__).resolve().parents[1]
SEGREDO_UNICO = "VALOR-SECRETO-QUE-NAO-PODE-APARECER-NA-SAIDA-12345"


@pytest.fixture
def cliente(tmp_path):
    """Cliente recém-criado, como o novo_cliente deixa: slug, nome e os 2 segredos gerados; o resto por preencher."""
    pasta = tmp_path / "clinica-teste"
    shutil.copytree(TEMPLATE, pasta)
    env = (pasta / ".env.example").read_text(encoding="utf-8")
    (pasta / ".env.example").unlink()
    env = env.replace("CLIENTE_SLUG=nome-unico-deste-cliente", "CLIENTE_SLUG=clinica-teste")
    env = env.replace("BUSINESS_NAME=Empresa Exemplo", "BUSINESS_NAME=Clínica Teste")
    for nome in ("SESSION_SECRET_KEY", "WHATSAPP_VERIFY_TOKEN"):
        env = "\n".join(f"{nome}={'x' * 48}" if linha.startswith(f"{nome}=") else linha for linha in env.splitlines())
    (pasta / ".env").write_text(env + "\n", encoding="utf-8")
    return pasta


def _nomes(r):
    return [n for n, *_ in r["faltando"]]


def test_cliente_recem_criado_so_precisa_do_que_o_operador_adiciona(cliente):
    r = cc.conferir(cliente)

    assert _nomes(r) == ["GEMINI_API_KEY", "DASHBOARD_PASSWORD", "OWNER_WHATSAPP_NUMBER",
                         "WHATSAPP_PHONE_NUMBER_ID", "WHATSAPP_ACCESS_TOKEN", "WHATSAPP_APP_SECRET"]
    assert {"CLIENTE_SLUG", "BUSINESS_NAME", "SESSION_SECRET_KEY", "WHATSAPP_VERIFY_TOKEN"} <= set(r["ok"])
    assert r["base"] and "campo" in r["base"]  # base ainda é o modelo
    assert [n for n, *_ in r["recomendadas"]] == ["WHATSAPP_TEMPLATE_ALERTA_DONO"]


def _preencher(pasta, **valores):
    linhas = (pasta / ".env").read_text(encoding="utf-8").splitlines()
    restantes = dict(valores)
    saida = []
    for linha in linhas:
        nome = linha.split("=", 1)[0]
        if nome in restantes:
            saida.append(f"{nome}={restantes.pop(nome)}")
        else:
            saida.append(linha)
    saida += [f"{n}={v}" for n, v in restantes.items()]
    (pasta / ".env").write_text("\n".join(saida) + "\n", encoding="utf-8")


def test_depois_de_preencher_tudo_nada_obrigatorio_falta(cliente):
    _preencher(cliente, GEMINI_API_KEY="k" * 30, DASHBOARD_PASSWORD="senha-forte-123", OWNER_WHATSAPP_NUMBER="5591999990000",
               WHATSAPP_PHONE_NUMBER_ID="123456", WHATSAPP_ACCESS_TOKEN="t" * 40, WHATSAPP_APP_SECRET="s" * 32)
    (cliente / "data").mkdir(exist_ok=True)
    shutil.copy(RAIZ / "data" / "knowledge_base.exemplo.md", cliente / "data" / "knowledge_base.md")

    r = cc.conferir(cliente)

    assert r["faltando"] == [] and r["base"] is None
    assert cc.main(["--pasta", str(cliente)]) == 0


@pytest.mark.parametrize("nome, valor, trecho", [
    ("SESSION_SECRET_KEY", "curta", "curto demais"),
    ("OWNER_WHATSAPP_NUMBER", "1234", "incompleto"),
    ("CLIENTE_SLUG", "outro-nome", "diferente do nome da pasta"),
    ("BUSINESS_NAME", "Empresa Exemplo", "valor de exemplo"),
    ("DASHBOARD_PASSWORD", "troque-esta-senha", "valor de exemplo"),
])
def test_valores_invalidos_sao_apontados_com_o_motivo(cliente, nome, valor, trecho):
    _preencher(cliente, **{nome: valor})

    motivos = {n: m for n, m, _ in cc.conferir(cliente)["faltando"]}

    assert trecho in motivos[nome]


def test_avisos_de_ia_simulada_e_validacao_desligada(cliente):
    _preencher(cliente, LLM_MOCK="true", KNOWLEDGE_BASE_VALIDAR="false")

    avisos = " ".join(cc.conferir(cliente)["avisos"])

    assert "LLM_MOCK=true" in avisos and "KNOWLEDGE_BASE_VALIDAR=false" in avisos


def test_saida_nunca_mostra_valores_do_env(cliente, capsys):
    _preencher(cliente, GEMINI_API_KEY=SEGREDO_UNICO, WHATSAPP_ACCESS_TOKEN=SEGREDO_UNICO + "-2",
               OWNER_WHATSAPP_NUMBER="5591988887777", DASHBOARD_PASSWORD=SEGREDO_UNICO + "-3")

    codigo = cc.main(["--pasta", str(cliente)])
    saida = capsys.readouterr().out

    assert codigo == 1
    assert SEGREDO_UNICO not in saida and "5591988887777" not in saida and "x" * 48 not in saida
    assert "WHATSAPP_PHONE_NUMBER_ID" in saida and "FALTA ADICIONAR" in saida


def test_cliente_inexistente_ou_sem_env(tmp_path, capsys):
    assert cc.main(["--pasta", str(tmp_path / "nao-existe")]) == 2
    (tmp_path / "sem-env").mkdir()
    assert cc.main(["--pasta", str(tmp_path / "sem-env")]) == 2


def test_roda_como_modulo_pelo_nome_do_cliente():
    # o modelo é a única pasta de cliente versionada; ele não tem .env, e o script diz o que falta
    r = subprocess.run([sys.executable, "-m", "scripts.conferir_cliente", "_template"], cwd=RAIZ,
                       env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                       capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 2, r.stderr[-300:]
    assert ".env" in r.stdout and "novo_cliente" in r.stdout
