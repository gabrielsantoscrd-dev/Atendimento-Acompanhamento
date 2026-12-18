"""
Travas de intenção por código (src/core/intencoes.py): pedido do cliente para falar com uma pessoa (P01...), promessa de
encaminhamento na resposta do modelo (E01...) e mudança de preferência do agendamento (M01). Princípio:
"ação prometida = ação executada".

OS CORPORA DESTE ARQUIVO FORAM ESCRITOS JUNTO COM OS PADRÕES: eles provam que os padrões fazem o que dizem nas frases
conhecidas e documentam os erros conhecidos; NÃO medem a precisão no tráfego real. As listas ERROS_CONHECIDOS dizem,
frase por frase, o que o corpus erra e qual padrão é o responsável.
"""

import logging
from datetime import datetime, timedelta, timezone

import pytest

import src.core.agent as agent
from src.config.business_config import (
    MENSAGEM_EMERGENCIA, MENSAGEM_PEDIDO_DE_PESSOA, MOTIVO_AGENDAMENTO, MOTIVO_ENCAMINHAMENTO_PROMETIDO,
    MOTIVO_PEDIDO_DE_PESSOA,
)
from src.core.intencoes import detectar_mudanca_de_preferencia, detectar_pedido_de_pessoa, detectar_promessa_da_resposta
from src.db.models import Atendimento, Contato, MensagemConversa
from src.tools import escalate
from tests.test_autorizacao_financeiro import _chamada
from tests.test_deduplicacao_agendamento import CLIENTE, DONO, OUTRO, alertas, db  # noqa: F401  (fixtures e constantes)
from tests.test_llm_resilience import gemini  # noqa: F401  (fixture: cliente Gemini falso)

# ---------------------------------------------------------------------------
# Corpus A: 40 mensagens de CLIENTES (20 pedem uma pessoa, 20 não). Escrito junto com os padrões.
# ---------------------------------------------------------------------------

PEDEM_UMA_PESSOA = [
    "quero falar com uma pessoa",
    "preciso falar com um atendente",
    "me passa para o dono",
    "pode me passar para o gerente?",
    "quero falar com um humano, por favor",
    "tem alguém aí?",
    "chama alguém da equipe pra mim",
    "quero falar com o responsável",
    "pode me transferir para um atendente?",
    "gostaria de conversar com uma pessoa de verdade",
    "preciso de um atendente humano",
    "quero um atendente",
    "tem algum atendente disponível?",
    "queria falar com a vendedora",
    "pode chamar o dono?",
    "Quero falar com ALGUÉM DA EQUIPE",
    "quero ser atendido por uma pessoa",
    "me passa pra um funcionário",
    "quero falar com um atendente de verdade",
    "pode me passar para o dono?",
]
NAO_PEDEM = [
    "o atendente foi muito educado ontem",
    "falei com o atendente ontem e ele disse que ligava",
    "sou pessoa física, posso comprar?",
    "preciso de nota para pessoa jurídica",
    "vou falar com minha esposa e te retorno",
    "preciso falar com meu marido antes de fechar",
    "quero falar com a minha mãe sobre isso",
    "vou conversar com um amigo e já volto",
    "quais os horários da equipe?",
    "quero saber sobre a equipe",
    "o dono é o João?",
    "quanto custa o serviço?",
    "quero marcar consulta de manhã",
    "na verdade pode ser à tarde",
    "não quero falar com uma pessoa, prefiro por aqui",
    "a vendedora me atendeu bem na loja",
    "tem alguém da minha família que possa ir junto?",
    "o atendimento de vocês é ótimo",
    "gosto de falar com gente que entende do assunto",
    "quem é o responsável pela empresa?",
]
# frase -> padrão responsável (nenhum erro conhecido no momento)
ERROS_CONHECIDOS_PEDIDO: dict[str, str] = {}

# ---------------------------------------------------------------------------
# Corpus B: 40 RESPOSTAS do modelo (20 prometem encaminhar/registrar, 20 não). Escrito junto com os padrões.
# ---------------------------------------------------------------------------

