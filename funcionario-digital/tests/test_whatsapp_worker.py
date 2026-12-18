"""
Trabalhador da caixa de entrada do WhatsApp: processamento em thread, envio fora do event loop,
falhas em fases separadas, recuperação na subida, mensagens que não são texto e janela de 24 h.
(O trabalhador roda de verdade; agente e envio são dublês.)
"""

import logging
import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import src.core.whatsapp_worker as trabalhador
from src.config.business_config import MENSAGEM_APENAS_TEXTO
from src.db.models import MensagemConversa, WhatsAppEvento
from src.integrations.whatsapp_cloud_client import WhatsAppAPIError
from src.tools.conversation_history import salvar_turno
from tests.test_webhook_auth import (  # noqa: F401  (fixtures e helpers)
    CONTATO, app_whatsapp, ambiente, banco_whatsapp, esperar, eventos, payload_texto, postar, subir_app,
)

pytestmark = pytest.mark.trabalhador_real

PERGUNTA = "Qual o horário de vocês?"
RESPOSTA = "Abrimos de segunda a sexta, das 9h às 18h."


def _aguardar(fabrica, wamid: str, status: str, timeout: float = 6.0) -> dict:
    return esperar(
        lambda: next((e for e in eventos(fabrica) if e["wamid"] == wamid and e["status"] == status), None), timeout
    )


def _semear(fabrica, wamid: str, **campos) -> None:
    db = fabrica()
    base = dict(
        wamid=wamid, contato=CONTATO, tipo="text", texto=PERGUNTA, status="pendente",
        enviado_em=datetime.now(timezone.utc), tentativas_processamento=0, tentativas_envio=0,
    )
    db.add(WhatsAppEvento(**{**base, **campos}))
    db.commit()
    db.close()


class Agente:
    """Dublê de processar_mensagem: registra as chamadas, grava o turno do usuário como o agente real."""

    def __init__(self):
        self.chamadas: list[dict] = []
        self.excecoes: list[Exception] = []  # levantadas, uma por chamada, antes de responder
        self.bloqueio: threading.Event | None = None  # se definido, a chamada espera até ser liberado
        self.grava_turno = True
        self.resposta = RESPOSTA

    def __call__(self, db, texto, canal="chat", contato=None):
        self.chamadas.append({"texto": texto, "canal": canal, "contato": contato, "thread": threading.get_ident()})
        if self.bloqueio is not None:
            self.bloqueio.wait(10)
        if self.excecoes:
            raise self.excecoes.pop(0)
        if self.grava_turno:
            salvar_turno(db, contato, "user", texto)
        return {"resposta": self.resposta, "modulo": "atendimento", "escalado": False}


class Envio:
    """Dublê de enviar_texto: registra as tentativas e falha conforme o roteiro."""

    def __init__(self):
        self.tentativas: list[tuple[str, str, int]] = []
        self.falhas: list[Exception] = []

    @property
    def enviadas(self):
        return [(p, t) for p, t, _ in self.tentativas]

    def __call__(self, para, texto):
        self.tentativas.append((para, texto, threading.get_ident()))
        if self.falhas:
            raise self.falhas.pop(0)
        return "wamid.RESPOSTA"


@pytest.fixture
def agente(monkeypatch):
    falso = Agente()
    monkeypatch.setattr(trabalhador, "processar_mensagem", falso)
    return falso


@pytest.fixture
def envio(monkeypatch):
    falso = Envio()
    monkeypatch.setattr("src.integrations.whatsapp_cloud_client.enviar_texto", falso)
    return falso


@pytest.fixture
def esperas(monkeypatch):
    """Substitui time.sleep SÓ no trabalhador (anota as esperas entre tentativas de envio)."""
    anotadas = []
    monkeypatch.setattr(trabalhador, "time", SimpleNamespace(sleep=anotadas.append))
    return anotadas


# ---- Fluxo normal ----

