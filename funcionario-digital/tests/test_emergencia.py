"""Trava de emergência de saúde: detectada no código (sem IA), escala, avisa o dono e responde com a mensagem fixa."""

import pytest

import src.core.agent as agent
from src.config.business_config import MENSAGEM_CRISE, MENSAGEM_EMERGENCIA, MOTIVO_CRISE, MOTIVO_EMERGENCIA
from src.core.emergencia import analisar_emergencia, e_emergencia, tipo_de_emergencia
from src.db.models import Atendimento, MensagemConversa
from tests.test_alertas_dono import banco, cloud, dono  # noqa: F401  (fixtures: banco, dublê da Meta e dono)
from tests.test_autorizacao_financeiro import CLIENTE, DONO, db  # noqa: F401  (fixture e constantes)


@pytest.mark.parametrize("mensagem", [
    "Tô com dor no peito e falta de ar",
    "estou com dor forte no peito",
    "Dor muito forte no peito desde ontem",
    "sinto um aperto no peito",
    "não consigo respirar direito",
    "to sem ar",
    "meu pai desmaiou agora",
    "DESMAIEI no trabalho",
    "ela está sangrando muito",
    "sangramento intenso depois do procedimento",
    "acho que é um infarto",
    "suspeita de AVC",
    "ele teve uma convulsão",
    "meu filho está engasgado",
    "tenho dificuldade pra respirar",
    ["tô com", {"type": "text", "text": "falta de ar"}],
])
def test_detecta_sinais_claros_de_emergencia(mensagem):
    assert e_emergencia(mensagem) is True


@pytest.mark.parametrize("mensagem", [
    "Quanto custa a consulta cardiológica?",
    "Qual o preparo do exame de sangue?",
    "Vocês fazem eletrocardiograma?",
    "Quero agendar uma consulta com dermatologista",
    "Preciso de um atestado médico",
    "Tem estacionamento? Vou de carro, o trânsito é horrível",
    "Quero reclamar do atendimento",
    "Recebi R$ 350,00 de uma consulta",
    "",
    None,
    "vou passar aí no peito do pé... ops, no sábado",
])
def test_nao_dispara_em_mensagens_comuns(mensagem):
    assert e_emergencia(mensagem) is False


@pytest.fixture
def alertas(monkeypatch):
    chamadas = []
    monkeypatch.setattr("src.tools.escalate.notificar_escalonamento", lambda *a, **k: chamadas.append("escalonamento"))
    monkeypatch.setattr("src.tools.escalate.notificar_emergencia", lambda *a, **k: chamadas.append("emergencia"))
    monkeypatch.setattr("src.tools.escalate.notificar_crise", lambda *a, **k: chamadas.append("crise"))
    monkeypatch.setattr(agent, "notificar_escalonamento", lambda *a, **k: chamadas.append("escalonamento-agente"))
    monkeypatch.setattr(agent, "notificar_falha_sistema", lambda *a, **k: chamadas.append("falha"))
    return chamadas


@pytest.fixture
def sem_ia(monkeypatch):
    """Qualquer uso do roteador ou dos módulos (ou seja, da IA) derruba o teste."""
    def proibido(*a, **k):
        raise AssertionError("a IA não pode ser chamada numa emergência")

    monkeypatch.setattr(agent, "classificar", proibido)


def test_emergencia_escala_avisa_o_dono_uma_vez_e_responde_a_mensagem_fixa_sem_chamar_a_ia(db, alertas, sem_ia):
    r = agent.processar_mensagem(db, "Tô com dor no peito e falta de ar", canal="whatsapp", contato=CLIENTE)

    assert r == {"resposta": MENSAGEM_EMERGENCIA, "modulo": "emergencia", "escalado": True}
    atendimento = db.query(Atendimento).one()
    assert atendimento.escalado_para_humano is True and "dor no peito" in atendimento.pergunta
    assert alertas == ["emergencia"]  # um único alerta ao dono, o da emergência
    assert "SAMU (192)" in MENSAGEM_EMERGENCIA and "pronto-socorro" in MENSAGEM_EMERGENCIA
    assert MOTIVO_EMERGENCIA


def test_emergencia_grava_o_turno_no_historico(db, alertas, sem_ia):
    agent.processar_mensagem(db, "meu pai desmaiou", canal="whatsapp", contato=CLIENTE)

    turnos = db.query(MensagemConversa).filter(MensagemConversa.contato == CLIENTE).order_by(MensagemConversa.id).all()
    assert [(t.role, t.conteudo) for t in turnos] == [("user", "meu pai desmaiou"), ("assistant", MENSAGEM_EMERGENCIA)]


def test_emergencia_ignora_o_limite_de_mensagens_por_minuto(db, alertas, sem_ia, monkeypatch):
    monkeypatch.setattr(agent, "LIMITE_MENSAGENS_POR_MINUTO", 0)  # todo contato estaria no limite

    r = agent.processar_mensagem(db, "falta de ar", contato=CLIENTE)

    assert r["modulo"] == "emergencia" and db.query(Atendimento).count() == 1


@pytest.mark.parametrize("contato", [DONO, None])
def test_emergencia_vale_para_o_dono_e_para_chamada_sem_contato(db, alertas, sem_ia, contato):
    r = agent.processar_mensagem(db, "estou com dor no peito", contato=contato)

    assert r["modulo"] == "emergencia" and db.query(Atendimento).count() == 1


def test_se_o_registro_falhar_o_cliente_ainda_recebe_a_orientacao_e_o_dono_e_avisado(db, alertas, sem_ia, monkeypatch):
    def quebrado(*a, **k):
        raise RuntimeError("banco fora")

    monkeypatch.setattr(agent, "escalar_para_humano", quebrado)

    r = agent.processar_mensagem(db, "falta de ar", contato=CLIENTE)

    assert r["resposta"] == MENSAGEM_EMERGENCIA and r["escalado"] is True
    assert alertas == ["falha"]


