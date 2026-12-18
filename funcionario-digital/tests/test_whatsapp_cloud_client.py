"""
Testes do cliente da WhatsApp Cloud API (sem rede: dublê no nível da biblioteca HTTP, httpx.MockTransport).
"""

import hashlib
import hmac
import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import src.integrations.whatsapp_cloud_client as wc
import src.tools.conversation_history as ch
from src.db.models import Base, MensagemConversa
from src.integrations.whatsapp_cloud_client import WhatsAppAPIError

TOKEN = "EAAG-token-secreto-de-teste"
PHONE_NUMBER_ID = "109876543210"
DESTINO = "5511912345678"
TEXTO = "Olá! Seu CPF 123.456.789-09 está ok 👍"
URL_PADRAO = f"https://graph.facebook.com/v25.0/{PHONE_NUMBER_ID}/messages"
WAMID = "wamid.HBgNNTUxMTkxMjM0NTY3OBUCABIYFA"


def _ok(wamid: str = WAMID) -> httpx.Response:
    return httpx.Response(200, json={
        "messaging_product": "whatsapp",
        "contacts": [{"input": DESTINO, "wa_id": DESTINO}],
        "messages": [{"id": wamid}],
    })


def _erro_graph(status: int, codigo: int = 131030, tipo: str = "OAuthException") -> httpx.Response:
    return httpx.Response(status, json={"error": {
        "message": f"(#{codigo}) Recipient phone number {DESTINO} not in allowed list. {TEXTO}",
        "type": tipo, "code": codigo, "error_data": {"messaging_product": "whatsapp", "details": TEXTO},
        "fbtrace_id": "AbCdEf",
    }})


class ServidorFalso:
    """Responde, em ordem, ao roteiro: httpx.Response ou classe de exceção (levantada com a requisição)."""

    def __init__(self, roteiro):
        self.roteiro = list(roteiro)
        self.requisicoes: list[httpx.Request] = []

    def __call__(self, requisicao: httpx.Request) -> httpx.Response:
        self.requisicoes.append(requisicao)
        item = self.roteiro.pop(0)
        if isinstance(item, type) and issubclass(item, Exception):
            raise item("falha simulada", request=requisicao)
        return item

    def corpo(self, indice: int = 0) -> dict:
        return json.loads(self.requisicoes[indice].content)


@pytest.fixture
def config(monkeypatch):
    monkeypatch.setenv("WHATSAPP_ACCESS_TOKEN", TOKEN)
    monkeypatch.setenv("WHATSAPP_PHONE_NUMBER_ID", PHONE_NUMBER_ID)
    monkeypatch.delenv("WHATSAPP_GRAPH_VERSION", raising=False)
    monkeypatch.delenv("WHATSAPP_TIMEOUT_SEGUNDOS", raising=False)


@pytest.fixture
def servidor(config, monkeypatch):
    """Instala o dublê de transporte e substitui time.sleep (anota as esperas)."""
    esperas = []
    monkeypatch.setattr(wc.time, "sleep", esperas.append)
    cliente_real = httpx.Client

    def instalar(*roteiro):
        falso = ServidorFalso(roteiro)
        monkeypatch.setattr(httpx, "Client", lambda **kw: cliente_real(transport=httpx.MockTransport(falso), **kw))
        falso.esperas = esperas
        return falso

    return instalar


# ---- Configuração ----

def test_configuracao_e_lida_no_uso_e_nao_no_import(servidor, monkeypatch):
    falso = servidor(_ok(), _ok())
    wc.enviar_texto(DESTINO, "a")
    monkeypatch.setenv("WHATSAPP_GRAPH_VERSION", "v22.0")
    monkeypatch.setenv("WHATSAPP_PHONE_NUMBER_ID", "555")
    wc.enviar_texto(DESTINO, "b")

    assert str(falso.requisicoes[0].url) == URL_PADRAO
    assert str(falso.requisicoes[1].url) == "https://graph.facebook.com/v22.0/555/messages"


