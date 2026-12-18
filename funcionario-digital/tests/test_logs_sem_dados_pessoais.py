"""
Logs sem dados pessoais: o fluxo do webhook não pode gravar texto de mensagem, nome, CPF,
telefone, pergunta ou resposta da IA em nenhum log; só metadados (módulo, confiança,
tamanhos, identificador curto da conversa) e telefones mascarados nas falhas de envio.
"""

import asyncio
import hashlib
import json
import logging
from types import SimpleNamespace

import pytest

from src.core.agent import processar_mensagem
from src.db.models import LogDecisao
from src.logs.logger import (
    identificador_conversa, logger, mascarar_numeros_em_texto, mascarar_telefone, registrar_decisao,
)
from tests.test_auth import APP_SECRET_TESTE, TOKEN_VERIFICACAO_TESTE
from tests.test_llm_resilience import gemini  # noqa: F401  (fixture: cliente Gemini falso)
from tests.test_webhook_auth import (  # noqa: F401  (fixtures e helpers)
    ACCESS_TOKEN_TESTE, app_whatsapp, ambiente, banco_whatsapp, esperar, eventos, payload_texto, postar, subir_app,
)

pytestmark = pytest.mark.trabalhador_real  # o fluxo do webhook usa o trabalhador de verdade

NOME = "Maria Aparecida da Silva"
CPF = "123.456.789-09"
TELEFONE_NA_MENSAGEM = "11987654321"
NUMERO_REMETENTE = "5511912345678"
MENSAGEM = f"Oi, meu nome é {NOME}, meu CPF é {CPF} e meu telefone é {TELEFONE_NA_MENSAGEM}. Qual o horário?"
RESPOSTA_IA = f"Olá {NOME}, anotei o CPF {CPF} e o telefone {TELEFONE_NA_MENSAGEM}."

PAYLOAD = payload_texto(wamid="wamid.LOG1", contato=NUMERO_REMETENTE, texto=MENSAGEM)
VALORES_PROIBIDOS = [
    NOME, "Maria", "Aparecida", CPF, "12345678909", TELEFONE_NA_MENSAGEM, NUMERO_REMETENTE,
    "11912345678", "Qual o horário",
]


def _todo_o_log(caplog, capsys) -> str:
    saida = capsys.readouterr()
    return "\n".join([r.getMessage() for r in caplog.records] + [caplog.text, saida.out, saida.err])


def _decisoes(caplog) -> list[dict]:
    return [
        json.loads(r.getMessage().split("Decisao tomada: ", 1)[1])
        for r in caplog.records
        if r.getMessage().startswith("Decisao tomada: ")
    ]


class _Envio:
    def __init__(self):
        self.tentativas = []
        self.falhas = []

    def __call__(self, para, texto):
        self.tentativas.append((para, texto))
        if self.falhas:
            raise self.falhas.pop(0)
        return "wamid.RESPOSTA"


@pytest.fixture
def fluxo(app_whatsapp, gemini, monkeypatch, caplog):  # noqa: F811
    """Webhook + trabalhador reais, com Gemini falso que devolve uma resposta contendo dados pessoais."""
    gemini(roteiro=['{"categoria": "atendimento"}', RESPOSTA_IA])
    envio = _Envio()
    monkeypatch.setattr("src.integrations.whatsapp_cloud_client.enviar_texto", envio)
    monkeypatch.setattr("src.core.whatsapp_worker.time", SimpleNamespace(sleep=lambda s: None))
    monkeypatch.setattr("src.tools.conversation_history._redis_client", None)
    caplog.set_level(logging.DEBUG)
    app_whatsapp.envio = envio
    return app_whatsapp


def _postar_e_esperar(client, status="concluido"):
    # o trabalhador grava o status e SÓ DEPOIS escreve o log final ("concluído" / "terminou em erro"): esperar
    # também por essa linha evita ler o log antes de ela existir (corrida vista sob carga)
    marcador = "concluído" if status == "concluido" else "terminou em erro"
    vistos = []

    class _Captura(logging.Handler):
        def emit(self, registro):
            vistos.append(registro.getMessage())

    captura = _Captura()
    logger.addHandler(captura)
    try:
        resposta = postar(client, PAYLOAD)
        esperar(lambda: any(e["status"] == status for e in eventos(client.fabrica)))
        esperar(lambda: any(marcador in m for m in vistos))
    finally:
        logger.removeHandler(captura)
    return resposta


# ---- Fluxo do webhook ----

def test_nenhum_log_do_fluxo_do_webhook_contem_dados_pessoais(fluxo, caplog, capsys):
    resposta = _postar_e_esperar(fluxo)

    assert resposta.status_code == 200
    assert fluxo.envio.tentativas == [(NUMERO_REMETENTE, RESPOSTA_IA)]  # a resposta completa segue para o cliente
    log = _todo_o_log(caplog, capsys)
    assert "Decisao tomada" in log and "wamid.LOG1" in log  # os logs existem (e o wamid pode aparecer)
    for valor in VALORES_PROIBIDOS + [RESPOSTA_IA, TOKEN_VERIFICACAO_TESTE, APP_SECRET_TESTE, ACCESS_TOKEN_TESTE]:
        assert valor not in log, f"vazou no log: {valor!r}"


