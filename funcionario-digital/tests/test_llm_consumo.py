"""
Testes do log de consumo de tokens (só números, nunca texto) e do max_tokens=64
do roteador. Usam o cliente Gemini falso de test_llm_resilience (camada mais baixa).
"""

import logging
import re
from types import SimpleNamespace

import pytest

import src.core.llm_client as llm_client
from src.core.router import classificar
from tests.test_llm_resilience import _erro, _resposta, gemini  # noqa: F401  (fixture e helpers)

SEGREDO_PROMPT = "SEGREDO-DO-PROMPT-DO-SISTEMA"
MENSAGEM_CLIENTE = "Meu CPF é 123.456.789-09 e moro na Rua das Flores, 10"
TEXTO_RESPOSTA = "RESPOSTA-SECRETA-DO-MODELO"


def _resposta_com_uso(texto: str, prompt=123, candidatos=45, total=168):
    resposta = _resposta(texto)
    resposta.usage_metadata = SimpleNamespace(
        prompt_token_count=prompt, candidates_token_count=candidatos, total_token_count=total
    )
    return resposta


def _mensagens_de_consumo(caplog):
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith("Consumo da IA")]


def _chamar():
    return llm_client.call_claude(SEGREDO_PROMPT, [{"role": "user", "content": MENSAGEM_CLIENTE}])


def test_log_traz_as_contagens_e_a_duracao_sem_texto(gemini, caplog):
    gemini(roteiro=[_resposta_com_uso(TEXTO_RESPOSTA)])

    with caplog.at_level(logging.INFO, logger="funcionario-digital"):
        resposta = _chamar()

    assert resposta.content[0].text == TEXTO_RESPOSTA  # comportamento inalterado
    linhas = _mensagens_de_consumo(caplog)
    assert len(linhas) == 1
    assert "entrada=123" in linhas[0] and "saida=45" in linhas[0] and "total=168" in linhas[0]
    assert re.search(r"duracao_ms=\d+", linhas[0])

    todo_o_log = "\n".join(r.getMessage() for r in caplog.records)
    for texto in (MENSAGEM_CLIENTE, "123.456.789-09", "Flores", SEGREDO_PROMPT, TEXTO_RESPOSTA):
        assert texto not in todo_o_log


def test_duracao_e_medida_so_na_chamada_bem_sucedida(gemini, caplog, monkeypatch):
    relogio = iter([100.0, 100.0, 100.0, 100.25])  # início do orçamento, restante, início e fim da chamada
    monkeypatch.setattr(llm_client.time, "monotonic", lambda: next(relogio))
    gemini(roteiro=[_resposta_com_uso("ok")])

    with caplog.at_level(logging.INFO, logger="funcionario-digital"):
        _chamar()

    assert "duracao_ms=250" in _mensagens_de_consumo(caplog)[0]


@pytest.mark.parametrize("com_atributo_vazio", [False, True], ids=["sem-usage_metadata", "usage_metadata=None"])
def test_log_funciona_quando_a_resposta_nao_traz_contagens(gemini, caplog, com_atributo_vazio):
    resposta = _resposta(TEXTO_RESPOSTA)
    if com_atributo_vazio:
        resposta.usage_metadata = None
    gemini(roteiro=[resposta])

    with caplog.at_level(logging.INFO, logger="funcionario-digital"):
        assert _chamar().content[0].text == TEXTO_RESPOSTA

    linhas = _mensagens_de_consumo(caplog)
    assert len(linhas) == 1
    assert re.fullmatch(r"Consumo da IA: duracao_ms=\d+", linhas[0])


def test_log_omite_apenas_a_contagem_ausente(gemini, caplog):
    gemini(roteiro=[_resposta_com_uso("ok", prompt=10, candidatos=None, total=10)])

    with caplog.at_level(logging.INFO, logger="funcionario-digital"):
        _chamar()

    linha = _mensagens_de_consumo(caplog)[0]
    assert "entrada=10" in linha and "total=10" in linha and "saida" not in linha


def test_so_a_chamada_bem_sucedida_gera_log_de_consumo(gemini, caplog):
    gemini(roteiro=[_erro(503, "UNAVAILABLE"), _resposta_com_uso("ok")])

    with caplog.at_level(logging.INFO, logger="funcionario-digital"):
        _chamar()

    assert len(_mensagens_de_consumo(caplog)) == 1


def test_chamada_com_falha_definitiva_nao_gera_log_de_consumo(gemini, caplog):
    gemini(sempre=_erro(400, "INVALID_ARGUMENT"))

    with caplog.at_level(logging.INFO, logger="funcionario-digital"):
        with pytest.raises(Exception):
            _chamar()

    assert _mensagens_de_consumo(caplog) == []


# ---- Roteador: max_tokens=64 ----

def test_roteador_passa_max_tokens_64_ao_cliente(gemini):
    cliente = gemini(roteiro=['{"categoria": "vendas"}'])

    assert classificar("quero um orçamento") == "vendas"

    assert cliente.chamadas[0].config.max_output_tokens == 64


def test_demais_chamadas_continuam_com_o_max_tokens_padrao(gemini):
    cliente = gemini(roteiro=["ok"])
    _chamar()
    assert cliente.chamadas[0].config.max_output_tokens == 1024