COM_PROMESSA = [
    "Vou te passar para um atendente agora mesmo.",
    "Já te passei para a nossa equipe, é só aguardar.",
    "Claro! Vou chamar alguém da equipe para te ajudar.",
    "Uma pessoa vai te responder em breve.",
    "A nossa equipe já foi avisada.",
    "Já avisei nossa equipe, tá?",
    "Já anotei sua preferência por tarde.",
    "Já atualizei aqui que você prefere à tarde.",
    "Já encaminhei seu pedido para o responsável.",
    "Eles te chamam ainda hoje.",
    "Vão entrar em contato com você amanhã.",
    "Vou passar seu caso para o gerente.",
    "Vou pedir para alguém da equipe te ligar.",
    "Nossa equipe vai entrar em contato para confirmar o horário.",
    "Uma pessoa da nossa equipe vai te chamar por aqui.",
    "Já registrei o seu pedido de agendamento.",
    "Vou te passar para uma pessoa que resolve isso.",
    "A equipe vai te responder assim que possível.",
    "Já passei sua solicitação para a equipe.",
    "Estou passando você para um atendente.",
]
SEM_PROMESSA = [
    "Posso ajudar em mais alguma coisa?",
    "Nossa equipe fica na rua das Flores, 120.",
    "A equipe é ótima e muito experiente.",
    "Nosso horário é de segunda a sexta, das 8h às 18h.",
    "A consulta custa R$ 150.",
    "Quer que eu passe para um atendente?",
    "Não consigo informar isso; se quiser, peça para falar com uma pessoa.",
    "Sua consulta ficou para amanhã às 9h.",
    "A equipe atende de segunda a sábado.",
    "Qual horário você prefere, manhã ou tarde?",
    "Posso passar você para um atendente?",
    "Sinto muito pelo transtorno. Pode me contar o que aconteceu?",
    "Anote o endereço: Rua das Flores, 120.",
    "Você já atualizou o cadastro no site?",
    "Temos horários livres na quinta.",
    "Uma pessoa pode fazer o agendamento pelo site também.",
    "A nossa equipe é formada por três dentistas.",
    "O responsável técnico é o Dr. João.",
    "Se precisar, é só avisar!",
    "Já temos esse produto em estoque.",
]
# frase -> padrão responsável. "Posso passar você para um atendente?" é uma PERGUNTA, mas contém "passar ... para um
# atendente" (E02): sem contexto de frase, o padrão não distingue oferta de promessa.
ERROS_CONHECIDOS_PROMESSA = {
    "Posso passar você para um atendente?": "E02",
}


# Frases que o modelo REAL (gemini-3.5-flash-lite) escreveu num teste e que o padrão da primeira versão não pegava
# ("passei o recado", "alguém te chama"). Ficam FORA dos 40 do corpus: foram incluídas depois, para ajustar os padrões.
RESPOSTAS_DO_MODELO_REAL_QUE_PROMETEM = [
    "beleza, anotei a troca para o período da tarde e passei o recado para a equipe. daqui a pouco alguém te chama para confirmar certinho",
    "Show! Uma pessoa da nossa equipe já vai te chamar aqui para finalizar os detalhes com você.",
    "já tô te transferindo pra um atendimento humano, rapidinho alguém te responde por aqui!",
    "tô por aqui sim! já tô te passando pra um atendente humano, rapidinho alguém te chama.",
    "posso sim, já tô passando o seu contato para a equipe responsável dar uma olhada.",
    "tem sim! tô chamando alguém da nossa equipe para te responder agora mesmo, só um minutinho.",
    "combinado, anotei aqui que agora você prefere à tarde. vou avisar a equipe para atualizar seu pedido, ok?",
    "Vou chamar o responsável por aqui para falar com você. Só um instante que já te atendem!",
    "Vou te encaminhar direto para a nossa equipe resolver isso para você, só um instante!",
]


