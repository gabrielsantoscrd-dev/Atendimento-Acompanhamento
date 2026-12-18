"""
Webhook da WhatsApp Cloud API: verificação (GET), assinatura X-Hub-Signature-256, caixa de entrada
(whatsapp_eventos) com wamid único e variáveis obrigatórias na inicialização.

Este arquivo também define as fixtures usadas pelos demais testes do webhook:
ambiente, banco_whatsapp, subir_app e app_whatsapp.
"""

import hashlib
import hmac
import importlib
import json
import logging
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.db.models import Base, WhatsAppEvento
from tests.test_auth import APP_SECRET_TESTE, CHAVE_SESSAO_TESTE, TOKEN_VERIFICACAO_TESTE

RAIZ = Path(__file__).resolve().parents[1]
PHONE_NUMBER_ID_TESTE = "109876543210"
ACCESS_TOKEN_TESTE = "EAAG-token-de-acesso-de-teste"
CONTATO = "5511912345678"
URL = "/webhook/whatsapp"


# ---- Helpers ----

def assinar(corpo: bytes, segredo: str = APP_SECRET_TESTE) -> str:
    return "sha256=" + hmac.new(segredo.encode("utf-8"), corpo, hashlib.sha256).hexdigest()


def payload_texto(wamid="wamid.T1", contato=CONTATO, texto="Qual o horário de vocês?", timestamp="1700000000",
                  phone_number_id=PHONE_NUMBER_ID_TESTE, tipo="text") -> dict:
    mensagem = {"from": contato, "id": wamid, "timestamp": timestamp, "type": tipo}
    if tipo == "text":
        mensagem["text"] = {"body": texto}
    else:
        mensagem[tipo] = {"id": "MEDIA-1", "mime_type": "audio/ogg; codecs=opus"}
    return {
        "object": "whatsapp_business_account",
        "entry": [{"id": "WABA-1", "changes": [{"field": "messages", "value": {
            "messaging_product": "whatsapp",
            "metadata": {"display_phone_number": "15551234567", "phone_number_id": phone_number_id},
            "contacts": [{"profile": {"name": "Maria"}, "wa_id": contato}],
            "messages": [mensagem],
        }}]}],
    }


def corpo_de(payload) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def postar(client, payload=None, corpo: bytes | None = None, assinatura: str | None = "auto"):
    """POST assinado (assinatura="auto"), sem assinatura (None) ou com a assinatura informada."""
    corpo = corpo_de(payload) if corpo is None else corpo
    cabecalhos = {"Content-Type": "application/json"}
    if assinatura == "auto":
        cabecalhos["X-Hub-Signature-256"] = assinar(corpo)
    elif assinatura is not None:
        cabecalhos["X-Hub-Signature-256"] = assinatura
    return client.post(URL, content=corpo, headers=cabecalhos)


def esperar(condicao, timeout: float = 6.0):
    limite = time.monotonic() + timeout
    while time.monotonic() < limite:
        valor = condicao()
        if valor:
            return valor
        threading.Event().wait(0.02)
    raise AssertionError("a condição não foi atendida a tempo")


def eventos(fabrica) -> list[dict]:
    db = fabrica()
    try:
        return [
            {c.name: getattr(e, c.name) for c in WhatsAppEvento.__table__.columns}
            for e in db.query(WhatsAppEvento).order_by(WhatsAppEvento.id).all()
        ]
    finally:
        db.close()


def _sem_dotenv(monkeypatch):
    """Impede que o .env do projeto reponha variáveis removidas durante o reload."""
    import dotenv
    monkeypatch.setattr(dotenv, "load_dotenv", lambda *a, **k: False)


def _recarregar_app():
    import src.api.main as main_module
    import src.api.webhooks as webhooks_module
    importlib.reload(webhooks_module)
    return importlib.reload(main_module), webhooks_module


# ---- Fixtures ----

