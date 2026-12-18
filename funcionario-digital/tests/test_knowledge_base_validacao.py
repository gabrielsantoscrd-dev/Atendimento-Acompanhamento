"""
Testes da trava de inicialização da base de conhecimento (KNOWLEDGE_BASE_VALIDAR):
a aplicação não sobe com a base ausente, vazia, curta ou ainda com campos de modelo.
"""

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import src.tools.knowledge_base as kb
from tests.test_webhook_auth import ambiente  # noqa: F401  (fixture: variáveis obrigatórias da app)

RAIZ = Path(__file__).resolve().parents[1]
TEMPLATE_DATA = RAIZ / "data" / "knowledge_base.TEMPLATE.md"
TEMPLATE_CLIENTE = RAIZ / "clientes" / "_template" / "data" / "knowledge_base.md"
EXEMPLO = RAIZ / "data" / "knowledge_base.exemplo.md"


@pytest.fixture
def base(tmp_path, ambiente):  # noqa: F811
    """Aponta a base para um arquivo temporário, zera o cache e ativa a validação."""
    caminho = tmp_path / "data" / "knowledge_base.md"
    caminho.parent.mkdir()
    ambiente.setattr(kb, "KB_PATH", caminho)
    ambiente.setattr(kb, "_cache", None)
    ambiente.setenv("KNOWLEDGE_BASE_VALIDAR", "true")
    return caminho


def _subir_app():
    import src.api.main as main_module

    with TestClient(main_module.app) as client:
        return client.get("/").status_code


# ---- Base inválida: a aplicação não sobe ----

def test_base_ausente_nao_sobe_e_informa_o_caminho_esperado(base):
    with pytest.raises(RuntimeError, match="não existe") as erro:
        _subir_app()
    assert str(base) in str(erro.value)


def test_base_vazia_nao_sobe(base):
    base.write_text("", encoding="utf-8")
    with pytest.raises(RuntimeError, match="vazio"):
        _subir_app()


def test_base_so_com_espacos_e_titulos_conta_como_vazia(base):
    base.write_text("# Base\n\n## Horário\n   \n## Endereço\n\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="vazio"):
        _subir_app()


def test_base_curta_nao_sobe(base):
    base.write_text("# Base\nAbrimos de segunda a sexta, das 9h às 18h.\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="200") as erro:
        _subir_app()
    assert str(base) in str(erro.value)


@pytest.mark.parametrize("modelo", [TEMPLATE_DATA, TEMPLATE_CLIENTE], ids=["TEMPLATE.md", "template-do-cliente"])
def test_base_copiada_do_template_nao_sobe(base, modelo):
    base.write_text(modelo.read_text(encoding="utf-8"), encoding="utf-8")
    with pytest.raises(RuntimeError, match="campo\\(s\\) de modelo") as erro:
        _subir_app()
    assert "[NOME DA EMPRESA]" in str(erro.value)


def test_base_preenchida_mas_com_um_campo_de_modelo_restante_nao_sobe(base):
    texto = EXEMPLO.read_text(encoding="utf-8") + "\n## Perguntas frequentes\n[Adicione aqui qualquer dúvida comum]\n"
    base.write_text(texto, encoding="utf-8")
    with pytest.raises(RuntimeError, match="1 campo\\(s\\) de modelo"):
        _subir_app()


def test_validacao_e_ativa_por_padrao_quando_a_variavel_nao_existe(base, ambiente):  # noqa: F811
    ambiente.delenv("KNOWLEDGE_BASE_VALIDAR")
    with pytest.raises(RuntimeError, match="não existe"):
        _subir_app()


# ---- Base preenchida: sobe ----

def test_base_preenchida_sobe(base):
    base.write_text(EXEMPLO.read_text(encoding="utf-8"), encoding="utf-8")
    assert _subir_app() == 200


def test_link_markdown_no_inicio_da_linha_nao_e_campo_de_modelo(base):
    texto = EXEMPLO.read_text(encoding="utf-8") + "\n[Cardápio completo](https://exemplo.com/cardapio)\n"
    base.write_text(texto, encoding="utf-8")
    assert _subir_app() == 200


# ---- KNOWLEDGE_BASE_VALIDAR=false ----

def test_validacao_desligada_sobe_mesmo_com_base_ausente(base, ambiente):  # noqa: F811
    ambiente.setenv("KNOWLEDGE_BASE_VALIDAR", "false")
    assert not base.exists()
    assert _subir_app() == 200


# ---- Função de validação e configuração ----

def test_funcao_valida_nao_altera_o_cache_existente(base):
    base.write_text(EXEMPLO.read_text(encoding="utf-8"), encoding="utf-8")
    kb.validar_base_conhecimento()
    assert kb._cache == base.read_text(encoding="utf-8")  # mesmo cache de carregar_base_conhecimento


def test_conftest_desliga_a_validacao_por_padrao():
    assert os.environ["KNOWLEDGE_BASE_VALIDAR"] == "false"


@pytest.mark.parametrize("caminho", [
    RAIZ.parent / ".env.example",
    RAIZ / ".env.example",
    RAIZ / "clientes" / "_template" / ".env.example",
])
def test_env_example_documenta_knowledge_base_validar(caminho):
    linhas = caminho.read_text(encoding="utf-8").splitlines()
    assert linhas.count("KNOWLEDGE_BASE_VALIDAR=true") == 1
    anteriores = linhas[: linhas.index("KNOWLEDGE_BASE_VALIDAR=true")]
    assert anteriores[-1].startswith("#") and "base de conhecimento" in "\n".join(anteriores[-3:])
