"""
Posse do lead: as ferramentas que mexem em lead (atualizar_qualificacao_lead, escalar_para_humano com lead_id)
só agem sobre o lead do PRÓPRIO remetente. O remetente vem do handler (código), nunca de argumento do modelo.
"""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.db.models import Atendimento, Base, Lead
from src.modules.atendimento import handler as atendimento
from src.modules.vendas import qualification
from src.tools import crm, escalate
from tests.test_autorizacao_financeiro import _chamada
from tests.test_llm_resilience import gemini  # noqa: F401  (fixture: cliente Gemini falso)

CLIENTE = "5511987654321"  # o remetente
OUTRO = "5521955554444"  # outro cliente
ARGS_ATUALIZAR = {"score_qualificacao": 1.0, "status": "convertido"}


@pytest.fixture
def alertas(monkeypatch):
    chamadas = []
    monkeypatch.setattr("src.tools.escalate.notificar_escalonamento", lambda *a, **k: chamadas.append("alerta"))
    return chamadas


@pytest.fixture
def db(monkeypatch, alertas):
    monkeypatch.setattr("src.tools.conversation_history._redis_client", None)
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    sessao = sessionmaker(bind=engine)()
    yield sessao
    sessao.close()


def _lead(db, contato, status="qualificado", nome="Alguém"):
    registro = Lead(nome=nome, contato=contato, origem="whatsapp", status=status, score_qualificacao=0.5)
    db.add(registro)
    db.commit()
    return registro


# ---- O esquema das ferramentas não ganha campo de contato/remetente ----

def test_esquemas_das_ferramentas_nao_ganham_campo_de_contato():
    assert set(crm.TOOL_ATUALIZAR_QUALIFICACAO["input_schema"]["properties"]) == {"lead_id", "score_qualificacao", "status"}
    assert set(escalate.TOOL_ESCALAR["input_schema"]["properties"]) == {"motivo", "pergunta_original", "lead_id"}


# ---- atualizar_qualificacao_lead ----

def test_lead_do_proprio_remetente_e_atualizado(db):
    lead = _lead(db, CLIENTE)

    r = crm.atualizar_qualificacao_lead_do_remetente(db, {"lead_id": lead.id, **ARGS_ATUALIZAR}, CLIENTE)

    assert r == {"lead_id": lead.id, "status_atualizado": "convertido"}
    assert db.get(Lead, lead.id).status == "convertido"


@pytest.mark.parametrize("contato_do_lead, remetente", [
    ("551187654321", "5511987654321"),  # lead sem o nono dígito, remetente com ele
    ("5511987654321", "551187654321"),  # e o inverso
    ("+55 (11) 98765-4321", "5511987654321"),  # formatado
])
def test_o_nono_digito_e_a_formatacao_nao_impedem_a_posse(db, contato_do_lead, remetente):
    lead = _lead(db, contato_do_lead)

    r = crm.atualizar_qualificacao_lead_do_remetente(db, {"lead_id": lead.id, **ARGS_ATUALIZAR}, remetente)

    assert "erro" not in r and db.get(Lead, lead.id).status == "convertido"


def test_lead_de_outro_contato_e_recusado_e_nada_e_gravado(db):
    alheio = _lead(db, OUTRO)

    r = crm.atualizar_qualificacao_lead_do_remetente(db, {"lead_id": alheio.id, **ARGS_ATUALIZAR}, CLIENTE)

    assert r == {"erro": "lead não encontrado"}
    db.refresh(alheio)
    assert alheio.status == "qualificado" and alheio.score_qualificacao == 0.5


def test_lead_inexistente_e_lead_alheio_dao_o_mesmo_erro_sem_revelar_existencia(db):
    alheio = _lead(db, OUTRO)
    inexistente = crm.atualizar_qualificacao_lead_do_remetente(db, {"lead_id": 9999, **ARGS_ATUALIZAR}, CLIENTE)
    do_outro = crm.atualizar_qualificacao_lead_do_remetente(db, {"lead_id": alheio.id, **ARGS_ATUALIZAR}, CLIENTE)

    assert inexistente == do_outro == {"erro": "lead não encontrado"}


