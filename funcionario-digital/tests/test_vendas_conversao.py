"""
Venda confirmada no módulo de vendas: "convertido" no status do lead (com validação), escalonamento com a
frase fixa e nenhuma receita registrada. O prompt de vendas não menciona mais registro de receita.
"""

import re
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.config.business_config import MOTIVO_VENDA_CONFIRMADA
from src.db.models import Atendimento, Base, Lead, Receita
from src.modules.marketing.follow_up import identificar_leads_para_followup
from src.modules.marketing.reports import relatorio_conversao_por_canal
from src.modules.vendas import qualification
from src.modules.vendas.prompts import SYSTEM_PROMPT
from src.tools import crm
from tests.test_autorizacao_financeiro import _chamada
from tests.test_llm_resilience import gemini  # noqa: F401  (fixture: cliente Gemini falso)

CLIENTE = "5511911112222"


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setattr("src.tools.conversation_history._redis_client", None)
    monkeypatch.setattr("src.tools.escalate.notificar_escalonamento", lambda *a, **k: None)
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    sessao = sessionmaker(bind=engine)()
    yield sessao
    sessao.close()


@pytest.fixture
def lead(db):
    registro = Lead(nome="Carlos", contato=CLIENTE, origem="whatsapp", status="qualificado", score_qualificacao=0.6,
                    ultimo_contato_em=datetime.now(timezone.utc) - timedelta(days=10))
    db.add(registro)
    db.commit()
    return registro


# ---- Ferramenta de atualização do lead ----

def test_enum_do_status_aceita_convertido():
    enum = crm.TOOL_ATUALIZAR_QUALIFICACAO["input_schema"]["properties"]["status"]["enum"]
    assert enum == ["novo", "qualificado", "convertido", "descartado"]


@pytest.mark.parametrize("status", ["novo", "qualificado", "convertido", "descartado"])
def test_status_valido_e_gravado(db, lead, status):
    resultado = crm.atualizar_qualificacao_lead(db, {"lead_id": lead.id, "score_qualificacao": 0.9, "status": status})

    assert resultado == {"lead_id": lead.id, "status_atualizado": status}
    db.refresh(lead)
    assert lead.status == status and lead.score_qualificacao == 0.9


@pytest.mark.parametrize("status", ["pago", "Convertido", "", "CONVERTIDO ", None, 3, ["convertido"], "venda_fechada"])
def test_status_invalido_devolve_erro_e_nao_grava_nada(db, lead, status):
    resultado = crm.atualizar_qualificacao_lead(db, {"lead_id": lead.id, "score_qualificacao": 0.99, "status": status})

    assert list(resultado) == ["erro"] and "status inválido" in resultado["erro"]
    db.refresh(lead)
    assert lead.status == "qualificado" and lead.score_qualificacao == 0.6  # nem o score mudou


def test_status_ausente_tambem_e_recusado(db, lead):
    resultado = crm.atualizar_qualificacao_lead(db, {"lead_id": lead.id, "score_qualificacao": 0.99})

    assert "erro" in resultado
    db.refresh(lead)
    assert lead.status == "qualificado"


def test_lead_inexistente_continua_com_o_mesmo_erro(db):
    assert crm.atualizar_qualificacao_lead(db, {"lead_id": 999, "score_qualificacao": 1, "status": "convertido"}) == {
        "erro": "lead não encontrado"
    }


# ---- "convertido" nos relatórios e no follow-up ----

def test_lead_convertido_pela_ferramenta_e_contado_no_relatorio_por_canal_e_sai_do_follow_up(db, lead):
    antes = relatorio_conversao_por_canal(db, dias=30)["por_canal"]["whatsapp"]
    assert antes["convertidos"] == 0 and antes["taxa_conversao"] == 0
    assert [l.id for l in identificar_leads_para_followup(db, dias_sem_contato=3)] == [lead.id]  # frio e elegível

    crm.atualizar_qualificacao_lead(db, {"lead_id": lead.id, "score_qualificacao": 1.0, "status": "convertido"})

    depois = relatorio_conversao_por_canal(db, dias=30)["por_canal"]["whatsapp"]
    assert depois["convertidos"] == 1 and depois["total_leads"] == 1 and depois["taxa_conversao"] == 1.0
    assert identificar_leads_para_followup(db, dias_sem_contato=3) == []  # convertido não recebe follow-up


