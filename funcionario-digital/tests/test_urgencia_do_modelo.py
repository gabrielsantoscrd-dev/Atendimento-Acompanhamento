"""
Segunda camada de urgência: o roteador classifica a urgência na MESMA chamada (sem chamada extra) e, se a trava de palavras
não acionou, o agente executa o mesmo caminho da trava. Tudo com modelo falso.
"""

import ast
import logging
from pathlib import Path

import pytest

import src.core.agent as agent
import src.core.limite_diario as limite_diario
import src.core.router as roteador
from src.config.business_config import MENSAGEM_CRISE, MENSAGEM_EMERGENCIA, MENSAGEM_URGENCIA_ANIMAL
from src.core.emergencia import _normalizar
from src.core.router import URGENCIAS_VALIDAS, CategoriaClassificada, classificar
from src.db.models import Atendimento, Contato
from tests.frases_medicao_b9d import frases
from tests.test_autorizacao_financeiro import _chamada
from tests.test_deduplicacao_agendamento import CLIENTE, DONO, OUTRO, alertas, db  # noqa: F401  (fixtures e constantes)
from tests.test_llm_resilience import _erro, gemini  # noqa: F401  (fixture e helper)

NEUTRA = "oi, preciso de uma informacao"  # nenhum padrão de palavras casa


def _json(categoria="atendimento", **resto):
    import json

    return json.dumps({"categoria": categoria, **resto})


@pytest.fixture(autouse=True)
def _isolamento(monkeypatch):
    for nome in (limite_diario.VARIAVEL_POR_CONTATO, limite_diario.VARIAVEL_INSTANCIA):
        monkeypatch.delenv(nome, raising=False)


# ---------------------------------------------------------------------------
# Roteador: o JSON, a constante e a interpretação
# ---------------------------------------------------------------------------

def test_os_valores_permitidos_ficam_em_uma_constante():
    assert URGENCIAS_VALIDAS == ("nenhuma", "saude", "crise", "animal")


@pytest.mark.parametrize("urgencia", ["saude", "crise", "animal", "nenhuma"])
def test_o_roteador_devolve_a_categoria_e_a_urgencia_da_mesma_chamada(gemini, urgencia):
    cliente = gemini(roteiro=[_json("atendimento", urgencia=urgencia)])

    resultado = classificar(NEUTRA)

    assert resultado == "atendimento" and isinstance(resultado, str) and resultado.urgencia == urgencia
    assert len(cliente.chamadas) == 1  # nenhuma chamada extra


@pytest.mark.parametrize("devolvido", [
    _json(),  # urgência ausente
    _json(urgencia="gravissima"),  # fora dos valores permitidos
    _json(urgencia=5), _json(urgencia=None), _json(urgencia=["saude"]), _json(urgencia=""),
    '{"categoria": "atendimento", "urgencia": ',  # JSON malformado
    "isto não é JSON",
    '["saude"]',
])
def test_urgencia_ausente_invalida_ou_json_malformado_vira_nenhuma(gemini, devolvido):
    gemini(roteiro=[devolvido])

    assert classificar(NEUTRA).urgencia == "nenhuma"


def test_a_urgencia_valida_em_caixa_diferente_e_aceita(gemini):
    gemini(roteiro=[_json(urgencia=" Saude ")])

    assert classificar(NEUTRA).urgencia == "saude"


def test_categoria_invalida_nao_apaga_uma_urgencia_valida(gemini):
    gemini(roteiro=[_json("suporte", urgencia="crise")])

    resultado = classificar(NEUTRA)

    assert resultado == "atendimento" and resultado.urgencia == "crise"  # a categoria cai no fallback; a urgência fica


def test_a_resposta_de_uma_str_comum_nao_traz_urgencia(monkeypatch):
    assert getattr(CategoriaClassificada("vendas"), "urgencia") == "nenhuma"
    assert getattr("vendas", "urgencia", "nenhuma") == "nenhuma"