def test_as_promessas_do_modelo_real_sao_detectadas():
    assert all(detectar_promessa_da_resposta(r) for r in RESPOSTAS_DO_MODELO_REAL_QUE_PROMETEM)
    assert detectar_promessa_da_resposta("O que te chama atenção no plano?") is None


def medir_pedidos() -> dict:
    """Erros do corpus A: falsos positivos (não pedem, mas disparou) e falsos negativos (pedem, mas não disparou)."""
    fp = {m: detectar_pedido_de_pessoa(m) for m in NAO_PEDEM if detectar_pedido_de_pessoa(m)}
    fn = {m: "-" for m in PEDEM_UMA_PESSOA if not detectar_pedido_de_pessoa(m)}
    return {"falsos_positivos": fp, "falsos_negativos": fn}


def medir_promessas() -> dict:
    fp = {m: detectar_promessa_da_resposta(m)[0] for m in SEM_PROMESSA if detectar_promessa_da_resposta(m)}
    fn = {m: "-" for m in COM_PROMESSA if not detectar_promessa_da_resposta(m)}
    return {"falsos_positivos": fp, "falsos_negativos": fn}


def test_os_corpora_tem_o_tamanho_prometido():
    assert (len(PEDEM_UMA_PESSOA), len(NAO_PEDEM), len(COM_PROMESSA), len(SEM_PROMESSA)) == (20, 20, 20, 20)


def test_corpus_de_mensagens_so_erra_o_que_esta_documentado():
    erros = medir_pedidos()
    assert erros["falsos_negativos"] == {} and erros["falsos_positivos"] == ERROS_CONHECIDOS_PEDIDO


def test_corpus_de_respostas_so_erra_o_que_esta_documentado():
    erros = medir_promessas()
    assert erros["falsos_negativos"] == {}
    assert erros["falsos_positivos"] == ERROS_CONHECIDOS_PROMESSA


# ---------------------------------------------------------------------------
# Detectores
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("texto, esperado", [
    ("quero falar com uma pessoa", "P01"),
    ("preciso de um humano", "P02"),
    ("tem alguém aí?", "P03"),
    ("atendimento humano, por favor", "P04"),
])
def test_identificadores_de_pedido_de_pessoa_sao_estaveis(texto, esperado):
    assert detectar_pedido_de_pessoa(texto) == esperado


@pytest.mark.parametrize("texto", [
    "Vou te passar para um atendente", "ja te passei", "Já avisei nossa equipe",
])
def test_a_promessa_de_encaminhamento_funciona_com_e_sem_acento(texto):
    assert detectar_promessa_da_resposta(texto)[1] == "encaminhamento"
    assert detectar_promessa_da_resposta(texto.replace("á", "a").replace("Já", "Ja"))[1] == "encaminhamento"


def test_ja_anotei_e_ja_atualizei_sao_do_tipo_registro():
    assert detectar_promessa_da_resposta("Já atualizei aqui que você prefere à tarde.") == ("E08", "registro")
    assert detectar_promessa_da_resposta("ja anotei") == ("E08", "registro")


@pytest.mark.parametrize("entrada", [None, 123, [], [{"type": "text"}], "", object()])
def test_os_detectores_nunca_levantam_excecao(entrada):
    assert detectar_pedido_de_pessoa(entrada) is None
    assert detectar_promessa_da_resposta(entrada) is None
    assert detectar_mudanca_de_preferencia(entrada) is None


def test_mensagem_em_lista_de_blocos_tambem_e_lida():
    assert detectar_pedido_de_pessoa(["oi", {"type": "text", "text": "quero falar com uma pessoa"}]) == "P01"


@pytest.mark.parametrize("texto, esperado", [
    ("na verdade pode ser à tarde", "M01"),
    ("prefiro sexta às 15h", "M01"),
    ("pode ser que eu falte amanhã", None),
    ("quero marcar consulta de manhã", None),
])
def test_mudanca_de_preferencia(texto, esperado):
    assert detectar_mudanca_de_preferencia(texto) == esperado