def test_fluxo_completo_conclui_e_anula_texto_e_resposta(app_whatsapp, agente, envio):
    assert postar(app_whatsapp, payload_texto(wamid="wamid.OK")).status_code == 200

    evento = _aguardar(app_whatsapp.fabrica, "wamid.OK", "concluido")

    assert [(c["texto"], c["canal"], c["contato"]) for c in agente.chamadas] == [(PERGUNTA, "whatsapp", CONTATO)]
    assert envio.enviadas == [(CONTATO, RESPOSTA)]
    assert evento["texto"] is None and evento["resposta"] is None  # dados pessoais não ficam na caixa
    assert evento["tentativas_processamento"] == 1 and evento["tentativas_envio"] == 1
    assert evento["erro_tipo"] is None


def test_duplicata_gera_uma_linha_e_uma_execucao_do_agente(app_whatsapp, agente, envio):
    postar(app_whatsapp, payload_texto(wamid="wamid.DUP"))
    postar(app_whatsapp, payload_texto(wamid="wamid.DUP"))
    _aguardar(app_whatsapp.fabrica, "wamid.DUP", "concluido")
    postar(app_whatsapp, payload_texto(wamid="wamid.DUP"))  # reenvio depois de concluído
    threading.Event().wait(0.4)

    assert len(eventos(app_whatsapp.fabrica)) == 1
    assert len(agente.chamadas) == 1 and len(envio.tentativas) == 1


def test_requisicao_responde_antes_do_agente_lento_terminar(app_whatsapp, agente, envio):
    agente.bloqueio = threading.Event()  # o agente "demora" até ser liberado

    r = postar(app_whatsapp, payload_texto(wamid="wamid.LENTO"))

    assert r.status_code == 200  # respondeu com o agente ainda bloqueado
    esperar(lambda: agente.chamadas)
    assert not agente.bloqueio.is_set()
    [evento] = eventos(app_whatsapp.fabrica)
    assert evento["status"] == "processando" and envio.tentativas == []
    agente.bloqueio.set()
    _aguardar(app_whatsapp.fabrica, "wamid.LENTO", "concluido")


def test_o_webhook_acorda_o_trabalhador_sem_esperar_a_varredura(monkeypatch, subir_app, agente, envio):
    monkeypatch.setattr(trabalhador, "VARREDURA_SEGUNDOS", 60)
    with subir_app() as client:
        postar(client, payload_texto(wamid="wamid.ACORDA"))
        _aguardar(client.fabrica, "wamid.ACORDA", "concluido", timeout=3)


def test_varredura_de_seguranca_encontra_eventos_gravados_sem_acordar(monkeypatch, subir_app, agente, envio):
    monkeypatch.setattr(trabalhador, "VARREDURA_SEGUNDOS", 0.1)
    with subir_app() as client:
        _semear(client.fabrica, "wamid.SEM-AVISO")  # gravado direto no banco: ninguém acordou o trabalhador
        _aguardar(client.fabrica, "wamid.SEM-AVISO", "concluido", timeout=4)


def test_agente_e_envio_rodam_fora_do_event_loop(monkeypatch, app_whatsapp, agente, envio):
    ids = {}
    acordar_original = trabalhador.acordar_trabalhador

    def acordar_espiao():
        ids["loop"] = threading.get_ident()  # o webhook roda no event loop
        acordar_original()

    monkeypatch.setattr("src.api.webhooks.acordar_trabalhador", acordar_espiao)

    postar(app_whatsapp, payload_texto(wamid="wamid.THREAD"))
    _aguardar(app_whatsapp.fabrica, "wamid.THREAD", "concluido")

    assert agente.chamadas[0]["thread"] != ids["loop"]
    assert envio.tentativas[0][2] != ids["loop"]
    assert agente.chamadas[0]["thread"] != threading.main_thread().ident


def test_eventos_sao_processados_por_enviado_em_e_depois_por_id(subir_app, agente, envio):
    base = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    from src.db import connection

    fabrica = connection.SessionLocal
    _semear(fabrica, "wamid.C", texto="terceiro", enviado_em=base + timedelta(minutes=2))
    _semear(fabrica, "wamid.A", texto="primeiro", enviado_em=base + timedelta(minutes=1))
    _semear(fabrica, "wamid.B", texto="segundo", enviado_em=base + timedelta(minutes=1))  # empata com A: id maior

    with subir_app() as client:
        _aguardar(client.fabrica, "wamid.C", "concluido")

    assert [c["texto"] for c in agente.chamadas] == ["primeiro", "segundo", "terceiro"]


