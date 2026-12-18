"""
Alertas ao dono: deduplicação por (motivo, conversa), motivos fixos de emergência e crise, teto global de 20 por hora
(emergência e crise nunca são descartadas) e avisos de configuração. Nada do cliente vai no texto do alerta.
"""

import logging

import pytest

import src.tools.notifications as notificacoes
from src.logs.logger import identificador_conversa
from tests.test_alertas_dono import CLIENTE, DADOS_DE_CLIENTE, DONO, banco, cloud, dono  # noqa: F401  (fixtures)
from tests.test_webhook_auth import ambiente, banco_whatsapp, subir_app  # noqa: F401  (fixtures)

CLIENTE_B = "5521955554444"


@pytest.fixture
def relogio(monkeypatch):
    estado = {"agora": 1000.0}
    monkeypatch.setattr(notificacoes, "monotonic", lambda: estado["agora"])
    return estado


def _enviados(cloud):
    """Tudo o que foi enviado ao dono, como lista de motivos (texto livre ou parâmetro do template)."""
    return [t[1] for t in cloud.textos] + [t[3][0] for t in cloud.templates]


def _contato(i: int) -> str:
    return f"5511900{i:06d}"


# ---- (a) deduplicação por (motivo, conversa) ----

def test_dois_clientes_com_o_mesmo_motivo_em_10_minutos_geram_dois_alertas(banco, cloud, dono, relogio):
    notificacoes.notificar_escalonamento(contato=CLIENTE)
    relogio["agora"] += 60
    notificacoes.notificar_escalonamento(contato=CLIENTE_B)

    assert len(cloud.templates) == 2


def test_a_mesma_conversa_no_mesmo_motivo_gera_um_so_alerta_em_10_minutos(banco, cloud, dono, relogio, caplog):
    with caplog.at_level(logging.INFO):
        notificacoes.notificar_escalonamento(contato=CLIENTE)
        relogio["agora"] += 599
        notificacoes.notificar_escalonamento(contato=CLIENTE)
        relogio["agora"] += 2
        notificacoes.notificar_escalonamento(contato=CLIENTE)  # passaram mais de 10 minutos

    assert len(cloud.templates) == 2
    assert sum("Alerta idêntico descartado" in r.getMessage() for r in caplog.records) == 1


def test_a_chave_e_o_motivo_mais_o_identificador_curto_e_sem_conversa_so_o_motivo(banco, cloud, dono):
    notificacoes.notificar_escalonamento(contato=CLIENTE)
    notificacoes.notificar_falha_sistema()

    assert set(notificacoes._ultimo_envio_por_motivo) == {
        (notificacoes.MOTIVO_ESCALONAMENTO, identificador_conversa(CLIENTE)),
        (notificacoes.MOTIVO_FALHA, None),
    }


def test_alertas_sem_contato_continuam_chaveados_so_pelo_motivo(banco, cloud, dono):
    notificacoes.notificar_falha_sistema()
    notificacoes.notificar_falha_sistema()  # descartado: mesma chave (motivo, None)
    notificacoes.notificar_mensagens_com_erro()

    assert len(cloud.templates) == 2


def test_o_identificador_da_conversa_e_nenhum_dado_do_cliente_vao_no_texto_do_alerta(banco, cloud, dono):
    notificacoes.notificar_escalonamento("Meu CPF 123.456.789-09, sou a Maria", CLIENTE)
    notificacoes.notificar_emergencia(contato=CLIENTE_B)
    notificacoes.notificar_crise(contato=_contato(7))

    tudo = " ".join(_enviados(cloud)) + " " + " ".join(str(t) for t in cloud.templates)
    for proibido in DADOS_DE_CLIENTE + [identificador_conversa(c) for c in (CLIENTE, CLIENTE_B, _contato(7))] + [CLIENTE_B]:
        assert proibido not in tudo, proibido


# ---- (b) motivos fixos de emergência e crise ----

def test_motivos_fixos_de_emergencia_e_crise():
    assert notificacoes.MOTIVO_ALERTA_EMERGENCIA == "um cliente relatou uma possível emergência de saúde"
    assert notificacoes.MOTIVO_ALERTA_CRISE == "um cliente demonstrou sinais de crise emocional"
    assert notificacoes.MOTIVO_ALERTA_VARIOS == "há vários atendimentos aguardando"