@pytest.mark.parametrize("remetente", [None, "", "texto"])
def test_sem_remetente_valido_nada_e_atualizado(db, remetente):
    lead = _lead(db, CLIENTE)

    r = crm.atualizar_qualificacao_lead_do_remetente(db, {"lead_id": lead.id, **ARGS_ATUALIZAR}, remetente)

    assert r == {"erro": "lead não encontrado"} and db.get(Lead, lead.id).status == "qualificado"


def test_lead_cujo_contato_nao_e_numero_nunca_e_do_remetente(db):
    por_email = _lead(db, "carlos@email.com")

    r = crm.atualizar_qualificacao_lead_do_remetente(db, {"lead_id": por_email.id, **ARGS_ATUALIZAR}, CLIENTE)

    assert r == {"erro": "lead não encontrado"} and db.get(Lead, por_email.id).status == "qualificado"


def test_argumento_do_modelo_nao_consegue_trocar_o_remetente(db):
    alheio = _lead(db, OUTRO)
    tentativa = {"lead_id": alheio.id, **ARGS_ATUALIZAR, "remetente": OUTRO, "contato": OUTRO, "contato_conversa": OUTRO}

    r = crm.atualizar_qualificacao_lead_do_remetente(db, tentativa, CLIENTE)

    assert r == {"erro": "lead não encontrado"} and db.get(Lead, alheio.id).status == "qualificado"


def test_status_invalido_continua_recusado_para_o_dono_do_lead(db):
    lead = _lead(db, CLIENTE)

    r = crm.atualizar_qualificacao_lead_do_remetente(db, {"lead_id": lead.id, "score_qualificacao": 1, "status": "ganho"}, CLIENTE)

    assert "status inválido" in r["erro"] and db.get(Lead, lead.id).status == "qualificado"


# ---- Pelo modelo falso, nos dois módulos ----

def test_modelo_falso_em_vendas_tenta_alterar_o_lead_de_outro_contato(db, gemini):
    alheio = _lead(db, OUTRO)
    gemini(roteiro=[_chamada("atualizar_qualificacao_lead", {"lead_id": alheio.id, **ARGS_ATUALIZAR}), "Ok."])

    qualification.processar_mensagem(db, "pode fechar, confirmo", contato=CLIENTE)

    db.refresh(alheio)
    assert alheio.status == "qualificado" and alheio.score_qualificacao == 0.5


def test_modelo_falso_em_vendas_atualiza_o_lead_do_proprio_contato(db, gemini):
    proprio = _lead(db, CLIENTE)
    gemini(roteiro=[_chamada("atualizar_qualificacao_lead", {"lead_id": proprio.id, **ARGS_ATUALIZAR}), "Ok."])

    qualification.processar_mensagem(db, "pode fechar, confirmo", contato=CLIENTE)

    assert db.get(Lead, proprio.id).status == "convertido"


def test_modelo_falso_em_vendas_nao_consegue_sem_contato_na_conversa(db, gemini):
    lead = _lead(db, CLIENTE)
    gemini(roteiro=[_chamada("atualizar_qualificacao_lead", {"lead_id": lead.id, **ARGS_ATUALIZAR}), "Ok."])

    qualification.processar_mensagem(db, "pode fechar, confirmo")  # sem contato: o remetente é desconhecido

    assert db.get(Lead, lead.id).status == "qualificado"


# ---- escalar_para_humano ----

def test_escalar_com_lead_de_outro_contato_e_recusado_sem_gravar_nem_alertar(db, alertas):
    alheio = _lead(db, OUTRO)

    r = escalate.escalar_para_humano_do_remetente(
        db, {"motivo": "venda", "pergunta_original": "x", "lead_id": alheio.id}, CLIENTE
    )

    assert r == {"erro": "lead não encontrado"}
    assert db.query(Atendimento).count() == 0 and alertas == []