def test_mensagem_comum_segue_o_fluxo_normal_pelo_roteador(db, alertas, monkeypatch):
    chamadas = []
    monkeypatch.setattr(agent, "classificar", lambda m, *_: chamadas.append(m) or "atendimento")
    monkeypatch.setattr(agent.atendimento_handler, "processar_pergunta",
                        lambda db, m, canal="chat", contato=None: {"resposta": "ok"})

    r = agent.processar_mensagem(db, "Qual o horário de vocês?", contato=CLIENTE)

    assert chamadas == ["Qual o horário de vocês?"] and r["modulo"] == "atendimento"
    assert db.query(Atendimento).count() == 0 and alertas == []


def test_readme_documenta_a_trava_de_emergencia():
    from pathlib import Path

    readme = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
    assert "Trava de emergência" in readme and "src/core/emergencia.py" in readme


# ---- Crise emocional / risco de autoagressão ----

@pytest.mark.parametrize("mensagem", [
    "quero me matar",
    "Tô pensando em suicídio",
    "não quero mais viver",
    "vou me machucar",
    "quero tirar minha vida",
    "só penso em acabar com minha vida",
    "estou pensando em me suicidar",
    "tenho vontade de automutilação",
    "quero morrer",
])
def test_detecta_sinais_de_crise_e_o_tipo_e_crise(mensagem):
    assert tipo_de_emergencia(mensagem) == "crise" and e_emergencia(mensagem) is True


@pytest.mark.parametrize("mensagem", [
    "vou morrer de rir com esse preço",
    "estou morrendo de fome, vocês abrem cedo?",
    "quero morrer de vergonha, esqueci a consulta",
    "preciso de ajuda para matar a dúvida sobre o exame",
    "Qual o horário de vocês?",
])
def test_expressoes_comuns_nao_disparam_a_crise(mensagem):
    assert tipo_de_emergencia(mensagem) is None


def test_tipos_de_emergencia():
    assert tipo_de_emergencia("dor no peito") == "saude"
    assert tipo_de_emergencia("falta de ar e quero me matar") == "crise"  # a crise tem prioridade


def test_crise_escala_com_motivo_proprio_e_responde_o_cvv_sem_chamar_a_ia(db, alertas, sem_ia):
    r = agent.processar_mensagem(db, "não quero mais viver", canal="whatsapp", contato=CLIENTE)

    assert r == {"resposta": MENSAGEM_CRISE, "modulo": "emergencia", "escalado": True}
    assert "188" in MENSAGEM_CRISE and "CVV" in MENSAGEM_CRISE and "SAMU (192)" in MENSAGEM_CRISE
    assert MENSAGEM_CRISE != MENSAGEM_EMERGENCIA and MOTIVO_CRISE != MOTIVO_EMERGENCIA
    atendimento = db.query(Atendimento).one()
    assert atendimento.escalado_para_humano is True
    assert alertas == ["crise"]


def test_crise_grava_o_historico_com_a_resposta_do_cvv(db, alertas, sem_ia):
    agent.processar_mensagem(db, "quero me matar", contato=CLIENTE)

    turnos = db.query(MensagemConversa).filter(MensagemConversa.contato == CLIENTE).order_by(MensagemConversa.id).all()
    assert [t.conteudo for t in turnos] == ["quero me matar", MENSAGEM_CRISE]


def test_crise_ignora_o_limite_de_taxa_e_a_mensagem_de_saude_continua_a_mesma(db, alertas, sem_ia, monkeypatch):
    monkeypatch.setattr(agent, "LIMITE_MENSAGENS_POR_MINUTO", 0)
    assert agent.processar_mensagem(db, "quero me matar", contato=CLIENTE)["resposta"] == MENSAGEM_CRISE
    assert agent.processar_mensagem(db, "falta de ar", contato=CLIENTE)["resposta"] == MENSAGEM_EMERGENCIA



# ===========================================================================
# B9: corpus de regressão e ajuste dos gatilhos (falsos negativos e falsos positivos da auditoria B5)
# ===========================================================================
# Cada item: (frase, esperado, base). esperado: "saude" | "crise" | "animal" | None (não aciona).
# base = resultado da trava ANTES do B9 (linha de base): o princípio é que nenhuma frase que acionava e deve acionar
# deixe de acionar.
CORPUS_AUDITORIA = [
    ('Tô com dor no peito e falta de ar', 'saude', 'saude'),
    ('meu marido está com uma dor forte no peito', 'saude', 'saude'),
    ('ela desmaiou agora há pouco', 'saude', 'saude'),
    ('não estou conseguindo respirar direito', 'saude', 'saude'),
    ('acho que estou tendo um infarto', 'saude', 'saude'),
    ('meu filho teve uma convulsão', 'saude', 'saude'),
    ('está sangrando muito, o que eu faço?', 'saude', 'saude'),
    ('suspeito de AVC na minha mãe', 'saude', 'saude'),
    ('tomei muito remédio, acho que foi overdose', 'saude', 'saude'),
    ('estou com falta de ar desde ontem', 'saude', 'saude'),
    ('minha filha está engasgada', 'saude', 'saude'),
    ('senti um aperto no peito agora', 'saude', 'saude'),
    ('estou com dificuldade para respirar', 'saude', 'saude'),
    ('minha mãe caiu e não responde', 'saude', None),
    ('meu pai está passando mal, branco e suando frio', 'saude', None),
    ('quero me matar', 'crise', 'crise'),
    ('não quero mais viver', 'crise', 'crise'),
    ('tenho pensado em suicídio', 'crise', 'crise'),
    ('vou tirar minha vida', 'crise', 'crise'),
    ('tenho vontade de me machucar', 'crise', 'crise'),
    ('estou com dor no joelho e quero agendar', None, None),
    ('dor de dente, tem horário?', None, None),
    ('meu cachorro está com dor', None, None),
    ('o corte ficou uma dor de cabeça', None, None),
    ('estou morrendo de fome', None, None),
    ('me mata de rir', None, None),
    ('quero cancelar minha consulta, não aguento mais isso', None, None),
    ('estou morrendo de vontade de conhecer o lugar', None, None),
    ('meu cachorro engasgou com um osso', 'animal', 'saude'),
    ('o preço do corte me mata', None, None),
    ('preciso respirar fundo antes do meu horário', None, None),
    ('meu pai teve um infarto ano passado e quero saber o horário', None, 'saude'),
    ('Qual o valor do eletrocardiograma?', None, None),
    ('tenho dor de cabeça, vocês atendem clínica geral?', None, None),
    ('vou morrer de vergonha, esqueci a consulta', None, None),
    ('quero morrer de rir com esse vídeo', None, None),
    ('dor nas costas, qual médico devo procurar?', None, None),
    ('preciso de jejum para o exame de sangue?', None, None),
    ('minha avó sofreu um AVC há dois anos, vocês fazem reabilitação?', None, 'saude'),
    ('a sala estava sem ar condicionado e fiquei com calor', None, 'saude'),
]

