"""
Follow-up de leads: desligado por padrão (FOLLOW_UP_ATIVO), só por template, contador só sobe com envio
bem-sucedido e status_envio só com o NOME do tipo da exceção.
"""

import logging
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import src.modules.marketing.follow_up as follow_up
from src.db.models import Base, Lead, LogDecisao
from src.integrations.whatsapp_cloud_client import WhatsAppAPIError

CONTATO = "5511987654321"


class Cloud:
    def __init__(self):
        self.templates: list[tuple] = []
        self.textos: list[tuple] = []
        self.falha: Exception | None = None

    def enviar_template(self, para, nome, idioma, parametros_corpo=None):
        if self.falha:
            raise self.falha
        self.templates.append((para, nome, idioma, parametros_corpo))
        return "wamid.FOLLOWUP"

    def enviar_texto(self, para, texto):
        self.textos.append((para, texto))
        return "wamid.NUNCA"


@pytest.fixture
def cloud(monkeypatch):
    falso = Cloud()
    monkeypatch.setattr(follow_up.cloud, "enviar_template", falso.enviar_template)
    monkeypatch.setattr(follow_up.cloud, "enviar_texto", falso.enviar_texto)
    return falso


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    sessao = sessionmaker(bind=engine)()
    yield sessao
    sessao.close()


@pytest.fixture
def lead(db):
    registro = Lead(
        nome="Maria Aparecida", contato=CONTATO, status="novo", follow_ups_enviados=0,
        ultimo_contato_em=datetime.now(timezone.utc) - timedelta(days=5),
    )
    db.add(registro)
    db.commit()
    return registro


@pytest.fixture
def ativo(monkeypatch):
    monkeypatch.setenv("FOLLOW_UP_ATIVO", "true")
    monkeypatch.setenv("WHATSAPP_TEMPLATE_FOLLOW_UP", "reengajamento_lead")
    monkeypatch.delenv("WHATSAPP_TEMPLATE_IDIOMA", raising=False)


# ---- Desativado (padrão) ----

@pytest.mark.parametrize("valor", [None, "false", "", "0", "sim"])
def test_desativado_nao_envia_nada_e_registra_um_info(db, lead, cloud, monkeypatch, caplog, valor):
    if valor is None:
        monkeypatch.delenv("FOLLOW_UP_ATIVO", raising=False)
    else:
        monkeypatch.setenv("FOLLOW_UP_ATIVO", valor)
    monkeypatch.setenv("WHATSAPP_TEMPLATE_FOLLOW_UP", "reengajamento_lead")

    with caplog.at_level(logging.DEBUG):
        resultados = follow_up.executar_followups(db)

    assert resultados == []
    assert cloud.templates == [] and cloud.textos == []
    avisos = [r for r in caplog.records if "Follow-up desativado" in r.getMessage()]
    assert len(avisos) == 1 and avisos[0].levelno == logging.INFO
    db.refresh(lead)
    assert lead.follow_ups_enviados == 0


# ---- Ativado sem template ----

def test_ativado_sem_template_nao_envia_e_registra_error_com_o_nome_da_variavel(db, lead, cloud, monkeypatch, caplog):
    monkeypatch.setenv("FOLLOW_UP_ATIVO", "true")
    monkeypatch.delenv("WHATSAPP_TEMPLATE_FOLLOW_UP", raising=False)

    with caplog.at_level(logging.DEBUG):
        resultados = follow_up.executar_followups(db)

    assert resultados == [] and cloud.templates == [] and cloud.textos == []
    erros = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert len(erros) == 1 and "WHATSAPP_TEMPLATE_FOLLOW_UP" in erros[0]
    db.refresh(lead)
    assert lead.follow_ups_enviados == 0


# ---- Ativado com template ----

def test_ativado_envia_so_por_template_e_incrementa_o_contador(db, lead, cloud, ativo):
    antes = lead.ultimo_contato_em

    [resultado] = follow_up.executar_followups(db)

    assert cloud.templates == [(CONTATO, "reengajamento_lead", "pt_BR", ["Maria"])]  # só o primeiro nome
    assert cloud.textos == []  # NUNCA texto livre
    assert resultado["status_envio"] == "enviado" and resultado["template"] == "reengajamento_lead"
    db.refresh(lead)
    assert lead.follow_ups_enviados == 1
    assert lead.ultimo_contato_em.replace(tzinfo=None) > antes.replace(tzinfo=None)