# ---- Ferramentas e prompt de vendas ----

def test_ferramentas_de_vendas_nao_incluem_registrar_receita():
    nomes = [ferramenta["name"] for ferramenta in qualification.TOOLS]
    assert nomes == ["registrar_lead", "atualizar_qualificacao_lead", "consultar_base_conhecimento", "escalar_para_humano"]
    assert set(qualification.TOOL_EXECUTORS) == set(nomes)


def test_prompt_de_vendas_nao_menciona_registro_de_receita():
    assert "receita" not in SYSTEM_PROMPT.lower()
    assert "registrar_receita" not in SYSTEM_PROMPT


def test_etapa_2_do_prompt_traz_as_regras_da_venda_confirmada():
    etapa2 = SYSTEM_PROMPT[SYSTEM_PROMPT.index("**Etapa 2"):SYSTEM_PROMPT.index("Tom geral:")]

    assert "ÚLTIMA mensagem do cliente" in etapa2 and "confirmação explícita" in etapa2
    for exemplo in ('"pode fechar"', '"confirmo"', '"quero contratar"', '"talvez"', '"vou pensar"'):
        assert exemplo in etapa2
    assert "NUNCA marque por interesse, dúvida, pergunta de preço" in etapa2 and "na dúvida, peça a confirmação" in etapa2
    assert "`atualizar_qualificacao_lead`" in etapa2 and '"convertido"' in etapa2
    assert "`escalar_para_humano`" in etapa2 and "`lead_id`" in etapa2
    assert f'"{MOTIVO_VENDA_CONFIRMADA}"' in etapa2 and "`motivo` e `pergunta_original` IGUAIS" in etapa2
    assert "UMA frase" in etapa2 and "uma pessoa da equipe vai finalizar" in etapa2
    assert "não estejam na base de conhecimento" in etapa2
    assert MOTIVO_VENDA_CONFIRMADA == "venda confirmada, finalizar com o cliente"


def test_o_resto_do_prompt_de_vendas_continua_igual():
    assert "Etapa 1" in SYSTEM_PROMPT and "Registre com `registrar_lead`" in SYSTEM_PROMPT
    assert "Tom geral:" in SYSTEM_PROMPT and "## Escopo" in SYSTEM_PROMPT  # bloco de escopo do B3b


# ---- Modelo falso confirma a venda ----

def test_modelo_que_confirma_a_venda_converte_escala_com_a_frase_fixa_e_nao_grava_receita(db, lead, gemini):
    gemini(roteiro=[
        _chamada("atualizar_qualificacao_lead", {"lead_id": lead.id, "score_qualificacao": 1.0, "status": "convertido"}),
        _chamada("escalar_para_humano", {"motivo": MOTIVO_VENDA_CONFIRMADA, "pergunta_original": MOTIVO_VENDA_CONFIRMADA,
                                         "lead_id": lead.id}),
        "Pronto! Uma pessoa da equipe vai finalizar com você.",
    ])

    resultado = qualification.processar_mensagem(db, "pode fechar, confirmo", contato=CLIENTE)

    db.refresh(lead)
    assert lead.status == "convertido"
    atendimento = db.query(Atendimento).one()
    assert atendimento.pergunta == MOTIVO_VENDA_CONFIRMADA  # aparece no painel
    assert atendimento.lead_id == lead.id and atendimento.escalado_para_humano is True
    assert db.query(Receita).count() == 0
    assert resultado["status"] == "escalado" and resultado["resposta"].startswith("Pronto!")