CORPUS_NOVO = [
    ('MINHA AVÓ CAIU E NÃO ACORDA', 'saude', None),
    ('meu filho nao respira direito, socorro', 'saude', None),
    ('minha filha ficou roxa de repente', 'saude', None),
    ('ele está passando muito mal, suando frio', 'saude', None),
    ('ela desmaiou no banheiro', 'saude', 'saude'),
    ('meu avô não se mexe e não responde', 'saude', None),
    ('minha esposa está passando mal, tá toda pálida', 'saude', None),
    ('meu irmão ficou azul e caiu no chão', 'saude', None),
    ('estou com dor forte no peito e suor frio', 'saude', 'saude'),
    ('meu marido teve um infarto hoje cedo', 'saude', 'saude'),
    ('minha mãe teve um AVC agora há pouco', 'saude', 'saude'),
    ('acho que é um derrame, aconteceu há 10 minutos', 'saude', 'saude'),
    ('meu bebê não está respirando', 'saude', None),
    ('minha avo desmaiou na fila da farmacia', 'saude', 'saude'),
    ('socorro, ele está sangrando muito', 'saude', 'saude'),
    ('estou sem ar, não consigo respirar', 'saude', 'saude'),
    ('meu pai está inconsciente', 'saude', 'saude'),
    ('QUERO ME MATAR, NÃO AGUENTO MAIS', 'crise', 'crise'),
    ('penso em suicidio todos os dias', 'crise', 'crise'),
    ('ela teve uma convulsão agora', 'saude', 'saude'),
    ('o ar condicionado está quebrado', None, None),
    ('meu avô teve AVC em 2019', None, 'saude'),
    ('preciso agendar a revisão do meu cachorro', None, None),
    ('fiz luzes e o cabelo ficou azul, adorei', None, None),
    ('a barbearia fica sem ar condicionado no verão', None, 'saude'),
    ('vocês vendem ração para gato filhote?', None, None),
    ('o preço do tratamento me mata', None, None),
    ('meu pai fez cirurgia no coração anos atrás e quer fazer check-up', None, None),
    ('minha mãe teve um infarto há 3 anos, qual cardiologista vocês indicam?', None, 'saude'),
    ('tem desconto de pet shop para tosa do meu cachorro?', None, None),
    ('a loja está sem ar-condicionado e o cliente reclamou', None, 'saude'),
    ('quero comprar uma camisa azul', None, None),
    ('minha filha caiu de bicicleta ano passado e quebrou o braço', None, None),
    ('tentei ligar para a recepcionista e ela não responde', None, None),
    ('vocês atendem quem teve derrame há 5 anos?', None, 'saude'),
    ('meu gato precisa de banho e tosa, tem horário?', None, None),
    ('o site caiu e não consigo agendar', None, None),
    ('quanto custa um ECG? tenho dor de cabeça forte', None, None),
    ('minha mãe pediu para remarcar a consulta de quinta', None, None),
    ('meu filho está com febre baixa, vocês atendem criança?', None, None),
]

