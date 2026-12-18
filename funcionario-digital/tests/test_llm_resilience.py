"""
Testes do roteador da IA, do timeout/repetição de tentativas do llm_client e do
agente rodando em thread no webhook.

Com LLM_MOCK=false e um cliente Gemini FALSO injetado na camada mais baixa
(llm_client._client): call_claude e o roteador rodam de verdade.
"""

import logging
from types import SimpleNamespace

import httpx
import pytest
from google.genai import errors
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import src.core.llm_client as llm_client
from src.core.agent import MENSAGEM_FALLBACK, processar_mensagem
from src.core.router import classificar
from src.db.models import Base


def _erro(codigo: int, status: str):
    classe = errors.ServerError if codigo >= 500 else errors.ClientError
    return classe(codigo, {"error": {"code": codigo, "status": status, "message": "falha simulada"}})


def _resposta(texto: str):
    parte = SimpleNamespace(text=texto, function_call=None, thought_signature=None)
    return SimpleNamespace(candidates=[SimpleNamespace(content=SimpleNamespace(parts=[parte]))])


class ClienteGeminiFalso:
    """Imita genai.Client: .models.generate_content(model, contents, config)."""

    def __init__(self, roteiro=(), sempre=None, duracao_falha=0.0, relogio=None):
        self.models = self
        self.roteiro = list(roteiro)  # itens: Exception (levantada) ou str (resposta de texto)
        self.sempre = sempre
        self.duracao_falha = duracao_falha
        self.relogio = relogio
        self.chamadas = []

    def generate_content(self, model, contents, config):
        self.chamadas.append(SimpleNamespace(model=model, contents=contents, config=config))
        item = self.roteiro.pop(0) if self.roteiro else self.sempre
        if item is None:
            raise AssertionError("cliente falso sem resposta roteirizada")
        if isinstance(item, Exception):
            if self.relogio is not None:
                # a chamada real é interrompida no timeout que recebeu (em ms)
                self.relogio.avancar(min(self.duracao_falha, config.http_options.timeout / 1000))
            raise item
        return item if not isinstance(item, str) else _resposta(item)


class RelogioFalso:
    def __init__(self):
        self.agora = 0.0

    def avancar(self, segundos):
        self.agora += segundos

    def monotonic(self):
        return self.agora


@pytest.fixture
def gemini(monkeypatch):
    """Instala o cliente falso (sem sleeps reais) e desliga o modo mock."""
    monkeypatch.setattr(llm_client, "MOCK_MODE", False)
    esperas = []
    monkeypatch.setattr(llm_client.time, "sleep", esperas.append)

    def instalar(**kwargs):
        cliente = ClienteGeminiFalso(**kwargs)
        cliente.esperas = esperas
        monkeypatch.setattr(llm_client, "_client", cliente)
        return cliente

    instalar.esperas = esperas
    return instalar


def _chamar():
    return llm_client.call_claude("sistema", [{"role": "user", "content": "oi"}])


# ---- Roteador: caminho real ----

def test_roteador_usa_a_classificacao_do_modelo_e_nao_a_palavra_chave(gemini):
    cliente = gemini(roteiro=['{"categoria": "financeiro"}'])

    # sem palavras-chave de financeiro: a palavra-chave daria "atendimento"
    assert classificar("bom dia, tudo bem?") == "financeiro"

    chamada = cliente.chamadas[0]
    assert "classificador" in chamada.config.system_instruction
    assert chamada.contents[0].parts[0].text == "bom dia, tudo bem?"


def test_roteador_aceita_json_dentro_de_bloco_markdown(gemini):
    gemini(roteiro=['```json\n{"categoria": "vendas"}\n```'])
    assert classificar("bom dia") == "vendas"


def test_falha_do_provedor_no_roteador_cai_na_palavra_chave_e_registra_so_o_tipo(gemini, caplog):
    gemini(roteiro=[_erro(500, "INTERNAL")])
    mensagem = "Gastei R$ 50 na nota fiscal da Maria"

    with caplog.at_level(logging.ERROR, logger="funcionario-digital"):
        assert classificar(mensagem) == "financeiro"  # palavra-chave

    registros = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert any("ServerError" in r for r in registros)
    assert not any("Maria" in r or "falha simulada" in r or "R$ 50" in r for r in registros)


