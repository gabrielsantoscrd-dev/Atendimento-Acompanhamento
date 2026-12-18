"""Ferramenta consultar_resumo_financeiro: o dono consulta o resumo de 7 dias pelo chat; ninguém mais."""

import json

from sqlalchemy.orm import sessionmaker  # noqa: F401

from src.config.business_config import MENSAGEM_FINANCEIRO_SOMENTE_RESPONSAVEL
from src.db.models import Despesa, Receita
from src.modules.financeiro import categorizer
from src.tools import finance
from tests.test_autorizacao_financeiro import (  # noqa: F401  (fixtures e constantes)
    ARGS_DESPESA, ARGS_RECEITA, CLIENTE, DONO, _chamada, db, dono,
)
from tests.test_llm_resilience import gemini  # noqa: F401


def _semear(db):
    finance.registrar_receita(db, ARGS_RECEITA)
    finance.categorizar_despesa(db, ARGS_DESPESA)


def _resultados_de_ferramenta(cliente_falso):
    """Conteúdo dos function_response enviados de volta ao modelo."""
    saidas = []
    for chamada in cliente_falso.chamadas:
        for conteudo in chamada.contents:
            for parte in getattr(conteudo, "parts", None) or []:
                resposta = getattr(parte, "function_response", None)
                if resposta is not None:
                    saidas.append(str(resposta.response))
    return saidas


def test_a_ferramenta_esta_exposta_ao_modelo_financeiro_e_nao_exige_argumentos():
    nomes = [t["name"] for t in categorizer.TOOLS]
    assert "consultar_resumo_financeiro" in nomes
    assert finance.TOOL_CONSULTAR_RESUMO["input_schema"]["properties"] == {}
    assert "7 dias" in categorizer.SYSTEM_PROMPT and "nunca estime nem invente" in categorizer.SYSTEM_PROMPT


def test_dono_consulta_o_resumo_e_o_modelo_recebe_os_numeros_reais(db, dono, gemini):
    _semear(db)
    cliente = gemini(roteiro=[_chamada("consultar_resumo_financeiro", {}), "Entrou R$ 1000 e saiu R$ 120 (7 dias)."])

    resultado = categorizer.categorizar(db, "Como está o financeiro dessa semana?", contato=DONO)

    assert resultado["resposta"] == "Entrou R$ 1000 e saiu R$ 120 (7 dias)."
    enviado = " ".join(_resultados_de_ferramenta(cliente))
    assert "1000.0" in enviado and "120.0" in enviado and "880.0" in enviado  # receitas, despesas e saldo reais
    assert _linhas(db) == (1, 1)  # consulta não grava nada


def _linhas(db):
    return db.query(Receita).count(), db.query(Despesa).count()


def test_nao_dono_nao_recebe_os_numeros_nem_na_chamada_direta(db, dono, gemini):
    _semear(db)
    resultado = finance.consultar_resumo_financeiro_do_remetente(db, CLIENTE)
    assert resultado["recusado"] is True and "total_receitas" not in resultado

    cliente = gemini(roteiro=[_chamada("consultar_resumo_financeiro", {})])
    resposta = categorizer.categorizar(db, "como está o caixa?", contato=CLIENTE)
    assert resposta["resposta"] == MENSAGEM_FINANCEIRO_SOMENTE_RESPONSAVEL
    assert "1000" not in json.dumps(resposta)
    assert not any("total_receitas" in s for s in _resultados_de_ferramenta(cliente))


def test_sem_dono_configurado_ninguem_consulta(db, monkeypatch):
    monkeypatch.delenv("OWNER_WHATSAPP_NUMBER", raising=False)
    _semear(db)
    for remetente in (DONO, CLIENTE, None, ""):
        assert finance.consultar_resumo_financeiro_do_remetente(db, remetente)["recusado"] is True


def test_consulta_sem_movimento_devolve_zeros(db, dono):
    resumo = finance.consultar_resumo_financeiro_do_remetente(db, DONO)
    assert resumo["total_receitas"] == 0 and resumo["total_despesas"] == 0 and resumo["saldo"] == 0


def test_lancamento_continua_funcionando_depois_da_nova_ferramenta(db, dono, gemini):
    gemini(roteiro=[_chamada("registrar_receita", ARGS_RECEITA)])
    resultado = categorizer.categorizar(db, "recebi 1000", contato=DONO)
    assert "Registrei essa entrada" in resultado["resposta"]
    assert _linhas(db) == (1, 0)