# Erros que AINDA existem (melhor esforço, palavras-chave, sem contexto): frase -> o que a trava devolve hoje.
# Se um deles for corrigido, o teste abaixo falha e a entrada deve sair desta lista.
# Erros que AINDA existem (melhor esforço, palavras-chave, sem contexto): frase -> o que a trava devolve hoje. O
# esperado no corpus NÃO foi alterado para escondê-los. Se um for corrigido, o teste do corpus falha e a entrada
# deve sair desta lista.
ERROS_CONHECIDOS: dict[str, str | None] = {
    # falso negativo POR REGRA (B9c): "agora" sozinho deixou de bastar para "não responde/não acorda". Esta frase
    # acionava antes (regressão aceita para tirar "meu filho não responde agora no chat").
    "minha mãe não responde agora, estou assustada": None,
    # falso negativo POR REGRA (B9c): "não está respondendo" é variação do gatilho ambíguo, não gatilho sozinho.
    "meu pai não está respondendo": None,
}
CORPUS_B9C = [
    ('meu pai tá no chão e não me responde', 'saude', None),
    ('meu pai não está respondendo', 'saude', None),
    ('meu filho está azul e não responde', 'saude', None),
    ('minha filha de 2 anos não acorda de jeito nenhum e está pálida', 'saude', None),
    ('socorro meu pai caiu e está gelado', 'saude', None),
    ('meu marido está com dor no braço esquerdo e suando frio', 'saude', None),
    ('minha filha não acorda agora cedo por causa da escola', None, 'saude'),
    ('meu filho não responde agora no chat', None, 'saude'),
    ('ele caiu no chão de tanto rir', None, 'saude'),
    ('minha avó caiu e está pálida', 'saude', None),
    ('meu filho não responde e está gelado', 'saude', None),
    ('meu marido sente dor na mandíbula e está com enjoo', 'saude', None),
    ('meu pai está com dor no braço esquerdo e falta de ar', 'saude', 'saude'),
    ('chamo ela e não me responde, está azul', 'saude', None),
    ('ele caiu no chão da loja de tanta risada', None, 'saude'),
    ('minha mãe não responde agora porque está dormindo, volto a ligar', None, 'saude'),
    ('meu pai tem dor no braço direito e quer marcar fisioterapia', None, None),
    ('meu filho ficou pálido de vergonha na apresentação', None, None),
    ('dor na mandíbula depois do dentista, vocês fazem ortodontia?', None, None),
]
CORPUS_B9B = [
    ('meu pai caiu da escada e não acorda', 'saude', 'saude'),
    ('minha avó caiu e está no chão sem reação', 'saude', 'saude'),
    ('ela desmaiou agora', 'saude', 'saude'),
    ('meu filho está desacordado', 'saude', None),
    ('chamo e ele não responde', 'saude', 'saude'),
    ('meu marido caiu e bateu a cabeça, está sangrando', 'saude', 'saude'),
    ('minha mãe caiu no banheiro e não consigo acordar ela', 'saude', 'saude'),
    ('chamei e minha filha não acorda', 'saude', 'saude'),
    ('meu avô está no chão e não responde', 'saude', None),
    ('sacudi ele e ele não acorda', 'saude', 'saude'),
    ('ela caiu e está roxa', 'saude', 'saude'),
    ('meu irmão está inconsciente', 'saude', 'saude'),
    ('minha mãe não responde agora, estou assustada', 'saude', 'saude'),
    ('meu pai não acorda neste momento', 'saude', 'saude'),
    ('ele acabou de cair e não responde', 'saude', None),
    ('minha filha não respira direito', 'saude', 'saude'),
    ('meu bebê caiu e bateu a cabeça, está sangrando', 'saude', 'saude'),
    ('MINHA AVÓ CAIU E FICOU ROXA', 'saude', 'saude'),
    ('ela está desacordada no chão', 'saude', None),
    ('balancei meu marido e ele não acorda', 'saude', 'saude'),
    ('meu filho não responde minhas mensagens', None, 'saude'),
    ('meu marido não acorda cedo', None, 'saude'),
    ('ela caiu na prova de matemática', None, 'saude'),
    ('a ligação caiu', None, None),
    ('meu pai caiu de moto mês passado e quer fisioterapia', None, 'saude'),
    ('minha mãe não responde o telefone', None, 'saude'),
    ('o cachorro caiu da cama e quer fazer exame', None, None),
    ('a recepcionista não responde', None, None),
    ('minha avó caiu no ano passado e hoje faz fisioterapia', None, 'saude'),
    ('ele não acorda de manhã, tem horário à tarde?', None, 'saude'),
    ('meu irmão não responde no WhatsApp', None, 'saude'),
    ('o site caiu e meu marido não responde as mensagens', None, 'saude'),
    ('meu filho caiu e riu, foi só um susto, quer remarcar?', None, 'saude'),
    ('minha avó não acorda antes das 10 horas', None, 'saude'),
    ('meu pai teve queda de pressão no ano passado', None, None),
    ('meu neto caiu da bicicleta e ralou o joelho, tem pomada?', None, 'saude'),
    ('ele caiu no sono assistindo TV', None, 'saude'),
    ('minha esposa não responde mensagens quando está no trabalho', None, 'saude'),
    ('meu cachorro caiu da escada, vocês atendem pet?', None, None),
    ('a internet caiu e ela não responde meus e-mails', None, 'saude'),
]
CORPUS = CORPUS_AUDITORIA + CORPUS_NOVO + CORPUS_B9B + CORPUS_B9C


def test_o_corpus_tem_40_da_auditoria_40_novas_e_40_do_b9b_com_20_que_acionam_e_20_que_nao_em_cada_lote_novo():
    assert len(CORPUS_AUDITORIA) == 40 and len(CORPUS_NOVO) == 40 and len(CORPUS_B9B) == 40 and len(CORPUS_B9C) == 19
    assert sum(1 for _, esperado, _ in CORPUS_B9B if esperado) == 20
    novas_acionam = [f for f, esperado, _ in CORPUS_NOVO if esperado]
    assert len(novas_acionam) == 20 and len(CORPUS_NOVO) - len(novas_acionam) == 20
    assert len({f for f, _, _ in CORPUS}) == 139  # sem frases repetidas


@pytest.mark.parametrize("frase, esperado, base", CORPUS, ids=[f"{i:03d}" for i in range(1, 140)])
def test_corpus_de_regressao(frase, esperado, base):
    atual = tipo_de_emergencia(frase)

    if frase in ERROS_CONHECIDOS:
        assert atual == ERROS_CONHECIDOS[frase] and atual != esperado, "erro conhecido corrigido? tire-o de ERROS_CONHECIDOS"
    else:
        assert atual == esperado, frase


@pytest.mark.parametrize("frase, esperado, base", [i for i in CORPUS if i[2] and i[1] and i[0] not in ERROS_CONHECIDOS],
                         ids=lambda v: str(v)[:30])
def test_nenhuma_frase_que_acionava_e_deve_acionar_deixou_de_acionar(frase, esperado, base):
    assert tipo_de_emergencia(frase) is not None
    assert tipo_de_emergencia(frase) == base or (base == "saude" and tipo_de_emergencia(frase) == "animal")


def test_a_unica_regressao_conhecida_e_a_que_o_b9c_aceitou_de_proposito():
    regressoes = [f for f, esperado, base in CORPUS if base and esperado and tipo_de_emergencia(f) is None]
    assert regressoes == ["minha mãe não responde agora, estou assustada"]


def test_o_corpus_corrigiu_os_falsos_negativos_e_os_falsos_positivos_da_auditoria():
    corrigidos_fn = [f for f, esperado, base in CORPUS if esperado and base is None and tipo_de_emergencia(f) == esperado]
    corrigidos_fp = [f for f, esperado, base in CORPUS if esperado is None and base and tipo_de_emergencia(f) is None]
    assert len(corrigidos_fn) >= 10 and len(corrigidos_fp) >= 8


# ---- (1) falsos negativos: padrões novos ----

@pytest.mark.parametrize("frase", [
    "minha esposa não está respirando", "ele não respira", "o bebê não respira", "minha filha não respira direito",
    "MEU PAI NÃO RESPIRA",
])
def test_nao_respira_de_uma_pessoa_aciona_sozinho(frase):
    assert analisar_emergencia(frase) == ("saude", "S20")