# ---- Falhas no envio ----

def test_falha_no_envio_repete_sem_reexecutar_o_agente(app_whatsapp, agente, envio, esperas):
    envio.falhas = [RuntimeError("falha 1"), RuntimeError("falha 2")]

    postar(app_whatsapp, payload_texto(wamid="wamid.ENVIO"))
    evento = _aguardar(app_whatsapp.fabrica, "wamid.ENVIO", "concluido")

    assert len(agente.chamadas) == 1  # o agente NÃO é reexecutado (evita lançamentos e leads duplicados)
    assert len(envio.tentativas) == 3 and evento["tentativas_envio"] == 3
    assert esperas == [2, 5]  # espera crescente
    assert evento["texto"] is None and evento["resposta"] is None


def test_envio_esgotado_vira_erro_e_o_log_traz_so_o_tipo(app_whatsapp, agente, envio, esperas, caplog):
    segredo = f"falha ao enviar para {CONTATO}: {RESPOSTA} CPF 123.456.789-09"
    envio.falhas = [WhatsAppAPIError(500, 1, "OAuthException"), RuntimeError(segredo), RuntimeError(segredo)]

    with caplog.at_level(logging.DEBUG):
        postar(app_whatsapp, payload_texto(wamid="wamid.ESGOTA"))
        evento = _aguardar(app_whatsapp.fabrica, "wamid.ESGOTA", "erro")

    assert len(agente.chamadas) == 1 and len(envio.tentativas) == 3
    assert evento["erro_tipo"] == "RuntimeError" and evento["tentativas_envio"] == 3
    log = caplog.text
    assert "RuntimeError" in log and "wamid.ESGOTA" in log
    for proibido in (CONTATO, "11912345678", RESPOSTA, PERGUNTA, "123.456.789-09", segredo):
        assert proibido not in log


# ---- Falhas no processamento ----

def test_falha_no_processamento_tem_uma_nova_tentativa(app_whatsapp, agente, envio):
    agente.excecoes = [ValueError("quebrou 1")]

    postar(app_whatsapp, payload_texto(wamid="wamid.PROC"))
    evento = _aguardar(app_whatsapp.fabrica, "wamid.PROC", "concluido")

    assert len(agente.chamadas) == 2 and evento["tentativas_processamento"] == 2
    assert len(envio.tentativas) == 1 and evento["erro_tipo"] is None


def test_falha_persistente_no_processamento_vira_erro_sem_enviar(app_whatsapp, agente, envio, caplog):
    agente.excecoes = [ValueError(f"quebrou com {PERGUNTA}"), ValueError(f"quebrou com {PERGUNTA}")]

    with caplog.at_level(logging.DEBUG):
        postar(app_whatsapp, payload_texto(wamid="wamid.PROC2"))
        evento = _aguardar(app_whatsapp.fabrica, "wamid.PROC2", "erro")

    assert len(agente.chamadas) == 2 and evento["erro_tipo"] == "ValueError"
    assert envio.tentativas == [] and evento["resposta"] is None
    assert "ValueError" in caplog.text and "quebrou com" not in caplog.text and PERGUNTA not in caplog.text


def test_evento_que_ja_esgotou_as_tentativas_de_processamento_nao_chama_o_agente(subir_app, agente, envio):
    from src.db import connection

    _semear(connection.SessionLocal, "wamid.LOOP", tentativas_processamento=2)

    with subir_app() as client:
        evento = _aguardar(client.fabrica, "wamid.LOOP", "erro")

    assert evento["erro_tipo"] == "TentativasEsgotadas" and agente.chamadas == []


# ---- Recuperação na subida ----