def test_timeout_padrao_15s_e_configuravel(servidor, monkeypatch):
    falso = servidor(_ok(), _ok(), _ok())
    wc.enviar_texto(DESTINO, "a")
    monkeypatch.setenv("WHATSAPP_TIMEOUT_SEGUNDOS", "7")
    wc.enviar_texto(DESTINO, "b")
    monkeypatch.setenv("WHATSAPP_TIMEOUT_SEGUNDOS", "abc")
    wc.enviar_texto(DESTINO, "c")

    assert [r.extensions["timeout"]["read"] for r in falso.requisicoes] == [15.0, 7.0, 15.0]


def test_validar_configuracao_cita_so_os_nomes_das_variaveis_ausentes(monkeypatch):
    monkeypatch.delenv("WHATSAPP_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("WHATSAPP_PHONE_NUMBER_ID", raising=False)
    with pytest.raises(RuntimeError) as erro:
        wc.validar_configuracao()
    assert "WHATSAPP_ACCESS_TOKEN" in str(erro.value) and "WHATSAPP_PHONE_NUMBER_ID" in str(erro.value)

    monkeypatch.setenv("WHATSAPP_ACCESS_TOKEN", TOKEN)
    with pytest.raises(RuntimeError) as erro:
        wc.validar_configuracao()
    assert "WHATSAPP_PHONE_NUMBER_ID" in str(erro.value)
    assert "WHATSAPP_ACCESS_TOKEN" not in str(erro.value) and TOKEN not in str(erro.value)

    monkeypatch.setenv("WHATSAPP_PHONE_NUMBER_ID", PHONE_NUMBER_ID)
    wc.validar_configuracao()  # não levanta


def test_envio_sem_configuracao_levanta_runtime_error(monkeypatch):
    monkeypatch.delenv("WHATSAPP_ACCESS_TOKEN", raising=False)
    with pytest.raises(RuntimeError, match="WHATSAPP_ACCESS_TOKEN"):
        wc.enviar_texto(DESTINO, "oi")


# ---- Corpo das requisições ----

def test_enviar_texto_corpo_exato_cabecalhos_e_wamid(servidor):
    falso = servidor(_ok())

    wamid = wc.enviar_texto("+55 (11) 91234-5678", TEXTO)

    assert wamid == WAMID
    requisicao = falso.requisicoes[0]
    assert requisicao.method == "POST" and str(requisicao.url) == URL_PADRAO
    assert requisicao.headers["Authorization"] == f"Bearer {TOKEN}"
    assert falso.corpo() == {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": "5511912345678",  # só dígitos
        "type": "text",
        "text": {"preview_url": False, "body": TEXTO},
    }


def test_enviar_template_com_parametros(servidor):
    falso = servidor(_ok())

    wamid = wc.enviar_template(DESTINO, "reengajamento", "pt_BR", ["Maria", "amanhã"])

    assert wamid == WAMID
    assert falso.corpo() == {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": DESTINO,
        "type": "template",
        "template": {
            "name": "reengajamento",
            "language": {"code": "pt_BR"},
            "components": [{"type": "body", "parameters": [
                {"type": "text", "text": "Maria"}, {"type": "text", "text": "amanhã"},
            ]}],
        },
    }


@pytest.mark.parametrize("parametros", [None, []])
def test_enviar_template_sem_parametros_omite_components(servidor, parametros):
    falso = servidor(_ok())

    wc.enviar_template(DESTINO, "aviso", "pt_BR", parametros)

    assert falso.corpo()["template"] == {"name": "aviso", "language": {"code": "pt_BR"}}


@pytest.mark.parametrize("resposta", [
    httpx.Response(200, json={"messages": []}),
    httpx.Response(200, json={"foo": "bar"}),
    httpx.Response(200, text="não é json"),
])
def test_resposta_de_sucesso_sem_wamid_vira_erro(servidor, resposta):
    servidor(resposta)
    with pytest.raises(WhatsAppAPIError) as erro:
        wc.enviar_texto(DESTINO, TEXTO)
    assert erro.value.status_http == 200 and erro.value.tipo == "RespostaInesperada"


# ---- Erros e repetições ----

def test_4xx_e_definitivo_e_nao_repete(servidor):
    falso = servidor(_erro_graph(400), _ok())

    with pytest.raises(WhatsAppAPIError) as erro:
        wc.enviar_texto(DESTINO, TEXTO)

    assert (erro.value.status_http, erro.value.codigo, erro.value.tipo) == (400, 131030, "OAuthException")
    assert len(falso.requisicoes) == 1 and falso.esperas == []


def test_5xx_repete_ate_2_vezes_com_esperas_de_1s_e_3s_e_depois_funciona(servidor):
    falso = servidor(_erro_graph(500, 1, "OAuthException"), _erro_graph(502), _ok())

    assert wc.enviar_texto(DESTINO, TEXTO) == WAMID
    assert len(falso.requisicoes) == 3
    assert falso.esperas == [1, 3]


def test_5xx_persistente_esgota_as_2_repeticoes(servidor):
    falso = servidor(_erro_graph(503), _erro_graph(503), _erro_graph(503), _ok())

    with pytest.raises(WhatsAppAPIError) as erro:
        wc.enviar_texto(DESTINO, TEXTO)

    assert erro.value.status_http == 503
    assert len(falso.requisicoes) == 3  # 1 chamada + 2 repetições
    assert falso.esperas == [1, 3]


@pytest.mark.parametrize("excecao", [httpx.ReadTimeout, httpx.ConnectTimeout, httpx.ConnectError])
def test_timeout_e_erro_de_conexao_repetem_e_depois_funcionam(servidor, excecao):
    falso = servidor(excecao, excecao, _ok())

    assert wc.enviar_texto(DESTINO, TEXTO) == WAMID
    assert len(falso.requisicoes) == 3 and falso.esperas == [1, 3]


def test_timeout_persistente_vira_erro_sem_status_http(servidor):
    falso = servidor(httpx.ReadTimeout, httpx.ReadTimeout, httpx.ReadTimeout, _ok())

    with pytest.raises(WhatsAppAPIError) as erro:
        wc.enviar_texto(DESTINO, TEXTO)

    assert erro.value.status_http is None and erro.value.tipo == "ReadTimeout"
    assert len(falso.requisicoes) == 3


def test_erro_e_logs_nao_contem_texto_token_nem_numero_completo(servidor, caplog):
    servidor(_erro_graph(500), _erro_graph(500), _erro_graph(500))
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(WhatsAppAPIError) as erro:
            wc.enviar_texto(DESTINO, TEXTO)
    servidor(_erro_graph(400))
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(WhatsAppAPIError) as erro_4xx:
            wc.enviar_template(DESTINO, "aviso", "pt_BR", [TEXTO])

    for excecao in (erro.value, erro_4xx.value):
        visivel = f"{excecao} {excecao!r} {excecao.args} {excecao.__cause__} {excecao.__context__}"
        for proibido in (TEXTO, "123.456.789-09", "CPF", DESTINO, "11912345678", TOKEN):
            assert proibido not in visivel
    log = caplog.text
    assert "Falha" in log or "falha" in log
    for proibido in (TEXTO, "123.456.789-09", DESTINO, "11912345678", TOKEN):
        assert proibido not in log
    assert "*********5678" in log  # telefone só mascarado


# ---- Janela de 24 horas ----

AGORA = datetime(2026, 11, 16, 12, 0, 0, tzinfo=timezone.utc)


def test_janela_aberta_com_23h59_e_fechada_com_24h01():
    assert wc.janela_aberta(AGORA - timedelta(hours=23, minutes=59), AGORA) is True
    assert wc.janela_aberta(AGORA - timedelta(hours=24, minutes=1), AGORA) is False


def test_janela_fecha_exatamente_em_24h():
    assert wc.janela_aberta(AGORA - timedelta(hours=24), AGORA) is False
    assert wc.janela_aberta(AGORA - timedelta(hours=24) + timedelta(seconds=1), AGORA) is True


def test_janela_fechada_sem_mensagem_anterior():
    assert wc.janela_aberta(None, AGORA) is False


def test_janela_trata_datetime_sem_fuso_como_utc():
    ultimo_naive = (AGORA - timedelta(hours=23, minutes=59)).replace(tzinfo=None)
    assert wc.janela_aberta(ultimo_naive, AGORA) is True
    assert wc.janela_aberta(ultimo_naive, AGORA.replace(tzinfo=None)) is True  # os dois sem fuso
    assert wc.janela_aberta((AGORA - timedelta(hours=24, minutes=1)).replace(tzinfo=None), AGORA) is False


def test_janela_converte_fusos_diferentes():
    brasilia = timezone(timedelta(hours=-3))
    ultimo = (AGORA - timedelta(hours=23, minutes=59)).astimezone(brasilia)
    assert wc.janela_aberta(ultimo, AGORA) is True
    assert wc.janela_aberta((AGORA - timedelta(hours=24, minutes=1)).astimezone(brasilia), AGORA) is False


# ---- Assinatura do webhook ----

APP_SECRET = "segredo-do-app-de-teste"
CORPO = json.dumps({"texto": "Olá, tudo bem? 👋 ação"}, ensure_ascii=False).encode("utf-8")


def _assinar(corpo: bytes, segredo: str = APP_SECRET) -> str:
    return "sha256=" + hmac.new(segredo.encode(), corpo, hashlib.sha256).hexdigest()


def test_assinatura_valida_inclusive_com_acento_e_emoji():
    assert wc.validar_assinatura(CORPO, _assinar(CORPO), APP_SECRET) is True
    assert wc.validar_assinatura(CORPO, _assinar(CORPO).upper().replace("SHA256=", "sha256="), APP_SECRET) is True


def test_assinatura_invalida_com_segredo_ou_corpo_diferentes():
    assert wc.validar_assinatura(CORPO, _assinar(CORPO, "outro-segredo"), APP_SECRET) is False
    assert wc.validar_assinatura(CORPO + b" ", _assinar(CORPO), APP_SECRET) is False


def test_assinatura_usa_os_bytes_brutos_e_nao_o_json_reserializado():
    reserializado = json.dumps(json.loads(CORPO)).encode("utf-8")  # escapa os acentos: outros bytes
    assert reserializado != CORPO
    assert wc.validar_assinatura(reserializado, _assinar(CORPO), APP_SECRET) is False


@pytest.mark.parametrize("cabecalho", [
    None, "", "sha256=", "sha256=abc", "sha256=" + "z" * 64, "sha256=" + "a" * 63, "sha256=" + "a" * 65,
    "SHA256=" + "a" * 64, "sha1=" + "a" * 40, "a" * 64, " sha256=" + "a" * 64, "sha256 =" + "a" * 64,
    "sha256=" + "a" * 64 + " ",
])
def test_assinatura_ausente_ou_malformada_devolve_false_sem_excecao(cabecalho):
    assert wc.validar_assinatura(CORPO, cabecalho, APP_SECRET) is False


def test_assinatura_com_segredo_vazio_ou_corpo_que_nao_e_bytes_devolve_false():
    assert wc.validar_assinatura(CORPO, _assinar(CORPO, ""), "") is False
    assert wc.validar_assinatura(CORPO.decode("utf-8"), _assinar(CORPO), APP_SECRET) is False  # type: ignore[arg-type]


# ---- extrair_eventos ----

def _payload(mensagens=None, statuses=None, phone_number_id=PHONE_NUMBER_ID, campo="messages"):
    valor = {"messaging_product": "whatsapp",
             "metadata": {"display_phone_number": "15551234567", "phone_number_id": phone_number_id}}
    if mensagens is not None:
        valor["contacts"] = [{"profile": {"name": "Maria"}, "wa_id": "5511987654321"}]
        valor["messages"] = mensagens
    if statuses is not None:
        valor["statuses"] = statuses
    return {"object": "whatsapp_business_account",
            "entry": [{"id": "WABA-1", "changes": [{"field": campo, "value": valor}]}]}


def test_extrai_mensagem_de_texto(config):
    payload = _payload(mensagens=[{
        "from": "5511987654321", "id": "wamid.AAA", "timestamp": "1700000000",
        "type": "text", "text": {"body": "Olá! Qual o horário? 👋"},
    }])

    mensagens, statuses = wc.extrair_eventos(payload)

    assert statuses == []
    assert mensagens == [{
        "wamid": "wamid.AAA", "contato": "5511987654321", "tipo": "text", "texto": "Olá! Qual o horário? 👋",
        "timestamp": 1700000000, "phone_number_id": PHONE_NUMBER_ID,
        "campos": ["from", "id", "text", "timestamp", "type"],  # só os NOMES dos campos recebidos
    }]
    assert isinstance(mensagens[0]["timestamp"], int)


def test_contato_vem_exatamente_como_chega_sem_normalizar_o_nono_digito(config):
    payload = _payload(mensagens=[
        {"from": "551187654321", "id": "wamid.1", "timestamp": "1", "type": "text", "text": {"body": "a"}},
        {"from": "5511987654321", "id": "wamid.2", "timestamp": "2", "type": "text", "text": {"body": "b"}},
    ])

    mensagens, _ = wc.extrair_eventos(payload)

    assert [m["contato"] for m in mensagens] == ["551187654321", "5511987654321"]


def test_audio_tem_texto_none(config):
    payload = _payload(mensagens=[{
        "from": "5511987654321", "id": "wamid.AUDIO", "timestamp": "1700000001",
        "type": "audio", "audio": {"id": "MEDIA-1", "mime_type": "audio/ogg; codecs=opus", "voice": True},
    }])

    mensagens, _ = wc.extrair_eventos(payload)

    assert len(mensagens) == 1
    assert mensagens[0]["tipo"] == "audio" and mensagens[0]["texto"] is None


def test_status_failed_com_erros(config):
    payload = _payload(statuses=[{
        "id": "wamid.ENVIADA", "status": "failed", "timestamp": "1700000002", "recipient_id": "5511987654321",
        "errors": [{"code": 131049, "title": "Message not delivered", "message": "texto longo",
                    "error_data": {"details": "detalhe"}}],
    }, {
        "id": "wamid.OUTRA", "status": "delivered", "timestamp": "1700000003", "recipient_id": "5511987654321",
    }])

    mensagens, statuses = wc.extrair_eventos(payload)

    assert mensagens == []
    assert statuses[0] == {
        "wamid": "wamid.ENVIADA", "status": "failed", "destinatario": "5511987654321",
        "erros": [{"code": 131049, "title": "Message not delivered"}],
        "timestamp": 1700000002, "phone_number_id": PHONE_NUMBER_ID,
    }
    assert statuses[1]["status"] == "delivered" and statuses[1]["erros"] == []


@pytest.mark.parametrize("payload", [
    {}, None, "texto", [], 42, {"entry": None}, {"entry": "x"}, {"entry": [None, 1, "x"]},
    {"entry": [{"changes": "x"}]}, {"entry": [{"changes": [{"field": "messages", "value": None}]}]},
    {"entry": [{"changes": [{"field": "messages", "value": {"messages": "x", "statuses": 5}}]}]},
    {"entry": [{"changes": [{"field": "messages", "value": {"messages": [None, 3, {"sem": "id"}]}}]}]},
    {"object": "whatsapp_business_account", "entry": []},
])
def test_payload_vazio_ou_malformado_devolve_listas_vazias(config, payload):
    assert wc.extrair_eventos(payload) == ([], [])


def test_mensagem_de_outro_phone_number_id_e_descartada(config):
    mensagem = {"from": "5511987654321", "id": "wamid.X", "timestamp": "1", "type": "text", "text": {"body": "oi"}}

    assert wc.extrair_eventos(_payload(mensagens=[mensagem], phone_number_id="999999"))[0] == []
    assert len(wc.extrair_eventos(_payload(mensagens=[mensagem]))[0]) == 1


def test_sem_phone_number_id_configurado_nenhuma_mensagem_e_aceita(monkeypatch):
    monkeypatch.delenv("WHATSAPP_PHONE_NUMBER_ID", raising=False)
    mensagem = {"from": "5511987654321", "id": "wamid.X", "timestamp": "1", "type": "text", "text": {"body": "oi"}}

    assert wc.extrair_eventos(_payload(mensagens=[mensagem]))[0] == []


def test_campos_que_nao_sao_messages_sao_ignorados(config):
    mensagem = {"from": "5511987654321", "id": "wamid.X", "timestamp": "1", "type": "text", "text": {"body": "oi"}}
    assert wc.extrair_eventos(_payload(mensagens=[mensagem], campo="message_template_status_update")) == ([], [])


# ---- ultima_mensagem_recebida_em ----

@pytest.fixture
def db(monkeypatch):
    monkeypatch.setattr(ch, "_redis_client", None)
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    sessao = sessionmaker(bind=engine)()
    yield sessao
    sessao.close()


def _gravar(db, contato, role, criado_em):
    db.add(MensagemConversa(contato=contato, role=role, conteudo="x", criado_em=criado_em))
    db.commit()


def test_ultima_mensagem_recebida_ignora_as_do_assistente(db):
    base = datetime(2026, 11, 16, 9, 0, 0)
    _gravar(db, DESTINO, "user", base)
    _gravar(db, DESTINO, "assistant", base + timedelta(hours=2))  # mais recente, mas é do assistente
    _gravar(db, DESTINO, "user", base + timedelta(hours=1))
    _gravar(db, DESTINO, "assistant", base + timedelta(hours=3))

    assert ch.ultima_mensagem_recebida_em(db, DESTINO) == base + timedelta(hours=1)


def test_ultima_mensagem_recebida_sem_mensagem_do_usuario_ou_de_outro_contato(db):
    _gravar(db, DESTINO, "assistant", datetime(2026, 11, 16, 9, 0, 0))
    _gravar(db, "5511900000000", "user", datetime(2026, 11, 16, 10, 0, 0))

    assert ch.ultima_mensagem_recebida_em(db, DESTINO) is None
    assert ch.ultima_mensagem_recebida_em(db, None) is None
    assert ch.ultima_mensagem_recebida_em(None, DESTINO) is None


def test_ultima_mensagem_recebida_com_empate_devolve_o_instante_comum(db):
    instante = datetime(2026, 11, 16, 9, 0, 0)
    _gravar(db, DESTINO, "user", instante)
    _gravar(db, DESTINO, "user", instante)

    assert ch.ultima_mensagem_recebida_em(db, DESTINO) == instante


def test_mensagem_gravada_por_salvar_turno_abre_a_janela(db):
    ch.salvar_turno(db, DESTINO, "user", "oi")  # grava criado_em em UTC; o banco devolve sem fuso

    ultima = ch.ultima_mensagem_recebida_em(db, DESTINO)

    assert ultima is not None and ultima.tzinfo is None
    assert wc.janela_aberta(ultima, datetime.now(timezone.utc)) is True
    assert wc.janela_aberta(ultima, datetime.now(timezone.utc) + timedelta(hours=24, minutes=1)) is False


# ---- .env.example ----

@pytest.mark.parametrize("sufixo", ["../.env.example", ".env.example", "clientes/_template/.env.example"])
def test_env_examples_documentam_as_variaveis_da_cloud_api_e_nao_trazem_as_da_evolution(sufixo):
    caminho = Path(__file__).resolve().parents[1] / sufixo
    linhas = caminho.read_text(encoding="utf-8").splitlines()

    for variavel in ("WHATSAPP_ACCESS_TOKEN=", "WHATSAPP_PHONE_NUMBER_ID=",
                     "WHATSAPP_GRAPH_VERSION=v25.0", "WHATSAPP_TIMEOUT_SEGUNDOS=15"):
        assert linhas.count(variavel) == 1, variavel
        assert linhas[linhas.index(variavel) - 1].startswith("#"), f"{variavel} sem comentário"
    assert not any("EVOLUTION" in l.upper() for l in linhas)


# ---- Motivo da assinatura inválida ----

def test_motivo_da_assinatura_em_uma_palavra():
    valida = _assinar(CORPO)
    assert wc.motivo_assinatura_invalida(CORPO, valida, APP_SECRET) is None
    for ausente in (None, ""):
        assert wc.motivo_assinatura_invalida(CORPO, ausente, APP_SECRET) == "ausente"
    for malformado in ("sha256=", "sha256=abc", "sha256=" + "z" * 64, "sha1=" + "a" * 40, "a" * 64, "SHA256=" + "a" * 64):
        assert wc.motivo_assinatura_invalida(CORPO, malformado, APP_SECRET) == "malformado", malformado
    assert wc.motivo_assinatura_invalida(CORPO, _assinar(CORPO, "outro-segredo"), APP_SECRET) == "divergente"
    assert wc.motivo_assinatura_invalida(CORPO + b" ", valida, APP_SECRET) == "divergente"
    assert wc.motivo_assinatura_invalida(CORPO, valida, "") == "divergente"


def test_validar_assinatura_continua_coerente_com_o_motivo():
    assert wc.validar_assinatura(CORPO, _assinar(CORPO), APP_SECRET) is True
    assert wc.validar_assinatura(CORPO, None, APP_SECRET) is False
    assert wc.validar_assinatura(CORPO, "sha256=zz", APP_SECRET) is False
    assert wc.validar_assinatura(CORPO, _assinar(CORPO, "outro"), APP_SECRET) is False


# ---- Mensagem sem "from" e statuses de outro número ----

def test_mensagem_sem_from_traz_contato_none_e_os_nomes_dos_campos(config):
    payload = _payload(mensagens=[{
        "from_user_id": "BR.13491208655302741918", "id": "wamid.SEMFROM", "timestamp": "1700000000",
        "type": "text", "text": {"body": "oi"},
    }])

    mensagens, _ = wc.extrair_eventos(payload)

    assert mensagens[0]["contato"] is None
    assert mensagens[0]["campos"] == ["from_user_id", "id", "text", "timestamp", "type"]
    assert "BR.13491208655302741918" not in str(mensagens[0]["campos"])  # só chaves, nunca valores


def test_status_de_outro_phone_number_id_e_descartado_como_as_mensagens(config):
    status = {"id": "wamid.ST", "status": "failed", "timestamp": "1", "recipient_id": "5511987654321",
              "errors": [{"code": 131049, "title": "x"}]}

    assert wc.extrair_eventos(_payload(statuses=[status], phone_number_id="999999")) == ([], [])
    mensagens, statuses = wc.extrair_eventos(_payload(statuses=[status]))
    assert mensagens == [] and [s["wamid"] for s in statuses] == ["wamid.ST"]


def test_sem_phone_number_id_configurado_nenhum_status_e_aceito(monkeypatch):
    monkeypatch.delenv("WHATSAPP_PHONE_NUMBER_ID", raising=False)
    status = {"id": "wamid.ST", "status": "delivered", "timestamp": "1", "recipient_id": "5511987654321"}

    assert wc.extrair_eventos(_payload(statuses=[status]))[1] == []