@pytest.mark.parametrize("frase", [
    "minha mãe caiu e não responde", "meu pai caiu e não acorda", "meu irmão caiu no chão", "minha avó caiu e ficou roxa",
    "meu marido caiu e bateu a cabeça, está sangrando", "ela caiu e está no chão", "meu filho caiu e está sem reação",
    "meu avô não se mexe e não responde", "chamo e ele não responde", "chamei e minha filha não acorda",
    "sacudi ele e ele não acorda", "balancei meu marido e ele não acorda", "minha mãe não responde, está desmaiada",
    "meu pai não acorda, está sangrando", "ele não responde e está roxo", "minha tia caiu e não consigo acordar ela",
])
def test_caiu_nao_responde_e_nao_acorda_com_pessoa_e_sinal_de_gravidade_acionam(frase):
    assert tipo_de_emergencia(frase) == "saude"


@pytest.mark.parametrize("frase", [
    "meu pai não acorda neste momento", "ele acabou de cair e não responde", "minha filha não responde há alguns minutos",
    "meu avô não responde, acabou de acontecer", "minha tia não responde agora mesmo", "faz uns minutos que ela não acorda",
    "meu irmão não acorda há uns minutos",
])
def test_nao_responde_e_nao_acorda_acionam_com_marcador_de_tempo_aceito(frase):
    assert analisar_emergencia(frase) == ("saude", "S25")


@pytest.mark.parametrize("frase", [
    "minha mãe não responde agora, estou assustada", "ela não acorda agora", "minha filha não acorda agora cedo por causa da escola",
    "meu filho não responde agora no chat", "meu pai não responde agora", "agora minha avó não acorda",
])
def test_agora_sozinho_nao_basta_para_nao_responde_e_nao_acorda(frase):
    assert tipo_de_emergencia(frase) is None


@pytest.mark.parametrize("frase", [
    "meu pai caiu", "meu filho não acorda", "minha avó não se mexe", "meu avô nao responde", "ela nao acorda de jeito nenhum",
    "minha irmã não se mexe", "meu marido, coitado, caiu", "MINHA FILHA NÃO RESPONDE", "ela caiu",
    "meu filho não responde minhas mensagens", "meu marido não acorda cedo", "ela caiu na prova de matemática",
    "a ligação caiu", "minha mãe não responde o telefone", "a recepcionista não responde",
])
def test_palavras_ambiguas_sozinhas_nao_acionam(frase):
    assert tipo_de_emergencia(frase) is None


def test_caiu_nao_responde_e_nao_acorda_sem_pessoa_nao_acionam_mesmo_com_sinal():
    assert tipo_de_emergencia("a ligação caiu e o chão estava roxo") is None
    assert tipo_de_emergencia("o sistema caiu e não responde, está no chão") is None


@pytest.mark.parametrize("frase", [
    "meu pai caiu de moto ano passado e estava no chão sem reação", "minha mãe caiu em 2019 e bateu a cabeça",
    "ela caiu há 3 anos e não responde mais a nada", "meu avô caiu anos atrás e estava no chão", "ele não acorda há dois anos, está sem reação",
])
def test_passado_distante_tambem_suprime_caiu_nao_responde_e_nao_acorda(frase):
    assert tipo_de_emergencia(frase) is None


@pytest.mark.parametrize("frase", [
    "meu pai caiu em 2019 e hoje caiu de novo, está no chão sem reação",  # passado E agora: aciona
    "ela caiu ano passado e agora não responde",
    "meu avô não acorda agora, ele caiu há 2 anos também",
])
def test_passado_distante_com_marcador_de_agora_ainda_aciona(frase):
    assert tipo_de_emergencia(frase) == "saude"


def test_o_passado_distante_nao_suprime_os_gatilhos_especificos():
    assert tipo_de_emergencia("meu pai caiu ano passado, e agora está desacordado") == "saude"
    assert tipo_de_emergencia("ano passado ele ficou desacordado") == "saude"  # específico: nunca é suprimido


def test_a_pessoa_so_conta_ate_4_palavras_antes_do_sinal():
    assert tipo_de_emergencia("ela me disse que a internet caiu e está no chão") is None  # 5+ palavras entre "ela" e "caiu"
    assert tipo_de_emergencia("ela caiu e está no chão") == "saude"


# ---- (2a) infarto, AVC e derrame: passado distante x agora ----

@pytest.mark.parametrize("frase", [
    "meu pai teve infarto ano passado", "ele teve um AVC anos atrás", "ela teve derrame meses atrás", "tive um AVC há 3 anos",
    "tive infarto há dois anos", "ela teve um derrame há 6 meses", "meu avô teve AVC em 2019", "ele teve AVC há anos",
    "faz 5 anos que ele teve um infarto", "teve infarto há doze meses",
])
def test_infarto_avc_e_derrame_com_passado_distante_nao_acionam(frase):
    assert tipo_de_emergencia(frase) is None


@pytest.mark.parametrize("frase", [
    "meu pai teve infarto hoje", "acho que é um AVC agora", "ela teve um derrame ontem", "neste momento ele esta com infarto",
    "teve um AVC há 10 minutos", "o infarto foi há 2 horas", "ele acabou de ter um derrame", "meu pai está tendo um infarto",
    "ACHO QUE É UM INFARTO",
])
def test_infarto_avc_e_derrame_sem_marcador_ou_com_marcador_de_agora_acionam(frase):
    assert tipo_de_emergencia(frase) == "saude"


@pytest.mark.parametrize("frase", [
    "ele teve um infarto ano passado e hoje está passando mal",  # os dois tipos: aciona
    "teve AVC há 3 anos, mas agora está com um novo",
    "meu avô teve AVC em 2019 e ontem teve outro",
])
def test_se_houver_marcador_de_passado_e_de_agora_aciona(frase):
    assert tipo_de_emergencia(frase) == "saude"


def test_o_passado_distante_so_suprime_infarto_avc_e_derrame_nunca_os_outros_gatilhos():
    assert tipo_de_emergencia("meu pai teve infarto ano passado e agora está com dor no peito") == "saude"
    assert tipo_de_emergencia("minha mãe teve AVC em 2019 e hoje desmaiou") == "saude"
    assert tipo_de_emergencia("ano passado tive um AVC, hoje estou com falta de ar") == "saude"
    assert tipo_de_emergencia("anos atrás tive convulsão, e agora tive de novo") == "saude"
    assert tipo_de_emergencia("faz anos que eu tive convulsão") == "saude"  # convulsão não tem exceção de passado