def test_recuperacao_na_subida_de_processando_e_a_enviar(subir_app, agente, envio):
    from src.db import connection

    fabrica = connection.SessionLocal
    _semear(fabrica, "wamid.INTERROMPIDO", texto="pergunta interrompida", status="processando",
            tentativas_processamento=1)
    _semear(fabrica, "wamid.ENVIO-PENDENTE", contato="5511900000000", texto="pergunta já respondida",
            status="a_enviar", resposta="Resposta já pronta", tentativas_processamento=1, tentativas_envio=1)

    with subir_app() as client:
        interrompido = _aguardar(client.fabrica, "wamid.INTERROMPIDO", "concluido")
        pendente = _aguardar(client.fabrica, "wamid.ENVIO-PENDENTE", "concluido")

    # 'processando' voltou a 'pendente' e foi processado; 'a_enviar' continuou no envio, sem reexecutar o agente
    assert [c["texto"] for c in agente.chamadas] == ["pergunta interrompida"]
    assert interrompido["tentativas_processamento"] == 2
    assert ("5511900000000", "Resposta já pronta") in envio.enviadas
    assert pendente["tentativas_envio"] == 2 and pendente["tentativas_processamento"] == 1
    assert pendente["texto"] is None and pendente["resposta"] is None


def test_recuperar_eventos_devolve_a_quantidade_reiniciada(banco_whatsapp):
    _semear(banco_whatsapp, "wamid.R1", status="processando")
    _semear(banco_whatsapp, "wamid.R2", status="processando")
    _semear(banco_whatsapp, "wamid.R3", status="a_enviar", resposta="x")

    assert trabalhador.recuperar_eventos() == 2

    status = {e["wamid"]: e["status"] for e in eventos(banco_whatsapp)}
    assert status == {"wamid.R1": "pendente", "wamid.R2": "pendente", "wamid.R3": "a_enviar"}


# ---- Mensagem que não é texto ----

@pytest.mark.parametrize("tipo", ["audio", "image"])
def test_mensagem_que_nao_e_texto_responde_o_texto_fixo_sem_chamar_a_ia(app_whatsapp, agente, envio, tipo):
    postar(app_whatsapp, payload_texto(wamid=f"wamid.{tipo}", tipo=tipo))
    evento = _aguardar(app_whatsapp.fabrica, f"wamid.{tipo}", "concluido")

    assert agente.chamadas == []
    assert envio.enviadas == [(CONTATO, MENSAGEM_APENAS_TEXTO)]
    assert evento["texto"] is None and evento["resposta"] is None
    db = app_whatsapp.fabrica()
    try:
        turnos = [(m.role, m.conteudo) for m in db.query(MensagemConversa).order_by(MensagemConversa.id)]
    finally:
        db.close()
    assert turnos == [("user", f"[mensagem do tipo {tipo}]"), ("assistant", MENSAGEM_APENAS_TEXTO)]


def test_texto_fixo_esta_em_business_config_e_fala_de_mensagens_de_texto():
    assert "texto" in MENSAGEM_APENAS_TEXTO and "por enquanto" in MENSAGEM_APENAS_TEXTO.lower()


# ---- Janela de 24 horas ----

def test_janela_fechada_marca_erro_sem_enviar_texto_livre(subir_app, agente, envio):
    from src.db import connection

    agente.grava_turno = False  # o agente não gravou nenhum turno recente
    _semear(connection.SessionLocal, "wamid.ANTIGA", enviado_em=datetime.now(timezone.utc) - timedelta(days=2))

    with subir_app() as client:
        evento = _aguardar(client.fabrica, "wamid.ANTIGA", "erro")

    assert evento["erro_tipo"] == "JanelaFechada"
    assert envio.tentativas == []
    assert len(agente.chamadas) == 1  # a janela só é conferida antes do envio


def test_janela_aberta_quando_o_agente_gravou_o_turno_do_cliente(subir_app, agente, envio):
    from src.db import connection

    _semear(connection.SessionLocal, "wamid.ANTIGA2", enviado_em=datetime.now(timezone.utc) - timedelta(days=2))

    with subir_app() as client:
        _aguardar(client.fabrica, "wamid.ANTIGA2", "concluido")

    assert envio.enviadas == [(CONTATO, RESPOSTA)]