def test_escalar_com_lead_do_proprio_contato_funciona_e_associa(db, alertas):
    proprio = _lead(db, CLIENTE)

    r = escalate.escalar_para_humano_do_remetente(
        db, {"motivo": "venda", "pergunta_original": "x", "lead_id": proprio.id}, CLIENTE
    )

    assert r["status"] == "escalado"
    assert db.query(Atendimento).one().lead_id == proprio.id and alertas == ["alerta"]


def test_escalar_sem_lead_id_continua_funcionando_para_qualquer_remetente(db, alertas):
    r = escalate.escalar_para_humano_do_remetente(db, {"motivo": "reclamação", "pergunta_original": "x"}, CLIENTE)

    assert r["status"] == "escalado" and db.query(Atendimento).one().lead_id is None


def test_escalar_com_lead_id_inexistente_ou_mal_tipado_e_recusado(db, alertas):
    for lead_id in (9999, "1", 1.5):
        r = escalate.escalar_para_humano_do_remetente(db, {"motivo": "m", "pergunta_original": "x", "lead_id": lead_id}, CLIENTE)
        assert r == {"erro": "lead não encontrado"}
    assert db.query(Atendimento).count() == 0 and alertas == []


@pytest.mark.parametrize("processar", [atendimento.processar_pergunta, qualification.processar_mensagem],
                         ids=["atendimento", "vendas"])
def test_modelo_falso_escalando_com_lead_de_outro_contato_e_recusado(db, gemini, alertas, processar):
    alheio = _lead(db, OUTRO)
    gemini(roteiro=[
        _chamada("escalar_para_humano", {"motivo": "venda", "pergunta_original": "x", "lead_id": alheio.id}),
        "Vou chamar alguém.",
    ])

    processar(db, "quero falar com uma pessoa", contato=CLIENTE)

    assert db.query(Atendimento).count() == 0 and alertas == []


@pytest.mark.parametrize("processar", [atendimento.processar_pergunta, qualification.processar_mensagem],
                         ids=["atendimento", "vendas"])
def test_modelo_falso_escalando_com_o_proprio_lead_funciona(db, gemini, alertas, processar):
    proprio = _lead(db, CLIENTE)
    gemini(roteiro=[
        _chamada("escalar_para_humano", {"motivo": "venda", "pergunta_original": "x", "lead_id": proprio.id}),
        "Vou chamar alguém.",
    ])

    processar(db, "quero falar com uma pessoa", contato=CLIENTE)

    assert db.query(Atendimento).one().lead_id == proprio.id


# ---- registrar_lead: não aceita lead_id, e o contato do modelo não aponta para o lead de outro cliente ----

def test_registrar_lead_nao_tem_lead_id_no_esquema():
    assert "lead_id" not in crm.TOOL_REGISTRAR_LEAD["input_schema"]["properties"]


def test_na_conversa_o_contato_informado_pelo_modelo_nao_atualiza_o_lead_de_outro_cliente(db):
    alheio = _lead(db, OUTRO, status="novo", nome="Original")

    r = crm.registrar_lead(db, {"nome": "Invasor", "contato": OUTRO, "necessidade": "x"}, contato_conversa=CLIENTE)

    assert r["lead_id"] != alheio.id and db.query(Lead).count() == 2
    db.refresh(alheio)
    assert alheio.nome == "Original"
    assert db.get(Lead, r["lead_id"]).contato == CLIENTE


def test_na_conversa_o_lead_proprio_com_nono_digito_diferente_e_reaproveitado(db):
    existente = _lead(db, "551187654321", status="novo")

    r = crm.registrar_lead(db, {"nome": "Carlos", "contato": "x", "necessidade": "y"}, contato_conversa="5511987654321")

    assert r["lead_id"] == existente.id and db.query(Lead).count() == 1