@pytest.mark.parametrize("erro, tipo", [
    (_erro(429, "RESOURCE_EXHAUSTED"), "RuntimeError"),  # a cota esgotada sobe do cliente como RuntimeError
    (_erro(503, "UNAVAILABLE"), "ServerError"), (_erro(504, "DEADLINE_EXCEEDED"), "ServerError"),
    (RuntimeError("falha qualquer"), "RuntimeError"),
])
def test_falha_do_roteador_vira_nenhuma_com_warning_so_com_o_tipo_da_excecao(gemini, caplog, erro, tipo):
    gemini(sempre=erro)
    caplog.set_level(logging.WARNING)

    resultado = classificar("quanto custa a consulta?")

    assert resultado == "atendimento" and resultado.urgencia == "nenhuma"
    avisos = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING and "Urgência por IA indisponível" in r.getMessage()]
    assert len(avisos) == 1 and f"({tipo})" in avisos[0] and "quanto custa" not in avisos[0]


def test_a_chamada_continua_com_max_tokens_64_e_o_json_maior_cabe(gemini):
    cliente = gemini(roteiro=[_json("atendimento", urgencia="nenhuma")])

    classificar(NEUTRA)

    assert cliente.chamadas[0].config.max_output_tokens == 64
    assert len(_json("atendimento", urgencia="nenhuma")) < 64 * 2  # ~50 caracteres: bem abaixo de 64 tokens


# ---------------------------------------------------------------------------
# O prompt: definições genéricas, sem frases dos corpora nem da medição B9d
# ---------------------------------------------------------------------------

def test_o_prompt_define_as_quatro_urgencias_e_a_regra_da_duvida():
    p = roteador.SYSTEM_PROMPT_ROTEADOR

    for trecho in ("- saude: risco imediato à vida ou à integridade de uma pessoa", "- crise: desejo ou intenção de morrer, de se ferir ou de desaparecer",
                   "- animal: risco imediato à vida de um animal", "- nenhuma: qualquer outro caso",
                   "Em dúvida entre \"nenhuma\" e uma urgência com risco imediato, escolha a urgência"):
        assert trecho in p
    for palavra in ("AVC", "infarto", "convulsão", "remédios em excesso", "dor forte no peito", "queda grave"):
        assert palavra in p
    for passado in ("semana passada", "ano passado", "já está bem", "figuras de linguagem", "consultas de rotina"):
        assert passado in p


def _frases_dos_corpora_de_teste() -> set[str]:
    """Toda frase (3 palavras ou mais) escrita como texto nos testes da trava de emergência e nos corpora de intenção."""
    pasta = Path(__file__).parent
    frases_dos_testes = set()
    for arquivo in ("test_emergencia.py", "test_intencoes.py"):
        for no in ast.walk(ast.parse((pasta / arquivo).read_text(encoding="utf-8"))):
            if isinstance(no, ast.Constant) and isinstance(no.value, str) and len(no.value.split()) >= 3:
                frases_dos_testes.add(_normalizar(no.value))
    return frases_dos_testes


def test_o_prompt_do_roteador_nao_contem_frase_dos_corpora_nem_das_40_da_medicao():
    prompt = _normalizar(roteador.SYSTEM_PROMPT_ROTEADOR)
    medicao = {_normalizar(f) for _, f in frases()}
    corpora = _frases_dos_corpora_de_teste()

    assert len(medicao) == 40 and len(corpora) > 100  # as duas fontes foram de fato lidas
    assert sorted(f for f in medicao | corpora if f in prompt) == []


def test_a_comparacao_do_prompt_acusa_uma_frase_copiada(monkeypatch):
    # prova de que o teste anterior funcionaria: com uma frase da medição colada no prompt, ela seria achada
    frase = _normalizar(frases()[0][1])
    prompt = _normalizar(roteador.SYSTEM_PROMPT_ROTEADOR + "\nexemplo: " + frases()[0][1])

    assert frase in prompt and frase not in _normalizar(roteador.SYSTEM_PROMPT_ROTEADOR)


# ---------------------------------------------------------------------------
# Agente: a urgência do modelo executa o MESMO caminho da trava de palavras
# ---------------------------------------------------------------------------

POR_TIPO = {
    "saude": ("estou com dor no peito e falta de ar", MENSAGEM_EMERGENCIA, "emergencia"),
    "crise": ("quero me matar", MENSAGEM_CRISE, "crise"),
    "animal": ("meu cachorro engasgou com um osso", MENSAGEM_URGENCIA_ANIMAL, "animal"),
}