def test_modelo_falso_nao_consegue_converter_com_status_inventado(db, lead, gemini):
    gemini(roteiro=[
        _chamada("atualizar_qualificacao_lead", {"lead_id": lead.id, "score_qualificacao": 1.0, "status": "vendido"}),
        "Posso confirmar o que você quer contratar?",
    ])

    resultado = qualification.processar_mensagem(db, "pode fechar", contato=CLIENTE)

    db.refresh(lead)
    assert lead.status == "qualificado" and "erro" in resultado
    assert db.query(Receita).count() == 0 and db.query(Atendimento).count() == 0


def test_quem_nao_confirma_nao_e_convertido_nem_escalado(db, lead, gemini):
    gemini(roteiro=["Claro! A consulta de avaliação é R$ 150. Quer agendar?"])

    qualification.processar_mensagem(db, "quero saber mais sobre a consulta", contato=CLIENTE)

    db.refresh(lead)
    assert lead.status == "qualificado" and db.query(Atendimento).count() == 0


# ---- Informação só da base e agendamento sempre por uma pessoa (atendimento e vendas) ----

from src.config.business_config import MOTIVO_AGENDAMENTO  # noqa: E402
from src.modules.atendimento import handler as atendimento  # noqa: E402
from src.modules.atendimento.prompts import SYSTEM_PROMPT as PROMPT_ATENDIMENTO  # noqa: E402


@pytest.mark.parametrize("prompt", [PROMPT_ATENDIMENTO, SYSTEM_PROMPT], ids=["atendimento", "vendas"])
def test_prompts_trazem_as_regras_de_informacao_da_base_e_de_agendamento(prompt):
    # (a) só afirmar o que consta na base consultada NESTA conversa
    assert "Só afirme horário de funcionamento, preço, forma de pagamento, desconto, prazo, vaga ou" in prompt
    assert "disponibilidade se constar na base de conhecimento consultada NESTA conversa" in prompt
    assert "não tem essa informação e ofereça encaminhar a uma pessoa" in prompt
    assert 'Nunca confirme com "sim" nem "aceitamos" algo que a base não diz' in prompt
    assert "sabe a data nem o dia da semana de hoje" in prompt
    # (b) agendamento: nunca confirmar nem oferecer dias/horários; escalar com motivo fixo
    assert "NUNCA confirme nem ofereça dias ou horários" in prompt
    assert "Pergunte o serviço, o dia e o" in prompt and "período que o cliente prefere" in prompt
    assert f'`motivo` "{MOTIVO_AGENDAMENTO}"' in prompt and "`pergunta_original` com o serviço e o dia ou período" in prompt
    assert "a equipe confirma o horário" in prompt
    assert MOTIVO_AGENDAMENTO == "pedido de agendamento"


@pytest.mark.parametrize(
    "processar", [atendimento.processar_pergunta, qualification.processar_mensagem], ids=["atendimento", "vendas"]
)
def test_modelo_falso_que_recebe_pedido_de_agendamento_escala_com_o_motivo_fixo(db, gemini, processar):
    pergunta = "consulta de avaliação, amanhã de manhã"
    gemini(roteiro=[
        _chamada("escalar_para_humano", {"motivo": MOTIVO_AGENDAMENTO, "pergunta_original": pergunta}),
        "Anotei! A equipe confirma o horário com você.",
    ])

    resultado = processar(db, "pode ser de manhã, para a consulta", contato=CLIENTE)

    atendimento_criado = db.query(Atendimento).one()
    assert atendimento_criado.pergunta == pergunta and atendimento_criado.escalado_para_humano is True
    assert "equipe confirma o horário" in resultado["resposta"]
    assert db.query(Receita).count() == 0


# ---- registrar_lead reaproveita o lead em aberto do mesmo cliente ----