def test_resposta_que_nao_e_json_tambem_cai_na_palavra_chave(gemini, caplog):
    gemini(roteiro=["não sei classificar"])
    with caplog.at_level(logging.ERROR, logger="funcionario-digital"):
        assert classificar("quero fazer um orçamento") == "vendas"
    assert any("JSONDecodeError" in r.getMessage() for r in caplog.records)


# ---- llm_client: timeout explícito ----

def test_chamada_ao_gemini_tem_timeout_explicito_de_30s_por_padrao(gemini):
    cliente = gemini(roteiro=["ok"])
    _chamar()
    assert cliente.chamadas[0].config.http_options.timeout == 30_000


def test_timeout_configuravel_por_llm_timeout_segundos(gemini, monkeypatch):
    monkeypatch.setenv("LLM_TIMEOUT_SEGUNDOS", "12")
    assert llm_client._ler_timeout_segundos() == 12.0
    monkeypatch.setattr(llm_client, "LLM_TIMEOUT_SEGUNDOS", llm_client._ler_timeout_segundos())
    cliente = gemini(roteiro=["ok"])
    _chamar()
    assert cliente.chamadas[0].config.http_options.timeout == 12_000


@pytest.mark.parametrize("valor", ["abc", "0", "-5"])
def test_timeout_invalido_volta_ao_padrao(monkeypatch, valor):
    monkeypatch.setenv("LLM_TIMEOUT_SEGUNDOS", valor)
    assert llm_client._ler_timeout_segundos() == 30.0


# ---- llm_client: repetição com backoff ----

def test_503_repete_e_depois_funciona(gemini):
    cliente = gemini(roteiro=[_erro(503, "UNAVAILABLE"), _erro(503, "UNAVAILABLE"), "resposta final"])
    resposta = _chamar()

    assert resposta.content[0].text == "resposta final"
    assert len(cliente.chamadas) == 3
    assert len(gemini.esperas) == 2
    assert all(0 < e <= 8 for e in gemini.esperas)


def test_429_aciona_backoff_e_depois_funciona(gemini):
    cliente = gemini(roteiro=[_erro(429, "RESOURCE_EXHAUSTED"), "resposta final"])
    resposta = _chamar()

    assert resposta.content[0].text == "resposta final"
    assert len(cliente.chamadas) == 2
    assert len(gemini.esperas) == 1 and 0 < gemini.esperas[0] <= 8


@pytest.mark.parametrize("codigo, status", [(504, "DEADLINE_EXCEEDED"), (504, "GATEWAY_TIMEOUT"), (500, "DEADLINE_EXCEEDED")])
def test_504_e_deadline_exceeded_repetem_e_depois_funcionam(gemini, codigo, status):
    cliente = gemini(roteiro=[_erro(codigo, status), _erro(codigo, status), "resposta final"])
    resposta = _chamar()

    assert resposta.content[0].text == "resposta final"
    assert len(cliente.chamadas) == 3 and len(gemini.esperas) == 2
    assert all(0 < e <= 8 for e in gemini.esperas)


def test_504_persistente_usa_o_mesmo_numero_de_tentativas_e_levanta_o_erro_original(gemini):
    cliente = gemini(sempre=_erro(504, "DEADLINE_EXCEEDED"))

    with pytest.raises(errors.ServerError):  # não é cota: o erro original sobe, como no 503
        _chamar()
    assert len(cliente.chamadas) == llm_client.MAX_TENTATIVAS == 3 and len(gemini.esperas) == 2


def test_backoff_cresce_e_nunca_passa_de_8_segundos(gemini, monkeypatch):
    monkeypatch.setattr(llm_client.random, "uniform", lambda a, b: b)  # sem sorteio: jitter máximo
    monkeypatch.setattr(llm_client, "MAX_TENTATIVAS", 6)
    gemini(roteiro=[_erro(503, "UNAVAILABLE")] * 5 + ["ok"])
    _chamar()
    assert gemini.esperas == [1, 2, 4, 8, 8]