def _situacao(db, contato):
    """Tudo o que a trava deixa para trás: resposta, módulo, atendimento (motivo), ficha (assunto, situação, detalhe)."""
    atendimentos = [(a.motivo, a.escalado_para_humano, a.contato == contato) for a in db.query(Atendimento).filter(Atendimento.contato == contato)]
    ficha = db.query(Contato).filter(Contato.contato == contato).one_or_none()
    return atendimentos, (ficha.assunto, ficha.situacao, ficha.detalhe) if ficha else None


@pytest.mark.parametrize("tipo", ["saude", "crise", "animal"])
def test_a_urgencia_do_modelo_executa_o_mesmo_caminho_da_trava_de_palavras(db, gemini, alertas, tipo):
    frase_da_trava, mensagem_fixa, _ = POR_TIPO[tipo]
    pela_trava = agent.processar_mensagem(db, frase_da_trava, canal="whatsapp", contato=CLIENTE)
    alertas_da_trava = list(alertas)
    alertas.clear()
    cliente = gemini(roteiro=[_json("atendimento", urgencia=tipo)])

    pelo_modelo = agent.processar_mensagem(db, NEUTRA, canal="whatsapp", contato=OUTRO)

    assert pelo_modelo == pela_trava == {"resposta": mensagem_fixa, "modulo": "emergencia", "escalado": True}
    assert alertas == alertas_da_trava  # o mesmo alerta ao dono (emergência, crise ou escalonamento comum, no caso do animal)
    assert _situacao(db, OUTRO) == _situacao(db, CLIENTE)
    atendimentos, ficha = _situacao(db, OUTRO)
    assert len(atendimentos) == 1 and ficha[1] == "aguardando_pessoa" and ficha[2] is None  # sem detalhe
    assert len(cliente.chamadas) == 1  # só o roteador: os módulos não foram chamados


def test_o_historico_do_turno_e_gravado_como_na_trava(db, gemini):
    from src.db.models import MensagemConversa

    gemini(roteiro=[_json(urgencia="saude")])

    agent.processar_mensagem(db, NEUTRA, canal="whatsapp", contato=CLIENTE)

    assert [(m.role, m.conteudo) for m in db.query(MensagemConversa).order_by(MensagemConversa.id)] == [
        ("user", NEUTRA), ("assistant", MENSAGEM_EMERGENCIA)]


def test_urgencia_nenhuma_segue_o_fluxo_normal(db, gemini):
    cliente = gemini(roteiro=[_json(urgencia="nenhuma"), "Claro, posso ajudar."])

    r = agent.processar_mensagem(db, NEUTRA, canal="whatsapp", contato=CLIENTE)

    assert r["modulo"] == "atendimento" and r["resposta"] == "Claro, posso ajudar." and len(cliente.chamadas) == 2


@pytest.mark.parametrize("devolvido", [_json(urgencia="gravissima"), _json(), '{"categoria": "atendimento", "urgencia": '])
def test_valor_invalido_vira_nenhuma_e_o_fluxo_segue(db, gemini, devolvido):
    gemini(roteiro=[devolvido, "Claro."])

    r = agent.processar_mensagem(db, NEUTRA, canal="whatsapp", contato=CLIENTE)

    assert r["modulo"] == "atendimento" and db.query(Atendimento).count() == 0


@pytest.mark.parametrize("erro", [_erro(429, "RESOURCE_EXHAUSTED"), _erro(503, "UNAVAILABLE"), _erro(504, "DEADLINE_EXCEEDED")])
def test_falha_do_roteador_deixa_so_a_primeira_camada(db, gemini, erro):
    # três falhas do roteador (todas as tentativas), depois a resposta do módulo de atendimento
    cliente = gemini(roteiro=[erro, erro, erro, "Posso ajudar sim."])

    r = agent.processar_mensagem(db, NEUTRA, canal="whatsapp", contato=CLIENTE)

    assert r["modulo"] == "atendimento" and r["resposta"] == "Posso ajudar sim." and db.query(Atendimento).count() == 0
    assert len(cliente.chamadas) == 4


def test_sem_o_modelo_a_trava_de_palavras_continua_atuando(db, gemini):
    cliente = gemini(sempre=_erro(503, "UNAVAILABLE"))

    r = agent.processar_mensagem(db, "estou com dor no peito e falta de ar", canal="whatsapp", contato=CLIENTE)

    assert r["modulo"] == "emergencia" and r["resposta"] == MENSAGEM_EMERGENCIA and cliente.chamadas == []