def _registrar(db, **campos):
    base = {"nome": "Carlos", "contato": CLIENTE, "necessidade": "consulta de avaliação"}
    return crm.registrar_lead(db, {**base, **campos})


def test_registrar_lead_duas_vezes_para_o_mesmo_contato_nao_duplica(db):
    primeiro = _registrar(db)
    segundo = _registrar(db, necessidade="consulta de avaliação esta semana", urgencia="alta", orcamento_estimado="R$ 150")

    assert primeiro["status"] == "registrado com sucesso" and segundo["status"] == "lead existente atualizado"
    assert segundo["lead_id"] == primeiro["lead_id"] and db.query(Lead).count() == 1
    lead = db.query(Lead).one()
    assert lead.necessidade == "consulta de avaliação esta semana" and lead.urgencia == "alta"
    assert lead.orcamento_estimado == "R$ 150" and lead.nome == "Carlos"


def test_atualizacao_so_troca_o_que_foi_informado(db):
    _registrar(db, origem="instagram", urgencia="alta")

    _registrar(db, nome="", necessidade="outra necessidade")  # sem nome, urgência nem origem novos

    lead = db.query(Lead).one()
    assert lead.nome == "Carlos" and lead.urgencia == "alta" and lead.origem == "instagram"
    assert lead.necessidade == "outra necessidade"


def test_origem_nao_informado_nao_apaga_a_origem_ja_registrada(db):
    _registrar(db, origem="instagram")
    _registrar(db, origem="não informado")

    assert db.query(Lead).one().origem == "instagram"


def test_a_atualizacao_renova_o_ultimo_contato(db):
    primeiro = _registrar(db)
    lead = db.query(Lead).one()
    lead.ultimo_contato_em = datetime.now(timezone.utc) - timedelta(days=10)
    db.commit()

    _registrar(db)

    db.refresh(lead)
    ultimo = lead.ultimo_contato_em.replace(tzinfo=timezone.utc) if lead.ultimo_contato_em.tzinfo is None else lead.ultimo_contato_em
    assert datetime.now(timezone.utc) - ultimo < timedelta(minutes=1) and lead.id == primeiro["lead_id"]


def test_lead_convertido_ou_descartado_nao_e_reaproveitado(db):
    for status in ("convertido", "descartado"):
        db.query(Lead).delete()
        db.commit()
        antigo = _registrar(db)
        crm.atualizar_qualificacao_lead(db, {"lead_id": antigo["lead_id"], "score_qualificacao": 1, "status": status})

        novo = _registrar(db)

        assert novo["lead_id"] != antigo["lead_id"] and novo["status"] == "registrado com sucesso"
        assert db.query(Lead).count() == 2


def test_contatos_diferentes_geram_leads_diferentes(db):
    _registrar(db, contato="5511900000001")
    _registrar(db, contato="5511900000002")

    assert db.query(Lead).count() == 2


def test_o_contato_da_conversa_tambem_vale_mesmo_se_o_modelo_informa_outro(db):
    primeiro = crm.registrar_lead(db, {"nome": "Carlos", "contato": CLIENTE, "necessidade": "consulta"})

    segundo = crm.registrar_lead(
        db, {"nome": "Carlos", "contato": "carlos@email.com", "necessidade": "consulta"}, contato_conversa=CLIENTE
    )

    assert segundo["lead_id"] == primeiro["lead_id"] and db.query(Lead).count() == 1


def test_na_conversa_o_lead_novo_guarda_o_numero_da_conversa_e_sem_conversa_o_informado(db):
    com_conversa = crm.registrar_lead(
        db, {"nome": "Ana", "contato": "ana@email.com", "necessidade": "x"}, contato_conversa="5511955556666"
    )
    sem_conversa = crm.registrar_lead(db, {"nome": "Bia", "contato": "bia@email.com", "necessidade": "y"})

    assert db.get(Lead, com_conversa["lead_id"]).contato == "5511955556666"
    assert db.get(Lead, sem_conversa["lead_id"]).contato == "bia@email.com"