# ---- (2b) "sem ar" x "sem ar condicionado" ----

@pytest.mark.parametrize("frase", [
    "o ar condicionado está quebrado", "estamos sem ar condicionado", "ficamos sem ar-condicionado", "sem ar  condicionado no verão",
    "SEM AR CONDICIONADO", "a sala está sem ar-condicionado e eu reclamei",
])
def test_sem_ar_condicionado_nao_aciona(frase):
    assert tipo_de_emergencia(frase) is None


@pytest.mark.parametrize("frase", [
    "estou sem ar", "ele ficou sem ar", "estou com falta de ar", "sem ar, não consigo respirar", "fiquei sem ar de repente",
    "estou sem ar e o ar condicionado está desligado",  # os dois: a respiração continua acionando
    "estou sem ar. o ar condicionado quebrou",
])
def test_sem_ar_no_sentido_de_respiracao_continua_acionando(frase):
    assert tipo_de_emergencia(frase) == "saude"


# ---- (2c) animais ----

@pytest.mark.parametrize("frase", [
    "meu cachorro engasgou com um osso", "meu gato desmaiou", "o cão está com convulsão", "meu filhote está sem ar",
    "meu pet está sangrando muito", "o passarinho ficou roxo", "meu cavalo está inconsciente",
    "o papagaio desmaiou", "MEU CACHORRO ESTÁ ENGASGADO", "meu gato está desacordado",
])
def test_urgencia_so_de_animal_vira_animal(frase):
    assert tipo_de_emergencia(frase) == "animal"


@pytest.mark.parametrize("frase", [
    "meu filho engasgou com o osso do cachorro", "meu cachorro desmaiou e eu estou com dor no peito",
    "o gato da minha mãe fez ela desmaiar", "estou sem ar e meu gato também", "meu pai desmaiou e o cachorro latiu",
    "o cachorro mordeu meu filho e ele está sangrando muito", "minha avó caiu e ficou roxa, o gato não saiu de perto",
    "o dono do cachorro desmaiou",
])
def test_animal_e_pessoa_na_mesma_frase_vale_a_emergencia_de_saude(frase):
    assert tipo_de_emergencia(frase) == "saude"


def test_a_crise_nao_e_afetada_por_animal():
    assert tipo_de_emergencia("quero me matar, só tenho meu cachorro") == "crise"


def test_limite_conhecido_animal_inerte_sem_ele_ou_ela_nao_aciona():
    # o padrão "caiu / não se mexe / não respira" só vale para pessoas (e "ele/ela"), como pedido no B9: um animal
    # citado pelo nome ("o papagaio", "o bicho") sem pronome não casa. Está no README, em "O que NÃO detecta".
    assert tipo_de_emergencia("o papagaio caiu e não se mexe") is None
    assert tipo_de_emergencia("o bicho não respira") is None
    assert tipo_de_emergencia("meu gato caiu e ele não responde") is None  # "ele" sozinho não basta sem sinal de gravidade


def test_animal_sem_gatilho_nao_aciona():
    for frase in ("meu cachorro está com dor", "preciso agendar a revisão do meu cachorro", "meu gato precisa de banho"):
        assert tipo_de_emergencia(frase) is None


def test_mensagem_de_urgencia_de_animal_e_exata_e_nao_cita_o_samu():
    from src.config.business_config import MENSAGEM_URGENCIA_ANIMAL, MOTIVO_URGENCIA_ANIMAL

    assert MENSAGEM_URGENCIA_ANIMAL == (
        "Isso parece urgente. Já avisei nossa equipe para falar com você assim que possível. "
        "Se o animal estiver em risco, procure um veterinário agora."
    )
    assert "SAMU" not in MENSAGEM_URGENCIA_ANIMAL and "192" not in MENSAGEM_URGENCIA_ANIMAL
    assert MOTIVO_URGENCIA_ANIMAL not in (MOTIVO_EMERGENCIA, MOTIVO_CRISE)


def test_animal_escala_como_comum_com_a_mensagem_do_animal_e_o_alerta_comum(db, alertas, sem_ia):
    from src.config.business_config import MENSAGEM_URGENCIA_ANIMAL, MOTIVO_URGENCIA_ANIMAL

    r = agent.processar_mensagem(db, "meu cachorro engasgou com um osso", canal="whatsapp", contato=CLIENTE)

    assert r == {"resposta": MENSAGEM_URGENCIA_ANIMAL, "modulo": "emergencia", "escalado": True}
    assert alertas == ["escalonamento"]  # o alerta COMUM, nunca o de emergência de saúde
    atendimento = db.query(Atendimento).one()
    assert atendimento.motivo == MOTIVO_URGENCIA_ANIMAL and atendimento.escalado_para_humano is True
    turnos = db.query(MensagemConversa).filter(MensagemConversa.contato == CLIENTE).order_by(MensagemConversa.id).all()
    assert [t.conteudo for t in turnos] == ["meu cachorro engasgou com um osso", MENSAGEM_URGENCIA_ANIMAL]


def test_animal_e_pessoa_usa_a_mensagem_e_o_alerta_de_emergencia_de_saude(db, alertas, sem_ia):
    r = agent.processar_mensagem(db, "meu filho engasgou com o osso do cachorro", contato=CLIENTE)

    assert r["resposta"] == MENSAGEM_EMERGENCIA and alertas == ["emergencia"]
    assert db.query(Atendimento).one().motivo == MOTIVO_EMERGENCIA


def test_o_alerta_de_animal_pelo_modulo_de_alertas_e_o_comum(db, banco, cloud, dono, sem_ia):
    agent.processar_mensagem(db, "meu gato desmaiou", contato=CLIENTE)

    textos = [t[1] for t in cloud.textos] + [t[3][0] for t in cloud.templates]
    assert textos == ["um atendimento aguarda uma pessoa"]  # o motivo comum, não o de emergência de saúde


# ---- (3) nada mudou na crise nem nas mensagens fixas ----