# ---------------------------------------------------------------------------
# 1. Pedido de pessoa pelo agente: sem IA, escalonamento pela mesma função, alerta, ficha e resposta fixa
# ---------------------------------------------------------------------------

@pytest.fixture
def sem_ia(gemini, monkeypatch):
    """O roteiro vazio e o roteador que explode provam que a IA NÃO foi chamada."""
    cliente = gemini(roteiro=[])

    def proibido(*a, **k):
        raise AssertionError("a IA não pode ser chamada")

    monkeypatch.setattr(agent, "classificar", proibido)
    return cliente


def _atendimentos(db):
    return db.query(Atendimento).order_by(Atendimento.id).all()


def test_pedido_de_pessoa_cria_atendimento_avisa_o_dono_e_responde_sem_chamar_a_ia(db, alertas, sem_ia):
    r = agent.processar_mensagem(db, "Quero falar com uma pessoa [agora]\n", canal="whatsapp", contato=CLIENTE)

    assert r == {"resposta": MENSAGEM_PEDIDO_DE_PESSOA, "modulo": "pedido_de_pessoa", "escalado": True}
    assert MENSAGEM_PEDIDO_DE_PESSOA == "Combinado! Já avisei nossa equipe. Uma pessoa vai te responder por aqui assim que possível."
    a, = _atendimentos(db)
    assert (a.motivo, a.contato, a.escalado_para_humano) == (MOTIVO_PEDIDO_DE_PESSOA, CLIENTE, True)
    assert MOTIVO_PEDIDO_DE_PESSOA == "pedido de pessoa"
    assert a.pergunta == "Quero falar com uma pessoa agora"  # sanitizada
    assert sem_ia.chamadas == [] and alertas == ["notificar_escalonamento"]


def test_o_pedido_de_pessoa_usa_a_mesma_funcao_da_ferramenta(db, monkeypatch, sem_ia):
    chamadas = []
    original = agent.escalar_para_humano_do_remetente
    monkeypatch.setattr(agent, "escalar_para_humano_do_remetente", lambda *a, **k: chamadas.append(a[1]) or original(*a, **k))

    agent.processar_mensagem(db, "quero falar com um atendente", contato=CLIENTE)

    assert [c["motivo"] for c in chamadas] == [MOTIVO_PEDIDO_DE_PESSOA]


def test_o_pedido_de_pessoa_atualiza_a_ficha_e_grava_o_historico(db, sem_ia):
    db.add(Contato(contato=CLIENTE, nome="Carlos", assunto="agendamento", situacao="agendamento_solicitado",
                   detalhe="consulta, de manhã", conversas=1, ultimo_contato_em=datetime.now(timezone.utc).replace(tzinfo=None)))
    db.commit()

    agent.processar_mensagem(db, "preciso falar com uma pessoa", contato=CLIENTE)

    f = db.query(Contato).one()
    assert (f.nome, f.situacao) == ("Carlos", "aguardando_pessoa")
    assert [m.role for m in db.query(MensagemConversa).order_by(MensagemConversa.id)] == ["user", "assistant"]


def test_o_pedido_de_pessoa_vale_antes_do_limite_de_taxa(db, monkeypatch, sem_ia):
    monkeypatch.setattr(agent, "LIMITE_MENSAGENS_POR_MINUTO", 0)  # o limite já estaria estourado

    r = agent.processar_mensagem(db, "quero falar com uma pessoa", contato=CLIENTE)

    assert r["modulo"] == "pedido_de_pessoa" and len(_atendimentos(db)) == 1


def test_a_emergencia_tem_prioridade_sobre_o_pedido_de_pessoa(db, sem_ia):
    r = agent.processar_mensagem(db, "estou com dor no peito, quero falar com uma pessoa", contato=CLIENTE)

    assert r["modulo"] == "emergencia" and r["resposta"] == MENSAGEM_EMERGENCIA
    assert [a.motivo for a in _atendimentos(db)] != [MOTIVO_PEDIDO_DE_PESSOA]