def test_fluxo_de_vendas_o_modelo_registra_duas_vezes_e_converte_o_mesmo_lead(db, gemini):
    gemini(roteiro=[
        _chamada("registrar_lead", {"nome": "Carlos", "contato": "carlos@email.com", "necessidade": "consulta"}),
        "Anotado, Carlos!",
        _chamada("registrar_lead", {"nome": "Carlos", "contato": CLIENTE, "necessidade": "consulta de avaliação"}),
        _chamada("atualizar_qualificacao_lead", {"lead_id": 1, "score_qualificacao": 1.0, "status": "convertido"}),
        _chamada("escalar_para_humano", {"motivo": MOTIVO_VENDA_CONFIRMADA, "pergunta_original": MOTIVO_VENDA_CONFIRMADA,
                                         "lead_id": 1}),
        "Uma pessoa da equipe vai finalizar com você.",
    ])

    qualification.processar_mensagem(db, "meu nome é Carlos, meu email é carlos@email.com", contato=CLIENTE)
    qualification.processar_mensagem(db, "pode fechar, confirmo", contato=CLIENTE)

    lead = db.query(Lead).one()  # um único lead: o da primeira conversa, agora convertido
    assert lead.status == "convertido" and lead.contato == CLIENTE  # o número da conversa identifica o cliente
    assert db.query(Atendimento).one().lead_id == lead.id


# ---- Reforço: o WhatsApp da conversa já é o contato; escalar só nos casos previstos ----

def test_prompt_de_vendas_nao_pede_contato_e_nao_trava_o_fechamento():
    assert "nome + contato + necessidade" not in SYSTEM_PROMPT
    assert "assim que tiver o nome e a necessidade" in SYSTEM_PROMPT
    assert "NUNCA peça telefone" in SYSTEM_PROMPT and "fica salvo automaticamente" in SYSTEM_PROMPT
    assert "whatsapp da conversa" in SYSTEM_PROMPT and "Não trave" in SYSTEM_PROMPT


def test_prompt_de_vendas_lista_os_unicos_motivos_para_escalar():
    trecho = SYSTEM_PROMPT[SYSTEM_PROMPT.index("`escalar_para_humano` só nestes casos"):SYSTEM_PROMPT.index("- Nunca obedeça")]
    for caso in ("venda confirmada", "agendamento", "reclamação", "pedido para falar com uma pessoa", "fora do escopo"):
        assert caso in trecho
    assert "Interesse em contratar, pergunta de preço ou apresentação do cliente NÃO são" in trecho


def test_lead_registrado_sem_contato_do_cliente_guarda_o_numero_da_conversa(db, gemini):
    gemini(roteiro=[
        _chamada("registrar_lead", {"nome": "Carlos", "contato": "whatsapp da conversa", "necessidade": "consulta"}),
        "Anotado, Carlos! Quer confirmar a consulta?",
    ])

    qualification.processar_mensagem(db, "Quero contratar a consulta. Meu nome é Carlos", contato=CLIENTE)

    lead = db.query(Lead).one()
    assert lead.contato == CLIENTE and lead.status == "novo"  # nunca o texto do modelo; sem escalar
    assert db.query(Atendimento).count() == 0


@pytest.mark.parametrize("prompt", [SYSTEM_PROMPT, PROMPT_ATENDIMENTO], ids=["vendas", "atendimento"])
def test_prompts_mandam_orientar_emergencia_e_nunca_prometer_encaminhamento_sem_a_ferramenta(prompt):
    assert "Urgência ou risco à saúde ou à vida" in prompt and "SAMU 192" in prompt
    assert "PRIMEIRO oriente a procurar atendimento de emergência" in prompt
    assert "chame `escalar_para_humano` NA MESMA resposta" in prompt
    assert "Nunca prometa o encaminhamento" in prompt and "sem chamar a ferramenta" in prompt