def test_emergencia_e_crise_usam_o_formato_fixo_do_texto(banco, cloud, dono):
    from datetime import datetime, timedelta, timezone

    from tests.test_alertas_dono import _alerta, _dono_escreveu

    _dono_escreveu(banco, datetime.now(timezone.utc) - timedelta(hours=1))  # janela aberta: texto livre

    notificacoes.notificar_emergencia(contato=CLIENTE)
    notificacoes.notificar_crise(contato=CLIENTE)

    assert [t[1] for t in cloud.textos] == [_alerta(notificacoes.MOTIVO_ALERTA_EMERGENCIA), _alerta(notificacoes.MOTIVO_ALERTA_CRISE)]


def test_a_trava_de_emergencia_dispara_os_alertas_proprios(monkeypatch):
    import src.core.agent as agent
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from src.db.models import Base

    chamadas = []
    monkeypatch.setattr("src.tools.escalate.notificar_emergencia", lambda **k: chamadas.append(("emergencia", k)))
    monkeypatch.setattr("src.tools.escalate.notificar_crise", lambda **k: chamadas.append(("crise", k)))
    monkeypatch.setattr("src.tools.escalate.notificar_escalonamento", lambda **k: chamadas.append(("comum", k)))
    monkeypatch.setattr("src.tools.conversation_history._redis_client", None)
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()

    agent.processar_mensagem(db, "estou com dor no peito", contato=CLIENTE)
    agent.processar_mensagem(db, "quero me matar", contato=CLIENTE_B)

    assert chamadas == [("emergencia", {"contato": CLIENTE}), ("crise", {"contato": CLIENTE_B})]
    db.close()


# ---- (c) teto global de 20 alertas por hora ----

def test_o_teto_e_de_20_por_hora_e_o_vigesimo_primeiro_vira_um_unico_alerta_de_resumo(banco, cloud, dono, relogio):
    for i in range(20):
        notificacoes.notificar_escalonamento(contato=_contato(i))
    assert len(cloud.templates) == 20

    notificacoes.notificar_escalonamento(contato=_contato(21))  # excede: sai o resumo
    notificacoes.notificar_escalonamento(contato=_contato(22))  # descartado
    notificacoes.notificar_falha_sistema()  # descartado (motivo comum)

    enviados = _enviados(cloud)
    assert len(enviados) == 21 and enviados[-1] == notificacoes.MOTIVO_ALERTA_VARIOS
    assert enviados.count(notificacoes.MOTIVO_ALERTA_VARIOS) == 1


def test_emergencia_e_crise_nunca_sao_descartadas_pelo_teto_e_nao_contam_nele(banco, cloud, dono, relogio):
    for i in range(20):
        notificacoes.notificar_escalonamento(contato=_contato(i))
    notificacoes.notificar_escalonamento(contato=_contato(30))  # teto estourado, resumo enviado
    antes = len(_enviados(cloud))

    for i in range(40, 45):  # depois do teto, 5 emergências e 5 crises de conversas diferentes
        notificacoes.notificar_emergencia(contato=_contato(i))
        notificacoes.notificar_crise(contato=_contato(i))

    enviados = _enviados(cloud)
    assert len(enviados) == antes + 10
    assert enviados.count(notificacoes.MOTIVO_ALERTA_EMERGENCIA) == 5 and enviados.count(notificacoes.MOTIVO_ALERTA_CRISE) == 5


def test_emergencias_nao_consomem_o_teto_dos_alertas_comuns(banco, cloud, dono, relogio):
    for i in range(25):
        notificacoes.notificar_emergencia(contato=_contato(i))

    for i in range(100, 120):
        notificacoes.notificar_escalonamento(contato=_contato(i))

    enviados = _enviados(cloud)
    assert len(enviados) == 45 and notificacoes.MOTIVO_ALERTA_VARIOS not in enviados