@pytest.fixture
def ambiente(monkeypatch):
    monkeypatch.setenv("SESSION_SECRET_KEY", CHAVE_SESSAO_TESTE)
    monkeypatch.setenv("WHATSAPP_VERIFY_TOKEN", TOKEN_VERIFICACAO_TESTE)
    monkeypatch.setenv("WHATSAPP_APP_SECRET", APP_SECRET_TESTE)
    monkeypatch.setenv("WHATSAPP_ACCESS_TOKEN", ACCESS_TOKEN_TESTE)
    monkeypatch.setenv("WHATSAPP_PHONE_NUMBER_ID", PHONE_NUMBER_ID_TESTE)
    monkeypatch.setenv("LLM_MOCK", "true")
    monkeypatch.setattr("src.core.llm_client.MOCK_MODE", True)
    monkeypatch.setattr("src.tools.conversation_history._redis_client", None)
    return monkeypatch


@pytest.fixture
def banco_whatsapp(ambiente, tmp_path):
    """Banco SQLite próprio (arquivo) com as tabelas pela metadata; get_db e o trabalhador usam este banco."""
    from src.db import connection

    engine = create_engine(f"sqlite:///{(tmp_path / 'whatsapp.db').as_posix()}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    fabrica = sessionmaker(bind=engine, autoflush=False)
    ambiente.setattr(connection, "SessionLocal", fabrica)
    yield fabrica
    engine.dispose()


@pytest.fixture
def subir_app(banco_whatsapp):
    """Fábrica de context managers que sobem a app (lifespan completo) sobre o banco de teste."""

    @contextmanager
    def _subir():
        main_module, _ = _recarregar_app()
        with TestClient(main_module.app) as client:
            client.fabrica = banco_whatsapp
            yield client

    return _subir


@pytest.fixture
def app_whatsapp(subir_app):
    with subir_app() as client:
        yield client


# ---- Verificação (handshake) ----

def test_handshake_certo_devolve_200_e_o_challenge_cru(app_whatsapp):
    r = app_whatsapp.get(URL, params={
        "hub.mode": "subscribe", "hub.verify_token": TOKEN_VERIFICACAO_TESTE, "hub.challenge": "1158201444",
    })

    assert r.status_code == 200
    assert r.text == "1158201444"
    assert r.headers["content-type"].startswith("text/plain")


def test_handshake_devolve_o_challenge_sem_alteracao(app_whatsapp):
    desafio = "abc 123&x=ç👍"
    r = app_whatsapp.get(URL, params={
        "hub.mode": "subscribe", "hub.verify_token": TOKEN_VERIFICACAO_TESTE, "hub.challenge": desafio,
    })
    assert r.status_code == 200 and r.text == desafio


@pytest.mark.parametrize("params", [
    {"hub.mode": "subscribe", "hub.verify_token": "errado", "hub.challenge": "1"},
    {"hub.mode": "subscribe", "hub.verify_token": "tóken-não-ascii-é", "hub.challenge": "1"},
    {"hub.mode": "unsubscribe", "hub.verify_token": TOKEN_VERIFICACAO_TESTE, "hub.challenge": "1"},
    {"hub.verify_token": TOKEN_VERIFICACAO_TESTE, "hub.challenge": "1"},
    {"hub.mode": "subscribe", "hub.challenge": "1"},
    {"hub.mode": "subscribe", "hub.verify_token": TOKEN_VERIFICACAO_TESTE},
    {},
])
def test_handshake_errado_devolve_403(app_whatsapp, params):
    r = app_whatsapp.get(URL, params=params)
    assert r.status_code == 403
    assert "1" != r.text


# ---- Assinatura do POST ----

def test_post_sem_assinatura_retorna_401_e_nao_grava_nada(app_whatsapp):
    assert postar(app_whatsapp, payload_texto(), assinatura=None).status_code == 401
    assert eventos(app_whatsapp.fabrica) == []


def test_post_com_assinatura_errada_retorna_401(app_whatsapp):
    corpo = corpo_de(payload_texto())
    assert postar(app_whatsapp, corpo=corpo, assinatura=assinar(corpo, "outro-segredo")).status_code == 401
    assert postar(app_whatsapp, corpo=corpo, assinatura="sha256=" + "0" * 64).status_code == 401
    assert postar(app_whatsapp, corpo=corpo, assinatura="lixo").status_code == 401
    assert eventos(app_whatsapp.fabrica) == []


def test_post_com_corpo_adulterado_retorna_401(app_whatsapp):
    corpo = corpo_de(payload_texto(texto="Qual o horário?"))
    adulterado = corpo.replace("horário".encode("utf-8"), "valores".encode("utf-8"))

    assert postar(app_whatsapp, corpo=adulterado, assinatura=assinar(corpo)).status_code == 401
    assert eventos(app_whatsapp.fabrica) == []


def test_assinatura_valida_com_acento_e_emoji_grava_o_texto_exato(app_whatsapp):
    texto = "Olá! Tudo bem? Quero o preço do pacote 👍 ação"

    r = postar(app_whatsapp, payload_texto(texto=texto))

    assert r.status_code == 200
    [evento] = eventos(app_whatsapp.fabrica)
    assert evento["texto"] == texto
    assert evento["wamid"] == "wamid.T1" and evento["contato"] == CONTATO and evento["tipo"] == "text"


def test_json_invalido_retorna_400_nunca_500(app_whatsapp):
    for corpo in (b"isto nao e json", b"{", b"", "{\"a\": \"\xe7\"}".encode("latin-1")):
        r = postar(app_whatsapp, corpo=corpo)  # assinado: a assinatura é válida
        assert r.status_code == 400, corpo
    assert eventos(app_whatsapp.fabrica) == []


@pytest.mark.parametrize("corpo", [b"[]", b"42", b"null", b'"texto"', b'{"entry": "x"}'])
def test_json_valido_mas_fora_do_formato_retorna_200_sem_gravar(app_whatsapp, corpo):
    assert postar(app_whatsapp, corpo=corpo).status_code == 200
    assert eventos(app_whatsapp.fabrica) == []


# ---- Caixa de entrada ----

def test_post_grava_na_caixa_como_pendente_e_responde_200(app_whatsapp):
    r = postar(app_whatsapp, payload_texto(timestamp="1700000000"))

    assert r.status_code == 200 and r.json() == {"status": "ok"}
    [evento] = eventos(app_whatsapp.fabrica)
    assert evento["status"] == "pendente"  # o trabalhador não roda nestes testes
    assert evento["enviado_em"].isoformat() == "2023-11-14T22:13:20"  # timestamp da Meta, em UTC
    assert evento["recebido_em"] is not None
    assert evento["tentativas_processamento"] == 0 and evento["tentativas_envio"] == 0
    assert evento["resposta"] is None and evento["erro_tipo"] is None


def test_wamid_duplicado_e_ignorado_com_200(app_whatsapp):
    primeira = postar(app_whatsapp, payload_texto(wamid="wamid.DUP", texto="primeira"))
    segunda = postar(app_whatsapp, payload_texto(wamid="wamid.DUP", texto="reenvio da Meta"))

    assert primeira.status_code == segunda.status_code == 200
    [evento] = eventos(app_whatsapp.fabrica)
    assert evento["texto"] == "primeira"


def test_mensagens_de_outro_numero_da_empresa_nao_entram_na_caixa(app_whatsapp):
    assert postar(app_whatsapp, payload_texto(phone_number_id="999")).status_code == 200
    assert eventos(app_whatsapp.fabrica) == []


def test_audio_e_gravado_com_texto_nulo(app_whatsapp):
    postar(app_whatsapp, payload_texto(wamid="wamid.AUDIO", tipo="audio"))

    [evento] = eventos(app_whatsapp.fabrica)
    assert evento["tipo"] == "audio" and evento["texto"] is None


def test_status_failed_e_logado_so_com_wamid_status_e_codigos(app_whatsapp, caplog):
    payload = payload_texto()
    payload["entry"][0]["changes"][0]["value"].pop("messages")
    payload["entry"][0]["changes"][0]["value"]["statuses"] = [
        {"id": "wamid.FALHOU", "status": "failed", "timestamp": "1700000001", "recipient_id": CONTATO,
         "errors": [{"code": 131049, "title": "Message not delivered", "message": "texto longo do erro"}]},
        {"id": "wamid.ENTREGUE", "status": "delivered", "timestamp": "1700000002", "recipient_id": CONTATO},
    ]

    with caplog.at_level(logging.DEBUG):
        r = postar(app_whatsapp, payload)

    assert r.status_code == 200 and eventos(app_whatsapp.fabrica) == []  # statuses não são processados
    log = caplog.text
    assert "wamid.FALHOU" in log and "failed" in log and "131049" in log
    assert "wamid.ENTREGUE" not in log
    for proibido in (CONTATO, "11912345678", "texto longo do erro", "Message not delivered"):
        assert proibido not in log


def test_assinatura_invalida_registra_aviso_sem_corpo_nem_assinatura(app_whatsapp, caplog):
    corpo = corpo_de(payload_texto(texto="CPF 123.456.789-09"))
    with caplog.at_level(logging.DEBUG):
        postar(app_whatsapp, corpo=corpo, assinatura="sha256=" + "a" * 64)

    log = caplog.text
    assert "assinatura inválida" in log
    assert "123.456.789-09" not in log and "a" * 64 not in log and CONTATO not in log


# ---- Variáveis obrigatórias ----

@pytest.mark.parametrize("variavel, valor", [
    ("WHATSAPP_VERIFY_TOKEN", None), ("WHATSAPP_VERIFY_TOKEN", ""), ("WHATSAPP_VERIFY_TOKEN", "curto-demais"),
    ("WHATSAPP_APP_SECRET", None), ("WHATSAPP_APP_SECRET", ""),
])
def test_app_nao_sobe_sem_as_variaveis_do_webhook(ambiente, variavel, valor):
    _sem_dotenv(ambiente)
    if valor is None:
        ambiente.delenv(variavel, raising=False)
    else:
        ambiente.setenv(variavel, valor)

    import src.api.webhooks as webhooks_module
    with pytest.raises(RuntimeError, match=variavel):
        importlib.reload(webhooks_module)

    # restaura os módulos com valores válidos para não afetar outros testes
    ambiente.setenv("WHATSAPP_VERIFY_TOKEN", TOKEN_VERIFICACAO_TESTE)
    ambiente.setenv("WHATSAPP_APP_SECRET", APP_SECRET_TESTE)
    _recarregar_app()


def test_mensagem_de_erro_cita_so_o_nome_da_variavel(ambiente):
    _sem_dotenv(ambiente)
    ambiente.setenv("WHATSAPP_VERIFY_TOKEN", "segredo-curto")
    import src.api.webhooks as webhooks_module
    with pytest.raises(RuntimeError) as erro:
        importlib.reload(webhooks_module)
    assert "segredo-curto" not in str(erro.value)
    ambiente.setenv("WHATSAPP_VERIFY_TOKEN", TOKEN_VERIFICACAO_TESTE)
    _recarregar_app()


def test_sem_token_de_acesso_a_app_sobe_com_aviso_citando_so_os_nomes(subir_app, ambiente, caplog):
    ambiente.delenv("WHATSAPP_ACCESS_TOKEN")
    with caplog.at_level(logging.WARNING):
        with subir_app():
            pass

    avisos = " ".join(r.getMessage() for r in caplog.records if "incompleta" in r.getMessage())
    assert "WHATSAPP_ACCESS_TOKEN" in avisos and ACCESS_TOKEN_TESTE not in caplog.text


# ---- Configuração: .env.example e novo_cliente ----

@pytest.mark.parametrize("caminho", [
    RAIZ.parent / ".env.example", RAIZ / ".env.example", RAIZ / "clientes" / "_template" / ".env.example",
])
def test_env_examples_trocam_webhook_secret_token_pelas_variaveis_da_meta(caminho):
    texto = caminho.read_text(encoding="utf-8")
    linhas = texto.splitlines()

    assert "WEBHOOK_SECRET_TOKEN" not in texto and "header apikey" not in texto
    for variavel in ("WHATSAPP_VERIFY_TOKEN=", "WHATSAPP_APP_SECRET="):
        assert linhas.count(variavel) == 1
        assert linhas[linhas.index(variavel) - 1].startswith("#")
    assert "mínimo 32 caracteres" in linhas[linhas.index("WHATSAPP_VERIFY_TOKEN=") - 1]


# ---- Log de acesso do uvicorn não pode trazer o token de verificação ----

def test_log_de_acesso_do_uvicorn_nao_registra_o_token_de_verificacao(caplog):
    import src.logs.logger  # noqa: F401  (instala o filtro no logger uvicorn.access)

    acesso = logging.getLogger("uvicorn.access")
    acesso.addHandler(caplog.handler)  # uvicorn.access não propaga para o logger raiz
    try:
        with caplog.at_level(logging.INFO, logger="uvicorn.access"):
            acesso.info(
                '%s - "%s %s HTTP/%s" %d', "127.0.0.1:5000", "GET",
                f"/webhook/whatsapp?hub.mode=subscribe&hub.verify_token={TOKEN_VERIFICACAO_TESTE}&hub.challenge=123",
                "1.1", 200,
            )
    finally:
        acesso.removeHandler(caplog.handler)

    log = caplog.text
    assert TOKEN_VERIFICACAO_TESTE not in log
    assert "hub.verify_token=***" in log and "hub.challenge=123" in log and "GET" in log


# ---- B: falha de assinatura registra motivo, tamanho do corpo e se o segredo está definido ----

@pytest.mark.parametrize("motivo, cabecalho", [
    ("ausente", None),
    ("malformado", "sha256=nao-e-hexadecimal"),
    ("divergente", "sha256=" + "ab" * 32),
])
def test_assinatura_invalida_registra_motivo_tamanho_e_segredo_sem_vazar_dados(app_whatsapp, caplog, motivo, cabecalho):
    texto_secreto = "CPF 123.456.789-09 da Maria"
    corpo = corpo_de(payload_texto(texto=texto_secreto))
    hash_correto = assinar(corpo).removeprefix("sha256=")

    with caplog.at_level(logging.DEBUG):
        r = postar(app_whatsapp, corpo=corpo, assinatura=cabecalho)

    assert r.status_code == 401
    avisos = [m.getMessage() for m in caplog.records if "assinatura inválida" in m.getMessage()]
    assert len(avisos) == 1
    assert f"motivo: {motivo}" in avisos[0]
    assert f"corpo de {len(corpo)} bytes" in avisos[0]
    assert "WHATSAPP_APP_SECRET definido: sim" in avisos[0]
    log = caplog.text
    for proibido in (texto_secreto, "123.456.789-09", "Maria", APP_SECRET_TESTE, hash_correto, "ab" * 32,
                     "nao-e-hexadecimal", "sha256=", CONTATO):
        assert proibido not in log, f"vazou no log: {proibido!r}"


def test_assinatura_invalida_nao_grava_nada_para_cada_motivo(app_whatsapp):
    corpo = corpo_de(payload_texto())
    for cabecalho in (None, "sha256=xyz", "sha256=" + "0" * 64):
        assert postar(app_whatsapp, corpo=corpo, assinatura=cabecalho).status_code == 401
    assert eventos(app_whatsapp.fabrica) == []


# ---- A: mensagem sem contato não entra na caixa ----

def test_mensagem_sem_contato_e_descartada_e_logada_so_com_wamid_e_nomes_dos_campos(app_whatsapp, caplog):
    payload = payload_texto(wamid="wamid.OK", texto="mensagem válida")
    mensagens = payload["entry"][0]["changes"][0]["value"]["messages"]
    mensagens.append({"from_user_id": "BR.13491208655302741918", "id": "wamid.BSUID", "timestamp": "1700000001",
                      "type": "text", "text": {"body": "texto sem remetente com CPF 123.456.789-09"}})
    mensagens.append({"from": "", "id": "wamid.VAZIO", "timestamp": "1700000002", "type": "text",
                      "text": {"body": "outro texto sem remetente"}})

    with caplog.at_level(logging.DEBUG):
        r = postar(app_whatsapp, payload)

    assert r.status_code == 200  # continua respondendo 200
    assert [e["wamid"] for e in eventos(app_whatsapp.fabrica)] == ["wamid.OK"]  # só a válida entrou na caixa
    avisos = [m.getMessage() for m in caplog.records if "sem contato" in m.getMessage()]
    assert len(avisos) == 1  # um aviso por chamada, com o total
    assert avisos[0].startswith("2 mensagem(ns) sem contato descartada(s)")
    assert "wamid=wamid.BSUID" in avisos[0] and "wamid=wamid.VAZIO" in avisos[0]
    assert "from_user_id" in avisos[0] and "'text'" in avisos[0]  # NOMES dos campos
    for proibido in ("BR.13491208655302741918", "123.456.789-09", "sem remetente", "mensagem válida"):
        assert proibido not in caplog.text, f"vazou no log: {proibido!r}"


def test_mensagem_valida_nao_gera_aviso_de_contato(app_whatsapp, caplog):
    with caplog.at_level(logging.DEBUG):
        postar(app_whatsapp, payload_texto())
    assert "sem contato" not in caplog.text


# ---- C: status de outro número ----

def test_status_de_outro_numero_nao_e_logado(app_whatsapp, caplog):
    payload = payload_texto(phone_number_id="999999999")
    valor = payload["entry"][0]["changes"][0]["value"]
    valor.pop("messages")
    valor["statuses"] = [{"id": "wamid.OUTRO-NUMERO", "status": "failed", "timestamp": "1",
                          "recipient_id": CONTATO, "errors": [{"code": 131049, "title": "x"}]}]

    with caplog.at_level(logging.DEBUG):
        r = postar(app_whatsapp, payload)

    assert r.status_code == 200 and eventos(app_whatsapp.fabrica) == []
    assert "wamid.OUTRO-NUMERO" not in caplog.text and "131049" not in caplog.text


# ---- D: .env.example diz onde obter cada valor ----

def _comentario_acima(linhas: list[str], variavel: str) -> str:
    posicao = linhas.index(variavel + "=")
    bloco = []
    for linha in reversed(linhas[:posicao]):
        if not linha.startswith("#"):
            break
        bloco.insert(0, linha)
    return " ".join(bloco)


@pytest.mark.parametrize("caminho", [
    RAIZ.parent / ".env.example", RAIZ / ".env.example", RAIZ / "clientes" / "_template" / ".env.example",
])
def test_env_examples_dizem_onde_obter_cada_valor_da_meta(caminho):
    linhas = caminho.read_text(encoding="utf-8").splitlines()

    segredo = _comentario_acima(linhas, "WHATSAPP_APP_SECRET")
    assert "Configurações do app" in segredo and "Básico" in segredo
    assert "NÃO é o token de verificação nem o de acesso" in segredo

    verificacao = _comentario_acima(linhas, "WHATSAPP_VERIFY_TOKEN")
    assert "VOCÊ escolhe" in verificacao and "Verify token" in verificacao and "webhook" in verificacao

    acesso = _comentario_acima(linhas, "WHATSAPP_ACCESS_TOKEN")
    assert "USUÁRIO DO SISTEMA" in acesso and "token de teste" in acesso and "expira" in acesso

    numero = _comentario_acima(linhas, "WHATSAPP_PHONE_NUMBER_ID")
    assert "Phone number ID" in numero and "NÃO é o número de telefone" in numero