def test_o_pedido_de_pessoa_nao_vale_para_o_dono(db, gemini, monkeypatch, alertas):
    monkeypatch.setenv("OWNER_WHATSAPP_NUMBER", DONO)
    monkeypatch.setattr(agent, "classificar", lambda m, *_: "atendimento")
    gemini(roteiro=["Claro, o que você precisa?"])

    r = agent.processar_mensagem(db, "quero falar com uma pessoa", contato=DONO)

    assert r["modulo"] == "atendimento" and _atendimentos(db) == []


@pytest.mark.parametrize("mensagem", ["o atendente foi educado", "vou falar com minha esposa", "sou pessoa jurídica"])
def test_mensagens_que_nao_pedem_uma_pessoa_seguem_para_a_ia(db, gemini, monkeypatch, mensagem):
    monkeypatch.setattr(agent, "classificar", lambda m, *_: "atendimento")
    gemini(roteiro=["Entendi!"])

    r = agent.processar_mensagem(db, mensagem, contato=CLIENTE)

    assert r["modulo"] == "atendimento" and _atendimentos(db) == []


def test_repetir_o_pedido_na_mesma_hora_atualiza_o_mesmo_atendimento_e_ainda_responde(db, alertas, sem_ia):
    r1 = agent.processar_mensagem(db, "quero falar com uma pessoa", contato=CLIENTE)
    r2 = agent.processar_mensagem(db, "tem alguém aí?", contato=CLIENTE)

    assert r1["resposta"] == r2["resposta"] == MENSAGEM_PEDIDO_DE_PESSOA and r2["modulo"] == "pedido_de_pessoa"
    a, = _atendimentos(db)
    assert a.pergunta == "quero falar com uma pessoa | atualizado: tem alguém aí?"
    assert alertas == ["notificar_escalonamento"]  # só o primeiro pedido alertou o dono


def test_depois_de_uma_hora_o_pedido_de_pessoa_cria_um_novo_atendimento(db, alertas, sem_ia):
    agent.processar_mensagem(db, "quero falar com uma pessoa", contato=CLIENTE)
    for a in _atendimentos(db):
        a.criado_em = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=1, minutes=1)
    db.commit()

    agent.processar_mensagem(db, "quero falar com uma pessoa", contato=CLIENTE)

    assert len(_atendimentos(db)) == 2 and alertas == ["notificar_escalonamento"] * 2


def test_as_janelas_sao_constantes_nomeadas():
    assert escalate.JANELA_DE_DEDUPLICACAO_DO_PEDIDO_DE_PESSOA == timedelta(hours=1)
    assert escalate.JANELA_POR_MOTIVO[MOTIVO_PEDIDO_DE_PESSOA] == timedelta(hours=1)
    assert escalate.JANELA_POR_MOTIVO[MOTIVO_ENCAMINHAMENTO_PROMETIDO] == timedelta(hours=1)
    assert MOTIVO_PEDIDO_DE_PESSOA in escalate.MOTIVOS_DEDUPLICADOS


def test_o_pedido_de_pessoa_de_outro_contato_nao_e_deduplicado(db, sem_ia):
    agent.processar_mensagem(db, "quero falar com uma pessoa", contato=CLIENTE)
    agent.processar_mensagem(db, "quero falar com uma pessoa", contato=OUTRO)

    assert len(_atendimentos(db)) == 2


def test_se_o_registro_falhar_o_cliente_ainda_recebe_a_resposta_fixa(db, monkeypatch, sem_ia):
    def quebra(*a, **k):
        raise RuntimeError("banco fora")

    monkeypatch.setattr(agent, "escalar_para_humano_do_remetente", quebra)
    monkeypatch.setattr(agent, "notificar_falha_sistema", lambda *a, **k: None)

    r = agent.processar_mensagem(db, "quero falar com uma pessoa", contato=CLIENTE)

    assert r["resposta"] == MENSAGEM_PEDIDO_DE_PESSOA