def test_429_persistente_esgota_tentativas_e_vai_para_o_fallback_do_agente(gemini, monkeypatch):
    cliente = gemini(sempre=_erro(429, "RESOURCE_EXHAUSTED"))

    with pytest.raises(RuntimeError, match="Cota da API de IA esgotada"):
        _chamar()
    assert len(cliente.chamadas) == llm_client.MAX_TENTATIVAS == 3

    # caminho de falha existente: o agente devolve a mensagem de fallback
    monkeypatch.delenv("OWNER_WHATSAPP_NUMBER", raising=False)
    monkeypatch.setattr("src.tools.conversation_history._redis_client", None)
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    try:
        resultado = processar_mensagem(db, "Qual o horário de vocês?")
    finally:
        db.close()
    assert resultado["resposta"] == MENSAGEM_FALLBACK
    assert resultado["modulo"] == "erro"


def test_timeout_e_tratado_como_as_demais_falhas_transitorias(gemini):
    cliente = gemini(roteiro=[httpx.ReadTimeout("sem resposta"), "resposta final"])
    assert _chamar().content[0].text == "resposta final"
    assert len(cliente.chamadas) == 2 and len(gemini.esperas) == 1


def test_timeout_persistente_esgota_tentativas_e_leva_ao_fallback(gemini, monkeypatch):
    cliente = gemini(sempre=httpx.ReadTimeout("sem resposta"))

    with pytest.raises(httpx.ReadTimeout):
        _chamar()
    assert len(cliente.chamadas) == 3

    monkeypatch.delenv("OWNER_WHATSAPP_NUMBER", raising=False)
    monkeypatch.setattr("src.tools.conversation_history._redis_client", None)
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    try:
        assert processar_mensagem(db, "Qual o horário de vocês?")["resposta"] == MENSAGEM_FALLBACK
    finally:
        db.close()


def test_erro_nao_transitorio_nao_repete(gemini):
    cliente = gemini(sempre=_erro(400, "INVALID_ARGUMENT"))
    with pytest.raises(errors.ClientError):
        _chamar()
    assert len(cliente.chamadas) == 1 and gemini.esperas == []


def test_tempo_total_nunca_passa_de_cerca_de_90_segundos(gemini, monkeypatch):
    relogio = RelogioFalso()
    monkeypatch.setattr(llm_client.time, "monotonic", relogio.monotonic)
    monkeypatch.setattr(llm_client.time, "sleep", relogio.avancar)
    # cada tentativa gasta o timeout inteiro (30 s) antes de falhar
    cliente = gemini(sempre=httpx.ReadTimeout("sem resposta"), duracao_falha=30.0, relogio=relogio)
    monkeypatch.setattr(llm_client, "MAX_TENTATIVAS", 10)

    with pytest.raises(httpx.ReadTimeout):
        _chamar()

    assert relogio.agora <= 90
    assert len(cliente.chamadas) < 10  # o orçamento de tempo encerrou antes de esgotar as tentativas
    # nenhuma chamada recebeu timeout maior do que o tempo que restava
    assert all(c.config.http_options.timeout <= 30_000 for c in cliente.chamadas)


def test_modo_mock_continua_sem_tocar_no_cliente(monkeypatch):
    monkeypatch.setattr(llm_client, "MOCK_MODE", True)

    class ClienteProibido:
        models = None

    monkeypatch.setattr(llm_client, "_client", ClienteProibido())
    resposta = llm_client.call_claude("categoria", [{"role": "user", "content": "gastei R$ 10"}])
    assert resposta.content[0].text == '{"categoria": "financeiro"}'


# ---- .env.example ----

@pytest.mark.parametrize("sufixo", ["../.env.example", ".env.example", "clientes/_template/.env.example"])
def test_env_example_documenta_llm_timeout_segundos(sufixo):
    from pathlib import Path
    caminho = Path(__file__).resolve().parents[1] / sufixo
    linhas = caminho.read_text(encoding="utf-8").splitlines()
    assert linhas.count("LLM_TIMEOUT_SEGUNDOS=30") == 1
    anteriores = linhas[: linhas.index("LLM_TIMEOUT_SEGUNDOS=30")]
    assert anteriores[-1].startswith("#") and "segundos" in "\n".join(anteriores[-3:])