def test_depois_de_uma_hora_o_teto_libera_e_um_novo_resumo_pode_sair(banco, cloud, dono, relogio):
    for i in range(22):
        notificacoes.notificar_escalonamento(contato=_contato(i))  # 20 comuns + 1 resumo + 1 descartado
    relogio["agora"] += 3601

    notificacoes.notificar_escalonamento(contato=_contato(50))

    assert _enviados(cloud)[-1] == notificacoes.MOTIVO_ESCALONAMENTO  # voltou a enviar o alerta comum


def test_o_resumo_sai_no_maximo_uma_vez_por_hora(banco, cloud, dono, relogio):
    for i in range(30):
        notificacoes.notificar_escalonamento(contato=_contato(i))
    relogio["agora"] += 1800  # meia hora depois, ainda dentro da janela do teto

    for i in range(60, 70):
        notificacoes.notificar_escalonamento(contato=_contato(i))

    assert _enviados(cloud).count(notificacoes.MOTIVO_ALERTA_VARIOS) == 1


def test_o_texto_do_resumo_segue_o_formato_fixo_sem_dados(banco, cloud, dono, relogio):
    for i in range(21):
        notificacoes.notificar_escalonamento(contato=_contato(i))

    assert "há vários atendimentos aguardando" in _enviados(cloud)[-1]
    assert not any(d in str(cloud.templates) for d in DADOS_DE_CLIENTE)


# ---- (d) alerta de emergência que não pode ser enviado ----

def test_emergencia_sem_janela_e_sem_template_registra_error_dizendo_que_nao_foi_enviada(banco, cloud, dono, monkeypatch, caplog):
    monkeypatch.delenv("WHATSAPP_TEMPLATE_ALERTA_DONO")

    with caplog.at_level(logging.ERROR):
        notificacoes.notificar_emergencia(contato=CLIENTE)

    erros = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert len(erros) == 1
    assert "Alerta de emergência não enviado" in erros[0] and "WHATSAPP_TEMPLATE_ALERTA_DONO" in erros[0]
    assert cloud.textos == [] and cloud.templates == []
    assert DONO not in caplog.text and CLIENTE not in caplog.text


def test_crise_sem_dono_configurado_registra_error_de_emergencia(banco, cloud, monkeypatch, caplog):
    monkeypatch.delenv("OWNER_WHATSAPP_NUMBER", raising=False)

    with caplog.at_level(logging.ERROR):
        notificacoes.notificar_crise(contato=CLIENTE)

    erros = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert len(erros) == 1 and "Alerta de emergência não enviado" in erros[0] and "OWNER_WHATSAPP_NUMBER" in erros[0]


def test_alerta_comum_mantem_a_mensagem_de_erro_de_antes(banco, cloud, dono, monkeypatch, caplog):
    monkeypatch.delenv("WHATSAPP_TEMPLATE_ALERTA_DONO")

    with caplog.at_level(logging.ERROR):
        notificacoes.notificar_escalonamento(contato=CLIENTE)

    erros = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert len(erros) == 1 and erros[0].startswith("Alerta ao dono não enviado") and "emergência" not in erros[0]


def test_a_subida_avisa_quando_o_template_de_alerta_falta(subir_app, ambiente, caplog):
    ambiente.delenv("WHATSAPP_TEMPLATE_ALERTA_DONO", raising=False)

    with caplog.at_level(logging.WARNING):
        with subir_app():
            pass

    avisos = [r for r in caplog.records if "WHATSAPP_TEMPLATE_ALERTA_DONO ausente" in r.getMessage()]
    assert len(avisos) == 1 and avisos[0].levelno == logging.WARNING
    assert "emergência" in avisos[0].getMessage()


def test_com_template_configurado_a_subida_nao_avisa(subir_app, ambiente, caplog):
    ambiente.setenv("WHATSAPP_TEMPLATE_ALERTA_DONO", "alerta_dono")

    with caplog.at_level(logging.WARNING):
        with subir_app():
            pass

    assert "WHATSAPP_TEMPLATE_ALERTA_DONO ausente" not in caplog.text


def test_a_subida_ja_avisava_quando_o_dono_falta(subir_app, ambiente, caplog):
    ambiente.delenv("OWNER_WHATSAPP_NUMBER", raising=False)

    with caplog.at_level(logging.WARNING):
        with subir_app():
            pass

    assert "OWNER_WHATSAPP_NUMBER ausente" in caplog.text