# ---------------------------------------------------------------------------
# 2. Guarda de saída: a resposta promete, a ferramenta não foi chamada, o código executa
# ---------------------------------------------------------------------------

@pytest.fixture
def atendimento_falso(gemini, monkeypatch):
    monkeypatch.setattr(agent, "classificar", lambda m, *_: "atendimento")
    return gemini


def test_promessa_sem_ferramenta_gera_o_escalonamento_e_mantem_a_resposta(db, atendimento_falso, alertas):
    atendimento_falso(roteiro=["Vou te passar para um atendente agora mesmo."])

    r = agent.processar_mensagem(db, "estou muito insatisfeito com o resultado", contato=CLIENTE)

    assert r["resposta"] == "Vou te passar para um atendente agora mesmo." and r["escalado"] is True
    a, = _atendimentos(db)
    assert (a.motivo, a.contato, a.pergunta) == (MOTIVO_ENCAMINHAMENTO_PROMETIDO, CLIENTE, "estou muito insatisfeito com o resultado")
    assert MOTIVO_ENCAMINHAMENTO_PROMETIDO == "encaminhamento prometido pela IA"
    assert alertas[0] == "notificar_escalonamento"


def test_promessa_com_a_ferramenta_chamada_nao_duplica(db, atendimento_falso):
    atendimento_falso(roteiro=[
        _chamada("escalar_para_humano", {"motivo": "reclamação", "pergunta_original": "insatisfeito"}),
        "Vou te passar para um atendente agora mesmo.",
    ])

    agent.processar_mensagem(db, "estou muito insatisfeito", contato=CLIENTE)

    a, = _atendimentos(db)
    assert a.motivo == "reclamação"


def test_a_ferramenta_com_erro_nao_conta_como_executada(db, atendimento_falso):
    atendimento_falso(roteiro=[
        _chamada("escalar_para_humano", {"motivo": "reclamação", "pergunta_original": "x", "lead_id": 999}),
        "Já avisei nossa equipe.",
    ])

    agent.processar_mensagem(db, "estou muito insatisfeito", contato=CLIENTE)

    assert [a.motivo for a in _atendimentos(db)] == [MOTIVO_ENCAMINHAMENTO_PROMETIDO]  # a chamada do modelo não gravou nada


def test_ja_atualizei_sem_nenhuma_ferramenta_escala(db, atendimento_falso):
    atendimento_falso(roteiro=["Já atualizei aqui que você prefere à tarde."])

    agent.processar_mensagem(db, "pode ser qualquer horário depois do almoço", contato=CLIENTE)

    assert [a.motivo for a in _atendimentos(db)] == [MOTIVO_ENCAMINHAMENTO_PROMETIDO]


def test_ja_anotei_depois_de_registrar_o_lead_nao_escala(db, gemini, monkeypatch):
    monkeypatch.setattr(agent, "classificar", lambda m, *_: "vendas")
    gemini(roteiro=[
        _chamada("registrar_lead", {"nome": "Carlos", "contato": CLIENTE, "necessidade": "plano"}),
        "Já anotei seus dados, Carlos!",
    ])

    agent.processar_mensagem(db, "me chamo Carlos, quero o plano", contato=CLIENTE)

    assert _atendimentos(db) == []  # a ação prometida (registrar) foi executada pelo modelo


def test_o_dono_nao_e_afetado_pela_guarda(db, atendimento_falso, monkeypatch):
    monkeypatch.setenv("OWNER_WHATSAPP_NUMBER", DONO)
    atendimento_falso(roteiro=["Vou te passar para um atendente."])

    r = agent.processar_mensagem(db, "como estão as vendas?", contato=DONO)

    assert r["resposta"] == "Vou te passar para um atendente." and _atendimentos(db) == []


