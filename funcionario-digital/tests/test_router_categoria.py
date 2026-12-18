"""
Roteador: a categoria devolvida pelo modelo só vale se for uma das três previstas;
qualquer outro valor cai na classificação por palavra-chave e só registra que era inválida.
"""

import logging

import pytest

from src.core.router import classificar
from tests.test_llm_resilience import gemini  # noqa: F401  (fixture: cliente Gemini falso)


@pytest.mark.parametrize("categoria", ["atendimento", "vendas", "financeiro"])
def test_as_tres_categorias_validas_passam(gemini, caplog, categoria):
    gemini(roteiro=[f'{{"categoria": "{categoria}"}}'])

    with caplog.at_level(logging.ERROR, logger="funcionario-digital"):
        # sem palavra-chave na mensagem: a resposta do modelo é que vale
        assert classificar("bom dia, tudo bem?") == categoria

    assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []


@pytest.mark.parametrize("devolvido", ['"outro"', '"VENDAS"', '""', "null", "42", '["vendas"]'])
def test_categoria_invalida_cai_na_palavra_chave_e_nao_registra_o_valor(gemini, caplog, devolvido):
    gemini(roteiro=[f'{{"categoria": {devolvido}}}'])

    with caplog.at_level(logging.ERROR, logger="funcionario-digital"):
        assert classificar("Gastei R$ 50 na nota fiscal") == "financeiro"  # palavra-chave

    erros = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert len(erros) == 1 and "CategoriaInvalidaError" in erros[0]
    assert not any(v in erros[0] for v in ("outro", "VENDAS", "42"))


def test_categoria_invalida_sem_palavra_chave_vira_atendimento(gemini):
    gemini(roteiro=['{"categoria": "suporte"}'])
    assert classificar("bom dia") == "atendimento"


def test_prompt_e_max_tokens_do_roteador_continuam_os_mesmos(gemini):
    cliente = gemini(roteiro=['{"categoria": "vendas"}'])
    classificar("quero um orçamento")

    config = cliente.chamadas[0].config
    assert config.max_output_tokens == 64
    assert 'Responda APENAS com um JSON no formato: {"categoria": "atendimento" | "vendas" | "financeiro", "urgencia": "nenhuma" | "saude" | "crise" | "animal"}' in config.system_instruction