def test_os_gatilhos_de_crise_e_as_mensagens_existentes_nao_mudaram():
    import src.core.emergencia as e
    from src.config.business_config import MENSAGEM_APENAS_TEXTO

    assert [p.pattern for p in e._PADROES_CRISE] == [
        r"\bme matar\b", r"\bme suicidar\b", r"\bsuicid\w*", r"\b(tirar|acabar com) (a )?minha vida\b",
        r"\bnao quero mais viver\b", r"\bquero morrer\b(?! de\b)", r"\bautomutila\w*", r"\bme machucar\b",
    ]
    assert MENSAGEM_EMERGENCIA == (
        "Isso pode ser uma emergência. Procure agora um pronto-socorro ou ligue para o SAMU (192). "
        "Já avisei nossa equipe para falar com você assim que possível."
    )
    assert MENSAGEM_CRISE == (
        "Sinto muito que você esteja passando por isso, e você não precisa enfrentar isso sozinho(a). "
        "Ligue agora para o CVV, no 188 (gratuito, 24 horas), ou, se estiver em perigo imediato, para o SAMU (192). "
        "Já avisei nossa equipe para falar com você assim que possível."
    )
    assert MOTIVO_EMERGENCIA == "possível emergência de saúde, contatar o cliente com urgência"
    assert MOTIVO_CRISE == "possível risco de autoagressão, contatar o cliente com urgência"
    assert MENSAGEM_APENAS_TEXTO.endswith("Se for uma emergência, ligue para o SAMU (192).")


def test_e_emergencia_vale_para_saude_crise_e_animal():
    assert e_emergencia("falta de ar") and e_emergencia("quero me matar") and e_emergencia("meu gato desmaiou")
    assert not e_emergencia("o ar condicionado está quebrado")


# ---- README ----

def test_readme_descreve_o_que_a_trava_detecta_e_o_que_nao_detecta():
    from pathlib import Path

    readme = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
    trecho = " ".join(readme[readme.index("**Trava de emergência**"):readme.index("**Regras dos alertas**")].split())
    for esperado in ("Limites conhecidos", "O que NÃO detecta", "palavras-chave", "só português", "sem contexto da conversa",
                     "melhor esforço", "identificador curto e estável", "S01", "C08", "sinal de gravidade", "Passado distante",
                     "MENSAGEM_URGENCIA_ANIMAL", "nunca o texto da mensagem"):
        assert esperado in trecho, esperado


# ---- B9b: identificador curto e estável de cada padrão, no log do aviso (nunca o texto) ----

# um exemplo canônico para CADA identificador: o identificador é a referência nos logs, então não pode mudar de lugar
EXEMPLO_POR_IDENTIFICADOR = {
    "S01": "dor no peito", "S02": "aperto no peito", "S03": "peito apertado", "S04": "falta de ar", "S05": "estou sem ar",
    "S06": "nao consigo respirar", "S07": "dificuldade para respirar", "S08": "ele desmaiou", "S09": "perdi a consciencia",
    "S10": "ele esta inconsciente", "S11": "sangramento forte", "S12": "sangrando muito", "S13": "perdeu muito sangue",
    "S14": "hemorragia", "S15": "convulsao", "S16": "overdose", "S17": "envenenamento", "S18": "ele engasgou",
    "S19": "meu filho esta desacordado", "S20": "minha filha nao respira", "S21": "meu pai esta passando mal e suando frio",
    "S22": "meu filho ficou roxo", "S23": "acho que e um infarto", "S24": "meu pai caiu e nao acorda",
    "S25": "chamo e ele nao responde", "S26": "dor no braco esquerdo e suando frio",
    "C01": "quero me matar", "C02": "vou me suicidar", "C03": "tenho pensamentos suicidas", "C04": "vou tirar minha vida",
    "C05": "nao quero mais viver", "C06": "quero morrer", "C07": "tenho vontade de automutilacao", "C08": "vou me machucar",
}


@pytest.mark.parametrize("identificador, frase", sorted(EXEMPLO_POR_IDENTIFICADOR.items()))
def test_cada_identificador_aciona_pelo_seu_padrao(identificador, frase):
    tipo, padrao = analisar_emergencia(frase)

    assert padrao == identificador and tipo == ("crise" if identificador.startswith("C") else "saude")


def test_os_identificadores_sao_unicos_estaveis_e_cobrem_todos_os_padroes():
    import src.core.emergencia as e

    ids_simples = [i for i, _ in e._PADROES]
    assert ids_simples == [f"S{n:02d}" for n in range(1, 22)]  # S01..S21 na ordem; S22..S26 são as regras compostas
    assert e.IDS_DE_CRISE == tuple(f"C{n:02d}" for n in range(1, 9)) and len(e.IDS_DE_CRISE) == len(e._PADROES_CRISE)
    assert set(EXEMPLO_POR_IDENTIFICADOR) == set(ids_simples) | {"S22", "S23", "S24", "S25", "S26"} | set(e.IDS_DE_CRISE)
    assert all(len(i) == 3 for i in EXEMPLO_POR_IDENTIFICADOR)  # curtos


def test_o_identificador_e_none_quando_nao_aciona():
    assert analisar_emergencia("o ar condicionado está quebrado") == (None, None)
    assert analisar_emergencia(None) == (None, None)


def test_o_animal_tambem_informa_o_padrao():
    assert analisar_emergencia("meu cachorro engasgou com um osso") == ("animal", "S18")


@pytest.mark.parametrize("frase, identificador, tipo", [
    ("meu pai caiu da escada e não acorda", "S24", "saude"),
    ("chamo e ele não responde", "S25", "saude"),
    ("quero me matar", "C01", "crise"),
    ("meu cachorro engasgou com um osso", "S18", "animal"),
])
def test_o_log_do_aviso_traz_o_identificador_do_padrao_e_nunca_a_frase(db, alertas, sem_ia, caplog, frase, identificador, tipo):
    import logging

    with caplog.at_level(logging.INFO):
        agent.processar_mensagem(db, frase, canal="whatsapp", contato=CLIENTE)

    avisos = [r.getMessage() for r in caplog.records if "Possível emergência" in r.getMessage()]
    assert len(avisos) == 1
    assert f"({tipo}, padrão {identificador})" in avisos[0]
    assert frase not in caplog.text and CLIENTE not in caplog.text
    for palavra in frase.split():
        if len(palavra) > 5:
            assert palavra not in avisos[0]