def test_resposta_sem_promessa_nao_gera_nada(db, atendimento_falso):
    atendimento_falso(roteiro=["Nossa equipe fica na rua das Flores, 120."])

    r = agent.processar_mensagem(db, "onde vocês ficam?", contato=CLIENTE)

    assert _atendimentos(db) == [] and r["escalado"] is False


def test_a_guarda_so_vale_para_atendimento_e_vendas(db, gemini, monkeypatch):
    monkeypatch.setattr(agent, "classificar", lambda m, *_: "financeiro")  # não é o dono: vira atendimento
    gemini(roteiro=["Vou te passar para um atendente."])

    agent.processar_mensagem(db, "quanto gastei?", contato=CLIENTE)

    assert len(_atendimentos(db)) == 1  # o contato não-dono caiu em atendimento, onde a guarda vale


def test_a_promessa_repetida_na_mesma_hora_atualiza_o_mesmo_atendimento(db, atendimento_falso, alertas):
    atendimento_falso(roteiro=["Vou te passar para um atendente.", "Já avisei nossa equipe."])

    agent.processar_mensagem(db, "primeira reclamação", contato=CLIENTE)
    agent.processar_mensagem(db, "segunda reclamação", contato=CLIENTE)

    a, = _atendimentos(db)
    assert a.pergunta == "primeira reclamação | atualizado: segunda reclamação"
    assert alertas.count("notificar_escalonamento") == 1


def test_a_guarda_nao_acrescenta_texto_que_ja_esta_na_pergunta(db, atendimento_falso):
    atendimento_falso(roteiro=["Vou te passar para um atendente.", "Vou te passar para um atendente."])

    agent.processar_mensagem(db, "mesma mensagem", contato=CLIENTE)
    agent.processar_mensagem(db, "mesma mensagem", contato=CLIENTE)

    assert _atendimentos(db)[0].pergunta == "mesma mensagem"


def test_a_guarda_usa_a_ultima_mensagem_do_cliente_sanitizada(db, atendimento_falso):
    atendimento_falso(roteiro=["Já avisei nossa equipe."])

    agent.processar_mensagem(db, "<b>cadê</b> meu [pedido]?\n", contato=CLIENTE)

    assert _atendimentos(db)[0].pergunta == "bcadê/b meu pedido?"


def test_o_log_traz_so_o_tipo_e_o_identificador_nunca_o_texto(db, atendimento_falso, caplog):
    atendimento_falso(roteiro=["Vou te passar para um atendente, Segredo Da Resposta.", ])
    caplog.set_level(logging.INFO)

    agent.processar_mensagem(db, "mensagem Secreta do cliente", contato=CLIENTE)
    agent.processar_mensagem(db, "quero falar com uma pessoa, texto Reservado", contato=OUTRO)

    log = caplog.text
    assert "padrão E01" in log and "padrão P01" in log and "encaminhamento" in log
    for texto in ("Secreta", "Segredo", "Reservado", CLIENTE, OUTRO):
        assert texto not in log


# ---------------------------------------------------------------------------
# 3. A atualização ACRESCENTA ao fim (agendamento e venda confirmada, janela de 24 h)
# ---------------------------------------------------------------------------

def _pedir(db, texto, motivo=MOTIVO_AGENDAMENTO):
    return escalate.escalar_para_humano_do_remetente(db, {"motivo": motivo, "pergunta_original": texto}, CLIENTE)


def test_a_atualizacao_acrescenta_e_preserva_o_inicio(db):
    _pedir(db, "consulta, de manhã")
    _pedir(db, "na verdade à tarde")
    _pedir(db, "e na quinta")

    assert _atendimentos(db)[0].pergunta == "consulta, de manhã | atualizado: na verdade à tarde | atualizado: e na quinta"


def test_a_atualizacao_trunca_em_500_e_preserva_o_inicio(db):
    _pedir(db, "inicio importante")
    _pedir(db, "y" * 400)
    _pedir(db, "z" * 400)

    pergunta = _atendimentos(db)[0].pergunta
    assert len(pergunta) == 500 and pergunta.startswith("inicio importante | atualizado: yyy")