def test_mensagem_recente_abre_a_janela_mesmo_sem_turno_gravado(app_whatsapp, agente, envio):
    agente.grava_turno = False

    postar(app_whatsapp, payload_texto(wamid="wamid.RECENTE", timestamp=str(int(datetime.now(timezone.utc).timestamp()))))
    _aguardar(app_whatsapp.fabrica, "wamid.RECENTE", "concluido")

    assert envio.enviadas == [(CONTATO, RESPOSTA)]


# ---- Encerramento ----

def test_trabalhador_e_cancelado_no_encerramento(subir_app, agente, envio):
    with subir_app():
        assert trabalhador._evento_de_despertar is not None

    assert trabalhador._evento_de_despertar is None


# ---- Mensagem sem contato não vai ao agente ----

def test_mensagem_sem_contato_nao_vai_ao_agente_nem_ao_envio(app_whatsapp, agente, envio):
    payload = payload_texto(wamid="wamid.SEM-CONTATO")
    mensagem = payload["entry"][0]["changes"][0]["value"]["messages"][0]
    mensagem.pop("from")
    mensagem["from_user_id"] = "BR.13491208655302741918"

    assert postar(app_whatsapp, payload).status_code == 200
    postar(app_whatsapp, payload_texto(wamid="wamid.COM-CONTATO"))  # a válida depois dela segue normalmente
    _aguardar(app_whatsapp.fabrica, "wamid.COM-CONTATO", "concluido")

    assert [e["wamid"] for e in eventos(app_whatsapp.fabrica)] == ["wamid.COM-CONTATO"]
    assert len(agente.chamadas) == 1 and len(envio.tentativas) == 1


# ---- Alerta ao dono quando um evento termina em erro ----

@pytest.fixture(autouse=True)
def alertas(monkeypatch):
    """Dublê de notificar_mensagens_com_erro; zera os limites em memória do trabalhador entre os testes."""
    registro = SimpleNamespace(chamadas=[], threads=[])

    def alerta():
        registro.chamadas.append(1)
        registro.threads.append(threading.get_ident())

    monkeypatch.setattr(trabalhador, "notificar_mensagens_com_erro", alerta)
    monkeypatch.setattr(trabalhador, "_ultimo_alerta_de_erros", None)
    monkeypatch.setattr(trabalhador, "_ultima_limpeza", None)
    return registro


def _aguardar_alerta(alertas, quantidade: int = 1) -> None:
    """O trabalhador grava o status 'erro' ANTES de chamar o alerta (na mesma thread): esperar o status não basta."""
    esperar(lambda: len(alertas.chamadas) >= quantidade)


def test_processamento_esgotado_dispara_o_alerta_fora_do_event_loop(monkeypatch, app_whatsapp, agente, envio, alertas):
    ids = {}
    acordar_original = trabalhador.acordar_trabalhador

    def acordar_espiao():
        ids["loop"] = threading.get_ident()
        acordar_original()

    monkeypatch.setattr("src.api.webhooks.acordar_trabalhador", acordar_espiao)
    agente.excecoes = [ValueError("a"), ValueError("b")]

    postar(app_whatsapp, payload_texto(wamid="wamid.ALERTA1"))
    _aguardar(app_whatsapp.fabrica, "wamid.ALERTA1", "erro")
    _aguardar_alerta(alertas)

    assert len(alertas.chamadas) == 1
    assert alertas.threads[0] != ids["loop"]  # na thread do trabalhador, nunca no event loop


def test_envio_esgotado_dispara_o_alerta(app_whatsapp, agente, envio, esperas, alertas):
    envio.falhas = [RuntimeError("x")] * 3

    postar(app_whatsapp, payload_texto(wamid="wamid.ALERTA2"))
    _aguardar(app_whatsapp.fabrica, "wamid.ALERTA2", "erro")
    _aguardar_alerta(alertas)

    assert len(alertas.chamadas) == 1


