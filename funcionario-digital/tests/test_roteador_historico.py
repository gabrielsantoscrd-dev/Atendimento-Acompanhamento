"""O roteador recebe as últimas mensagens da conversa: uma confirmação curta segue o assunto anterior."""

from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import src.core.agent as agente
import src.core.router as roteador
from src.db.models import Base
from src.tools.conversation_history import salvar_turno
from tests.test_llm_resilience import gemini  # noqa: F401  (fixture: cliente Gemini falso)

CONTATO = "5511933334444"
HISTORICO = [
    {"role": "user", "content": "quero contratar a consulta"},
    {"role": "assistant", "content": "Show! Fica R$ 150, confirma pra eu deixar anotado?"},
    {"role": "user", "content": "meu nome é Carlos"},
    {"role": "assistant", "content": "Legal, Carlos! Ficou R$ 150 pela consulta, confirma?"},
]


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setattr("src.tools.conversation_history._redis_client", None)
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    sessao = sessionmaker(bind=engine)()
    yield sessao
    sessao.close()


def _resposta_do_modelo(texto):
    return SimpleNamespace(content=[SimpleNamespace(type="text", text=texto)])


def test_sem_historico_a_entrada_e_so_a_mensagem():
    assert roteador._montar_entrada("pode fechar", None) == "pode fechar"
    assert roteador._montar_entrada("pode fechar", []) == "pode fechar"


def test_so_as_duas_ultimas_mensagens_entram_como_contexto():
    entrada = roteador._montar_entrada("pode fechar, confirmo", HISTORICO)

    assert "quero contratar a consulta" not in entrada and "Show! Fica R$ 150" not in entrada  # as mais antigas ficam de fora
    assert "atendente: Legal, Carlos! Ficou R$ 150 pela consulta, confirma?" in entrada
    assert "cliente: meu nome é Carlos" in entrada
    assert entrada.endswith("Mensagem atual:\npode fechar, confirmo")


def test_cada_mensagem_de_contexto_e_cortada_e_itens_invalidos_sao_ignorados():
    longo = "x" * 1000
    entrada = roteador._montar_entrada("ok", ["lixo", {"role": "user", "content": None}, {"role": "assistant", "content": "   "},
                                              {"role": "user", "content": longo}])

    assert "x" * roteador.TAMANHO_MAXIMO_POR_MENSAGEM in entrada and "x" * (roteador.TAMANHO_MAXIMO_POR_MENSAGEM + 1) not in entrada
    assert "atendente:" not in entrada and "lixo" not in entrada


def test_classificar_envia_o_contexto_ao_modelo_e_pede_para_classificar_a_mensagem_atual(monkeypatch):
    enviados = []

    def falso(system_prompt, mensagens, **kwargs):
        enviados.append((system_prompt, mensagens))
        return _resposta_do_modelo('{"categoria": "vendas"}')

    monkeypatch.setattr(roteador, "call_claude", falso)

    assert roteador.classificar("pode fechar, confirmo", HISTORICO) == "vendas"

    sistema, mensagens = enviados[0]
    assert "MENSAGEM ATUAL" in sistema
    assert len(mensagens) == 1 and mensagens[0]["role"] == "user"
    assert "Legal, Carlos! Ficou R$ 150" in mensagens[0]["content"] and "pode fechar, confirmo" in mensagens[0]["content"]


def test_classificar_sem_historico_continua_igual(monkeypatch):
    enviados = []
    monkeypatch.setattr(roteador, "call_claude",
                        lambda s, m, **k: enviados.append(m) or _resposta_do_modelo('{"categoria": "atendimento"}'))

    roteador.classificar("qual o horário?")

    assert enviados == [[{"role": "user", "content": "qual o horário?"}]]


def test_fallback_por_palavra_chave_olha_so_a_mensagem_atual(monkeypatch):
    def quebra(*a, **k):
        raise RuntimeError("IA fora do ar")

    monkeypatch.setattr(roteador, "call_claude", quebra)
    historico = [{"role": "user", "content": "paguei R$ 200 de despesa e quero contratar"}]  # tem palavras-chave

    assert roteador.classificar("bom dia", historico) == "atendimento"


def test_o_agente_passa_o_historico_sem_a_mensagem_atual(db, monkeypatch):
    for turno in HISTORICO:
        salvar_turno(db, CONTATO, turno["role"], turno["content"])
    recebido = {}

    def falso(mensagem, historico=None):
        recebido["mensagem"], recebido["historico"] = mensagem, historico
        return "vendas"

    monkeypatch.setattr(agente, "classificar", falso)
    monkeypatch.setattr(agente.vendas_handler, "processar_mensagem", lambda db, m, contato=None: {"resposta": "ok"})

    agente.processar_mensagem(db, "pode fechar, confirmo", contato=CONTATO)

    assert recebido["mensagem"] == "pode fechar, confirmo"
    assert [m["content"] for m in recebido["historico"]] == [m["content"] for m in HISTORICO]
    assert all(m["content"] != "pode fechar, confirmo" for m in recebido["historico"])


def test_o_agente_sem_contato_nao_envia_historico(db, monkeypatch):
    recebido = {}
    monkeypatch.setattr(agente, "classificar", lambda m, historico=None: recebido.setdefault("h", historico) or "atendimento")
    monkeypatch.setattr(agente.atendimento_handler, "processar_pergunta", lambda *a, **k: {"resposta": "ok"})

    agente.processar_mensagem(db, "oi")

    assert recebido["h"] is None


def test_de_ponta_a_ponta_a_confirmacao_chega_ao_modelo_do_roteador_com_o_contexto_e_vai_para_vendas(db, gemini, monkeypatch):
    for turno in HISTORICO:
        salvar_turno(db, CONTATO, turno["role"], turno["content"])
    cliente = gemini(roteiro=['{"categoria": "vendas"}'])
    chamado = {}
    monkeypatch.setattr(agente.vendas_handler, "processar_mensagem",
                        lambda db, m, contato=None: chamado.setdefault("vendas", m) and {"resposta": "ok"})

    resultado = agente.processar_mensagem(db, "pode fechar, confirmo", contato=CONTATO)

    texto_enviado = str(cliente.chamadas[0].contents)
    assert "Legal, Carlos! Ficou R$ 150 pela consulta, confirma?" in texto_enviado and "pode fechar, confirmo" in texto_enviado
    assert resultado["modulo"] == "vendas" and chamado["vendas"] == "pode fechar, confirmo"