def test_a_atualizacao_nao_acrescenta_o_que_ja_esta_contido(db):
    _pedir(db, "consulta, de manhã")
    _pedir(db, "de manhã")
    _pedir(db, "consulta, de manhã")

    assert _atendimentos(db)[0].pergunta == "consulta, de manhã"


def test_o_encaminhamento_feito_pelo_codigo_nao_apaga_o_agendamento_solicitado_da_ficha(db, atendimento_falso):
    db.add(Contato(contato=CLIENTE, nome="Carlos", assunto="agendamento", situacao="agendamento_solicitado",
                   detalhe="consulta, de manhã", conversas=1, ultimo_contato_em=datetime.now(timezone.utc).replace(tzinfo=None)))
    db.commit()
    _pedir(db, "consulta, de manhã")
    atendimento_falso(roteiro=["Uma pessoa vai te chamar para confirmar.", "Anotado, vou avisar a equipe para atualizar seu pedido."])

    agent.processar_mensagem(db, "obrigado, fico no aguardo", contato=CLIENTE)
    f = db.query(Contato).one()
    assert (f.assunto, f.situacao, f.detalhe) == ("agendamento", "agendamento_solicitado", "consulta, de manhã")
    assert MOTIVO_ENCAMINHAMENTO_PROMETIDO in [a.motivo for a in _atendimentos(db)]  # o aviso à equipe foi feito

    # a ficha continua com o agendamento pendente: a mudança de preferência seguinte atualiza o pedido por código
    agent.processar_mensagem(db, "na verdade pode ser à tarde", contato=CLIENTE)
    agendamento = [a for a in _atendimentos(db) if a.motivo == MOTIVO_AGENDAMENTO]
    assert agendamento[0].pergunta == "consulta, de manhã | atualizado: na verdade pode ser à tarde"


def test_o_pedido_de_pessoa_continua_trocando_a_situacao_da_ficha_para_aguardando_pessoa(db, sem_ia):
    db.add(Contato(contato=CLIENTE, assunto="agendamento", situacao="agendamento_solicitado", conversas=1,
                   ultimo_contato_em=datetime.now(timezone.utc).replace(tzinfo=None)))
    db.commit()

    agent.processar_mensagem(db, "quero falar com uma pessoa", contato=CLIENTE)

    assert db.query(Contato).one().situacao == "aguardando_pessoa"


# ---------------------------------------------------------------------------
# M01: o agendamento já solicitado tem o pedido atualizado por código mesmo sem a ferramenta
# ---------------------------------------------------------------------------

def test_mudanca_de_preferencia_sem_ferramenta_atualiza_o_pedido_existente(db, atendimento_falso, alertas):
    db.add(Contato(contato=CLIENTE, nome="Carlos", assunto="agendamento", situacao="agendamento_solicitado",
                   detalhe="consulta, de manhã", conversas=1, ultimo_contato_em=datetime.now(timezone.utc).replace(tzinfo=None)))
    db.commit()
    _pedir(db, "consulta, de manhã")
    atendimento_falso(roteiro=["Ok, anotado para a tarde."])

    agent.processar_mensagem(db, "na verdade pode ser à tarde", contato=CLIENTE)

    a, = _atendimentos(db)
    assert a.pergunta == "consulta, de manhã | atualizado: na verdade pode ser à tarde"
    assert db.query(Contato).one().detalhe == "na verdade pode ser à tarde"


def test_o_readme_documenta_o_principio_os_padroes_e_os_limites():
    from pathlib import Path

    readme = " ".join((Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8").split())
    for trecho in ("Ação prometida = ação executada", "padrões P01 a P04", "padrões E01 a E11", "M01",
                   "`pedido de pessoa`", "`encaminhamento prometido pela IA`", "1 hora", "palavras-chave", "português",
                   "sem o contexto da conversa", "foram escritos junto com os padrões e não medem a precisão no tráfego real"):
        assert trecho in readme, trecho