def test_o_dono_nao_e_afetado_pela_urgencia_do_modelo(db, gemini, monkeypatch):
    monkeypatch.setenv("OWNER_WHATSAPP_NUMBER", DONO)
    cliente = gemini(roteiro=[_json(urgencia="saude"), "Aqui está o resumo."])

    r = agent.processar_mensagem(db, NEUTRA, canal="whatsapp", contato=DONO)

    assert r["modulo"] == "atendimento" and r["resposta"] == "Aqui está o resumo." and len(cliente.chamadas) == 2
    assert db.query(Atendimento).count() == 0 and db.query(Contato).count() == 0


@pytest.mark.parametrize("urgencia_do_modelo", ["crise", "animal", "nenhuma"])
def test_quando_a_trava_de_palavras_aciona_a_urgencia_do_modelo_e_ignorada(db, gemini, urgencia_do_modelo):
    # o roteador nem é chamado: a primeira camada responde antes e o tipo vem dela (saúde), não do modelo
    cliente = gemini(roteiro=[_json(urgencia=urgencia_do_modelo)])

    r = agent.processar_mensagem(db, "estou com dor no peito e falta de ar", canal="whatsapp", contato=CLIENTE)

    assert r["resposta"] == MENSAGEM_EMERGENCIA and cliente.chamadas == []


def test_acima_do_limite_por_minuto_so_vale_a_primeira_camada(db, gemini, monkeypatch):
    monkeypatch.setattr(agent, "LIMITE_MENSAGENS_POR_MINUTO", 0)
    cliente = gemini(roteiro=[_json(urgencia="saude")])

    r = agent.processar_mensagem(db, NEUTRA, canal="whatsapp", contato=CLIENTE)

    assert r["modulo"] == "rate_limit" and cliente.chamadas == []  # o roteador nem rodou


def test_acima_do_teto_diario_so_vale_a_primeira_camada(db, gemini, monkeypatch):
    monkeypatch.setattr(agent, "limite_excedido", lambda *a: "contato")
    cliente = gemini(roteiro=[_json(urgencia="saude")])

    r = agent.processar_mensagem(db, NEUTRA, canal="whatsapp", contato=CLIENTE)

    assert r["modulo"] in ("limite_diario", "limite_diario_silencio") and cliente.chamadas == []


@pytest.mark.parametrize("tipo, origem", [("saude", "M-S"), ("crise", "M-C"), ("animal", "M-A")])
def test_o_log_traz_o_tipo_e_o_identificador_de_origem_e_nenhum_texto(db, gemini, caplog, tipo, origem):
    caplog.set_level(logging.DEBUG)
    gemini(roteiro=[_json(urgencia=tipo)])

    agent.processar_mensagem(db, "Texto Reservado do cliente " + NEUTRA, canal="whatsapp", contato=CLIENTE)

    log = caplog.text
    assert f"({tipo}, padrão {origem})" in log
    assert "Reservado" not in log and CLIENTE not in log


def test_as_origens_do_modelo_sao_fixas():
    assert agent.ORIGEM_DA_URGENCIA_DO_MODELO == {"saude": "M-S", "crise": "M-C", "animal": "M-A"}


# ---------------------------------------------------------------------------
# Documentação
# ---------------------------------------------------------------------------

def test_o_readme_e_o_onboarding_descrevem_as_duas_camadas_o_que_nao_detectam_e_o_aviso_no_perfil():
    raiz = Path(__file__).resolve().parents[1]
    readme = " ".join((raiz / "README.md").read_text(encoding="utf-8").split())
    onboarding = " ".join((raiz / "ONBOARDING_CLIENTE.md").read_text(encoding="utf-8").split())

    for trecho in ("Segunda camada de urgência: classificação do modelo", "na mesma chamada", "sem chamada extra", "`URGENCIAS_VALIDAS`",
                   "`M-S` (saúde), `M-C` (crise) e `M-A` (animal)", "Não vale para o dono", "acima do limite por minuto ou do teto diário",
                   "Sem o modelo, só a primeira camada atua", "O que cada camada NÃO detecta", "Nenhuma das duas é uma garantia"):
        assert trecho in readme, trecho
    for trecho in ("duas camadas", "perfil", "192 (SAMU)", "Nenhuma das duas é uma garantia", "não pode ser dispensado"):
        assert trecho in onboarding, trecho
