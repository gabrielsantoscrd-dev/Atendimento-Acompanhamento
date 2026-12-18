"""Prompt do roteador: define as 3 categorias e impede que cancelamento/reclamação virem 'financeiro'."""

import pytest

from src.core import router as roteador


def test_prompt_define_cada_categoria_e_a_regra_de_desempate():
    p = roteador.SYSTEM_PROMPT_ROTEADOR
    for trecho in ("- financeiro:", "- vendas:", "- atendimento:", "MENSAGEM ATUAL"):
        assert trecho in p
    assert "dinheiro DA EMPRESA" in p
    assert "NUNCA é financeiro" in p and "Na dúvida entre financeiro e outra categoria, escolha a outra" in p
    for palavra in ("cancelamento", "reclamação", "agendamento"):
        assert palavra in p.split("- atendimento:")[1]
    assert '{"categoria": "atendimento" | "vendas" | "financeiro", "urgencia": "nenhuma" | "saude" | "crise" | "animal"}' in p


def test_classificar_usa_o_prompt_definido_no_modulo(monkeypatch):
    enviados = []

    def falso(sistema, mensagens, **kwargs):
        enviados.append(sistema)
        return type("R", (), {"content": [type("B", (), {"type": "text", "text": '{"categoria": "atendimento"}'})()]})()

    monkeypatch.setattr(roteador, "call_claude", falso)
    assert roteador.classificar("Quero cancelar") == "atendimento"
    assert enviados == [roteador.SYSTEM_PROMPT_ROTEADOR]


@pytest.mark.parametrize("mensagem", ["Quero cancelar", "quero remarcar minha consulta", "Quero reclamar do atendimento"])
def test_sem_ia_o_fallback_por_palavras_chave_nunca_manda_cancelamento_para_o_financeiro(monkeypatch, mensagem):
    def quebrado(*a, **k):
        raise RuntimeError("sem IA")

    monkeypatch.setattr(roteador, "call_claude", quebrado)
    assert roteador.classificar(mensagem) == "atendimento"


def test_prompt_do_roteador_manda_urgencia_de_saude_e_reclamacao_sempre_para_atendimento():
    p = roteador.SYSTEM_PROMPT_ROTEADOR
    assert "urgência ou risco à saúde" in p and "SEMPRE atendimento" in p
    assert "mesmo no meio de uma conversa de vendas" in p