def test_log_de_decisao_traz_modulo_confianca_e_tamanhos(fluxo, caplog):
    _postar_e_esperar(fluxo)

    decisoes = _decisoes(caplog)
    assert len(decisoes) == 1
    decisao = decisoes[0]
    assert decisao["modulo"] == "atendimento"
    assert decisao["confianca"] == 0.9
    assert decisao["ferramentas"] == []
    assert decisao["entrada_chars"] == len(MENSAGEM)
    assert decisao["acao_chars"] == len(RESPOSTA_IA)
    assert "entrada" not in decisao and "acao" not in decisao


def test_o_que_e_gravado_no_banco_nao_mudou(fluxo):
    _postar_e_esperar(fluxo)

    db = fluxo.fabrica()
    try:
        registro = db.query(LogDecisao).one()
    finally:
        db.close()
    assert registro.entrada == MENSAGEM
    assert registro.acao_tomada == RESPOSTA_IA
    assert registro.modulo == "atendimento"


def test_falha_de_envio_nao_vaza_numero_nem_texto_no_log(fluxo, caplog, capsys):
    fluxo.envio.falhas = [RuntimeError(f"Connection refused ao enviar para {NUMERO_REMETENTE}: {RESPOSTA_IA}")] * 3

    _postar_e_esperar(fluxo, status="erro")

    log = _todo_o_log(caplog, capsys)
    assert "RuntimeError" in log
    for valor in VALORES_PROIBIDOS + [RESPOSTA_IA, "Connection refused"]:
        assert valor not in log, f"vazou no log: {valor!r}"


# ---- Rate limit e falha do agente ----

@pytest.fixture
def db_memoria(monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from src.db.models import Base

    monkeypatch.setattr("src.tools.conversation_history._redis_client", None)
    monkeypatch.delenv("OWNER_WHATSAPP_NUMBER", raising=False)
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    sessao = sessionmaker(bind=engine)()
    yield sessao
    sessao.close()


def test_rate_limit_registra_so_o_identificador_da_conversa(db_memoria, monkeypatch, caplog):
    import src.core.agent as agent_module

    monkeypatch.setattr("src.core.llm_client.MOCK_MODE", True)
    monkeypatch.setattr(agent_module, "LIMITE_MENSAGENS_POR_MINUTO", 1)
    with caplog.at_level(logging.WARNING, logger="funcionario-digital"):
        for _ in range(3):
            processar_mensagem(db_memoria, "oi", contato=NUMERO_REMETENTE)

    avisos = [r.getMessage() for r in caplog.records if "Rate limit" in r.getMessage()]
    assert avisos and all(identificador_conversa(NUMERO_REMETENTE) in a for a in avisos)
    assert not any(NUMERO_REMETENTE in a or "11912345678" in a for a in avisos)


def test_falha_do_agente_registra_identificador_e_so_o_tipo_da_excecao(db_memoria, monkeypatch, caplog):
    def explode(*args, **kwargs):
        raise RuntimeError(f"erro com {NOME} CPF {CPF} fone {NUMERO_REMETENTE}")

    monkeypatch.setattr("src.core.agent.classificar", explode)
    with caplog.at_level(logging.ERROR, logger="funcionario-digital"):
        resultado = processar_mensagem(db_memoria, MENSAGEM, contato=NUMERO_REMETENTE)

    assert resultado["modulo"] == "erro"
    mensagens = [r.getMessage() for r in caplog.records]
    assert any(identificador_conversa(NUMERO_REMETENTE) in m and "RuntimeError" in m for m in mensagens)
    for valor in (NOME, CPF, NUMERO_REMETENTE):
        assert not any(valor in m for m in mensagens)


# ---- Outros pontos ----

def test_erro_ao_salvar_log_no_banco_registra_so_o_tipo(caplog):
    class BancoQuebrado:
        def add(self, *_):
            raise ValueError(f"parametros: ({MENSAGEM!r},)")

        def commit(self):
            pass

    with caplog.at_level(logging.ERROR, logger="funcionario-digital"):
        registrar_decisao(BancoQuebrado(), "atendimento", MENSAGEM, RESPOSTA_IA)

    erros = " ".join(r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR)
    assert "ValueError" in erros
    assert NOME not in erros and CPF not in erros


def test_erro_critico_global_registra_so_o_tipo(ambiente, caplog):  # noqa: F811
    import src.api.main as main_module  # a fixture ambiente define as variáveis obrigatórias da app

    requisicao = SimpleNamespace(url=SimpleNamespace(path="/qualquer"), method="POST")
    with caplog.at_level(logging.ERROR, logger="funcionario-digital"):
        resposta = asyncio.run(
            main_module.gerenciador_erros_global(requisicao, RuntimeError(f"{NOME} {CPF}"))
        )

    assert resposta.status_code == 500
    erro = " ".join(r.getMessage() for r in caplog.records)
    assert "RuntimeError" in erro and "/qualquer" in erro
    assert NOME not in erro and CPF not in erro


# ---- Funções auxiliares ----

def test_identificador_da_conversa_e_hash_curto_e_estavel():
    esperado = hashlib.sha256(NUMERO_REMETENTE.encode()).hexdigest()[:8]
    assert identificador_conversa(NUMERO_REMETENTE) == esperado
    assert len(esperado) == 8 and NUMERO_REMETENTE not in esperado
    assert identificador_conversa(None) == "-"


def test_mascara_de_telefone_mantem_so_os_4_ultimos_digitos():
    assert mascarar_telefone("5511912345678") == "*********5678"
    assert mascarar_telefone("1234") == "1234"
    assert mascarar_telefone(None) == "-"
    assert mascarar_numeros_em_texto("erro para 5511912345678@s.whatsapp.net status 503") == (
        "erro para *********5678@s.whatsapp.net status 503"
    )