def test_janela_fechada_dispara_o_alerta(subir_app, agente, envio, alertas):
    from src.db import connection

    agente.grava_turno = False
    _semear(connection.SessionLocal, "wamid.ALERTA3", enviado_em=datetime.now(timezone.utc) - timedelta(days=2))

    with subir_app() as client:
        evento = _aguardar(client.fabrica, "wamid.ALERTA3", "erro")
        _aguardar_alerta(alertas)

    assert evento["erro_tipo"] == "JanelaFechada" and len(alertas.chamadas) == 1


def test_evento_concluido_nao_dispara_alerta(app_whatsapp, agente, envio, alertas):
    postar(app_whatsapp, payload_texto(wamid="wamid.SEM-ALERTA"))
    _aguardar(app_whatsapp.fabrica, "wamid.SEM-ALERTA", "concluido")

    assert alertas.chamadas == []


def test_alerta_de_erros_no_maximo_1_vez_por_hora(monkeypatch, alertas):
    relogio = {"agora": 1000.0}
    monkeypatch.setattr(trabalhador, "monotonic", lambda: relogio["agora"])

    trabalhador._alertar_mensagens_com_erro()
    assert len(alertas.chamadas) == 1
    relogio["agora"] += 59 * 60
    trabalhador._alertar_mensagens_com_erro()
    trabalhador._alertar_mensagens_com_erro()
    assert len(alertas.chamadas) == 1  # dentro da hora: nenhum alerta novo
    relogio["agora"] += 2 * 60
    trabalhador._alertar_mensagens_com_erro()
    assert len(alertas.chamadas) == 2  # passou 1 hora desde o último


def test_varios_eventos_em_erro_na_mesma_hora_geram_um_so_alerta(app_whatsapp, agente, envio, esperas, alertas):
    agente.excecoes = [ValueError("a")] * 4  # dois eventos, duas execuções cada: ambos terminam em erro

    postar(app_whatsapp, payload_texto(wamid="wamid.E1", timestamp="1700000001"))
    postar(app_whatsapp, payload_texto(wamid="wamid.E2", timestamp="1700000002"))
    _aguardar(app_whatsapp.fabrica, "wamid.E1", "erro")
    _aguardar(app_whatsapp.fabrica, "wamid.E2", "erro")
    _aguardar_alerta(alertas)

    assert len(alertas.chamadas) == 1


# ---- Retenção da caixa ----

def _evento_com_idade(fabrica, wamid, status, dias, **campos):
    recebido = datetime.now(timezone.utc) - timedelta(days=dias)
    _semear(fabrica, wamid, status=status, recebido_em=recebido, texto="texto pessoal", resposta="resposta pessoal",
            **campos)


def _situacao(fabrica):
    return {e["wamid"]: e for e in eventos(fabrica)}


def _limpar(fabrica):
    db = fabrica()
    try:
        return trabalhador.limpar_caixa(db)
    finally:
        db.close()


def test_limpeza_com_os_padroes_7_e_14_dias(banco_whatsapp, monkeypatch):
    monkeypatch.delenv("WHATSAPP_RETENCAO_ERRO_DIAS", raising=False)
    monkeypatch.delenv("WHATSAPP_RETENCAO_CONCLUIDOS_DIAS", raising=False)
    for wamid, status, dias in [
        ("erro-6d", "erro", 6), ("erro-8d", "erro", 8), ("conc-13d", "concluido", 13), ("conc-15d", "concluido", 15),
        ("pend-30d", "pendente", 30), ("proc-30d", "processando", 30), ("env-30d", "a_enviar", 30),
    ]:
        _evento_com_idade(banco_whatsapp, wamid, status, dias)

    anulados, apagados = _limpar(banco_whatsapp)

    situacao = _situacao(banco_whatsapp)
    assert (anulados, apagados) == (1, 1)
    assert situacao["erro-6d"]["texto"] == "texto pessoal" and situacao["erro-6d"]["resposta"] == "resposta pessoal"
    assert situacao["erro-8d"]["texto"] is None and situacao["erro-8d"]["resposta"] is None
    assert situacao["erro-8d"]["status"] == "erro"  # a linha fica (deduplicação)
    assert "conc-13d" in situacao and "conc-15d" not in situacao
    for intocado in ("pend-30d", "proc-30d", "env-30d"):  # eventos em andamento nunca são mexidos
        assert situacao[intocado]["texto"] == "texto pessoal"