def test_com_falha_no_envio_o_contador_nao_sobe_e_o_status_so_traz_o_nome_do_tipo(db, lead, cloud, ativo):
    antes = lead.ultimo_contato_em
    cloud.falha = WhatsAppAPIError(400, 131030, "OAuthException")

    [resultado] = follow_up.executar_followups(db)

    assert resultado["status_envio"] == "falha: WhatsAppAPIError"
    db.refresh(lead)
    assert lead.follow_ups_enviados == 0 and lead.ultimo_contato_em == antes  # tenta de novo na próxima execução
    assert cloud.textos == []
    registro = db.query(LogDecisao).one()
    assert "WhatsAppAPIError" in registro.acao_tomada
    assert "131030" not in registro.acao_tomada and "OAuthException" not in registro.acao_tomada


def test_excecao_qualquer_grava_so_o_nome_do_tipo(db, lead, cloud, ativo):
    cloud.falha = RuntimeError(f"falha com {CONTATO} e a Maria")

    [resultado] = follow_up.executar_followups(db)

    assert resultado["status_envio"] == "falha: RuntimeError"
    assert CONTATO not in resultado["status_envio"] and "Maria" not in resultado["status_envio"]


def test_falha_em_um_lead_nao_impede_os_outros(db, lead, cloud, ativo, monkeypatch):
    outro = Lead(nome="Joana", contato="5511911112222", status="novo", follow_ups_enviados=0,
                 ultimo_contato_em=datetime.now(timezone.utc) - timedelta(days=6))
    db.add(outro)
    db.commit()
    cloud.falha = RuntimeError("falha só na primeira")
    original = cloud.enviar_template

    def uma_falha(*args, **kwargs):
        if cloud.falha:
            erro, cloud.falha = cloud.falha, None
            raise erro
        return original(*args, **kwargs)

    monkeypatch.setattr(follow_up.cloud, "enviar_template", uma_falha)

    resultados = follow_up.executar_followups(db)

    assert sorted(r["status_envio"] for r in resultados) == ["enviado", "falha: RuntimeError"]
    db.refresh(lead)
    db.refresh(outro)
    assert sorted([lead.follow_ups_enviados, outro.follow_ups_enviados]) == [0, 1]


def test_contato_que_nao_e_telefone_nao_recebe_nem_conta(db, cloud, ativo):
    lead_email = Lead(nome="Ana", contato="ana.b@email.com", status="novo", follow_ups_enviados=0,
                      ultimo_contato_em=datetime.now(timezone.utc) - timedelta(days=5))
    db.add(lead_email)
    db.commit()

    [resultado] = follow_up.executar_followups(db)

    assert resultado["status_envio"] == "sem telefone válido"
    assert cloud.templates == [] and cloud.textos == []
    db.refresh(lead_email)
    assert lead_email.follow_ups_enviados == 0


def test_simulacao_nao_envia_nem_incrementa(db, lead, cloud, ativo):
    [resultado] = follow_up.executar_followups(db, enviar_de_verdade=False)

    assert resultado["status_envio"] == "simulado (não enviado)"
    assert cloud.templates == [] and cloud.textos == []
    db.refresh(lead)
    assert lead.follow_ups_enviados == 0


def test_limite_de_follow_ups_por_lead_continua(db, lead, cloud, ativo):
    lead.follow_ups_enviados = follow_up.MAX_FOLLOW_UPS
    db.commit()

    assert follow_up.executar_followups(db) == []
    assert cloud.templates == []


def test_follow_up_nao_chama_a_ia(db, lead, cloud, ativo, monkeypatch):
    def proibido(*args, **kwargs):
        raise AssertionError("o follow-up por template não deve chamar a IA")

    monkeypatch.setattr(follow_up, "call_claude", proibido)

    [resultado] = follow_up.executar_followups(db)

    assert resultado["status_envio"] == "enviado"