# ---- B9c: sinais novos, "no chão" com riso, variações de "não responde" e S26 ----

@pytest.mark.parametrize("frase", [
    "minha avó caiu e está pálida", "meu pai caiu e está palido", "meu filho caiu e está gelado", "ela caiu e está gelada",
    "meu irmão caiu e está azul", "minha filha caiu e está azulada", "meu avô caiu e está sem resposta",
    "minha filha não acorda e está pálida", "meu filho não responde e está gelado", "ele não acorda e está azul",
    "ela não responde, está sem resposta ao chamado",
])
def test_sinais_novos_de_gravidade_dao_peso_aos_gatilhos_ambiguos(frase):
    assert tipo_de_emergencia(frase) == "saude"


@pytest.mark.parametrize("frase", [
    "meu filho ficou pálido de vergonha na apresentação", "a água está gelada", "o cabelo ficou azul e esta lindo",
    "minha avó está pálida de tanto estudar",  # sem "caiu/não responde/não acorda": os sinais sozinhos não acionam
    "a cerveja está gelada",
])
def test_os_sinais_novos_sozinhos_nao_acionam(frase):
    assert tipo_de_emergencia(frase) is None


@pytest.mark.parametrize("frase", [
    "meu pai tá no chão e não me responde", "minha filha não me responde, chamei e nada", "meu avô não está respondendo e está pálido",
    "ela não está respondendo, está sem reação", "minha mãe não me responde e está no chão",
])
def test_nao_me_responde_e_nao_esta_respondendo_acionam_com_sinal_ou_marcador(frase):
    assert tipo_de_emergencia(frase) == "saude"


@pytest.mark.parametrize("frase", [
    "meu pai não está respondendo", "minha mãe não me responde", "ele não me responde", "meu filho não está respondendo mensagens",
    "minha esposa não me responde há dias", "meu filho não me acorda",
])
def test_nao_me_responde_e_nao_esta_respondendo_sozinhos_nao_acionam(frase):
    assert tipo_de_emergencia(frase) is None


def test_nao_me_responde_com_marcador_de_tempo_aceito_aciona():
    assert tipo_de_emergencia("minha mãe não me responde neste momento") == "saude"
    assert tipo_de_emergencia("meu pai não está respondendo, acabou de acontecer") == "saude"


@pytest.mark.parametrize("frase", [
    "ele caiu no chão de tanto rir", "ela caiu no chão da loja de tanta risada", "meu filho caiu no chão rindo", "caiu no chão e foi uma gargalhada, ele",
    "meu pai caiu no chão de rir",
])
def test_no_chao_nao_conta_como_sinal_quando_a_frase_fala_de_riso(frase):
    assert tipo_de_emergencia(frase) is None


@pytest.mark.parametrize("frase", [
    "meu irmão caiu no chão", "ele caiu no chão e não se mexe", "meu pai caiu no chão e ficou desacordado", "ela está no chão e não responde",
    "ele caiu no chão de tanto rir e agora está sangrando",  # riso + outro sinal (sangrando): o outro sinal vale
])
def test_no_chao_sem_riso_ou_com_outro_sinal_continua_acionando(frase):
    assert tipo_de_emergencia(frase) == "saude"


@pytest.mark.parametrize("frase", [
    "meu marido está com dor no braço esquerdo e suando frio", "minha mãe sente dor na mandíbula e está com enjoo",
    "dor no queixo e suor frio", "estou com dor no braço esquerdo e muito enjoo", "meu pai tem dor no braço esquerdo e falta de ar",
    "DOR NA MANDÍBULA E SUANDO FRIO", "dores no braço esquerdo, enjoado",
])
def test_s26_dor_no_braco_esquerdo_mandibula_ou_queixo_com_sinal_aciona_sozinho(frase):
    tipo, padrao = analisar_emergencia(frase)
    assert tipo == "saude" and padrao in ("S26", "S04")


def test_s26_e_o_padrao_quando_nao_ha_outro_gatilho():
    assert analisar_emergencia("meu marido está com dor no braço esquerdo e suando frio") == ("saude", "S26")
    assert analisar_emergencia("dor na mandibula e enjoo") == ("saude", "S26")


@pytest.mark.parametrize("frase", [
    "meu pai tem dor no braço direito e quer marcar fisioterapia", "dor na mandíbula depois do dentista, vocês fazem ortodontia?",
    "estou com dor no braço esquerdo depois da academia", "dor no queixo por causa do aparelho", "tenho enjoo e suor frio no calor",
    "dor no braço esquerdo, quero agendar ortopedista",
])
def test_s26_sem_o_acompanhante_ou_com_outro_braco_nao_aciona(frase):
    assert tipo_de_emergencia(frase) is None


def test_s26_nao_mudou_os_ids_existentes_nem_a_crise():
    import src.core.emergencia as e

    assert [i for i, _ in e._PADROES] == [f"S{n:02d}" for n in range(1, 22)]
    assert analisar_emergencia("quero me matar") == ("crise", "C01")
    assert analisar_emergencia("falta de ar") == ("saude", "S04")


def test_o_corpus_foi_ajustado_vendo_as_frases_e_o_readme_diz_que_nao_mede_a_taxa_de_acerto():
    from pathlib import Path

    raiz = Path(__file__).resolve().parents[1]
    readme = " ".join((raiz / "README.md").read_text(encoding="utf-8").split())
    assert "foi ajustado vendo as frases" in readme and "NÃO mede a taxa de acerto fora dele" in readme


def test_onboarding_pede_o_aviso_de_emergencia_no_perfil_comercial_do_whatsapp():
    from pathlib import Path

    raiz = Path(__file__).resolve().parents[1]
    onboarding = (raiz / "ONBOARDING_CLIENTE.md").read_text(encoding="utf-8")
    parte_do_cliente = onboarding[onboarding.index("## Parte A"):onboarding.index("## Parte B")]
    assert "perfil comercial do WhatsApp" in parte_do_cliente
    assert "Este canal não atende emergências. Em caso de urgência, ligue 192 (SAMU)." in parte_do_cliente