def test_prazos_configuraveis(banco_whatsapp, monkeypatch):
    monkeypatch.setenv("WHATSAPP_RETENCAO_ERRO_DIAS", "3")
    monkeypatch.setenv("WHATSAPP_RETENCAO_CONCLUIDOS_DIAS", "30")
    for wamid, status, dias in [("erro-2d", "erro", 2), ("erro-4d", "erro", 4), ("conc-29d", "concluido", 29),
                                ("conc-31d", "concluido", 31)]:
        _evento_com_idade(banco_whatsapp, wamid, status, dias)

    _limpar(banco_whatsapp)

    situacao = _situacao(banco_whatsapp)
    assert situacao["erro-2d"]["texto"] is not None and situacao["erro-4d"]["texto"] is None
    assert "conc-29d" in situacao and "conc-31d" not in situacao


@pytest.mark.parametrize("valor", ["1", "3", "7", "0", "-5"])
def test_concluido_nunca_e_apagado_com_menos_de_8_dias(banco_whatsapp, monkeypatch, caplog, valor):
    monkeypatch.setenv("WHATSAPP_RETENCAO_CONCLUIDOS_DIAS", valor)
    _evento_com_idade(banco_whatsapp, "conc-7d", "concluido", 7)
    _evento_com_idade(banco_whatsapp, "conc-9d", "concluido", 9)

    with caplog.at_level(logging.WARNING):
        _limpar(banco_whatsapp)

    situacao = _situacao(banco_whatsapp)
    assert "conc-7d" in situacao  # menos de 8 dias: nunca apagado
    assert "conc-9d" not in situacao  # o valor foi elevado a 8
    aviso = " ".join(r.getMessage() for r in caplog.records if r.levelno == logging.WARNING)
    assert "WHATSAPP_RETENCAO_CONCLUIDOS_DIAS" in aviso and "mínimo de 8" in aviso


def test_valor_invalido_volta_ao_padrao_com_aviso(banco_whatsapp, monkeypatch, caplog):
    monkeypatch.setenv("WHATSAPP_RETENCAO_CONCLUIDOS_DIAS", "abc")
    _evento_com_idade(banco_whatsapp, "conc-13d", "concluido", 13)
    _evento_com_idade(banco_whatsapp, "conc-15d", "concluido", 15)

    with caplog.at_level(logging.WARNING):
        _limpar(banco_whatsapp)

    assert set(_situacao(banco_whatsapp)) == {"conc-13d"}
    assert "WHATSAPP_RETENCAO_CONCLUIDOS_DIAS inválida" in caplog.text


def test_limpeza_roda_no_maximo_1_vez_a_cada_24_horas(monkeypatch):
    relogio = {"agora": 5000.0}
    chamadas = []
    monkeypatch.setattr(trabalhador, "monotonic", lambda: relogio["agora"])
    monkeypatch.setattr(trabalhador, "limpar_caixa", lambda db: chamadas.append(1) or (0, 0))
    monkeypatch.setattr(trabalhador.connection, "SessionLocal", lambda: SimpleNamespace(close=lambda: None))

    trabalhador._limpar_se_devido()
    relogio["agora"] += 23 * 3600
    trabalhador._limpar_se_devido()
    assert len(chamadas) == 1
    relogio["agora"] += 2 * 3600
    trabalhador._limpar_se_devido()
    assert len(chamadas) == 2


def test_o_trabalhador_executa_a_limpeza(subir_app, agente, envio):
    from src.db import connection

    _evento_com_idade(connection.SessionLocal, "conc-antigo", "concluido", 20)

    with subir_app() as client:
        esperar(lambda: "conc-antigo" not in _situacao(client.fabrica))
