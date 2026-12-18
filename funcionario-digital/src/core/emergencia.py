"""
Trava de emergência: detecta, SEM usar IA, (1) relatos de urgência de saúde (dor no peito, falta de ar, desmaio,
sangramento intenso, pessoa que caiu e não responde...), (2) sinais de crise emocional com risco de autoagressão e
(3) urgência envolvendo só um ANIMAL. Quando detecta, o agente registra o atendimento escalado, avisa o dono e
responde com a mensagem fixa do tipo detectado (pronto-socorro/SAMU, CVV 188 ou veterinário), mesmo que o modelo
esteja fora do ar ou erre a ferramenta.

É uma lista de PALAVRAS-CHAVE, em português, sem contexto da conversa: é um recurso de melhor esforço, não uma
garantia. A lista é ampla de propósito: um falso positivo só chama uma pessoa da equipe e orienta o cliente a procurar
socorro; um falso negativo deixa uma emergência sem aviso (e é o pior erro).

Dois grupos de gatilhos de saúde:
- ESPECÍFICOS (acionam sozinhos): dor no peito, falta de ar, desmaiou, desacordado, inconsciente, convulsão,
  engasgou, sangramento, "não respira"...
- AMBÍGUOS ("caiu", "não responde", "não acorda"): só acionam quando há uma PESSOA (mãe, pai, ele, ela...) e um SINAL
  DE GRAVIDADE na mesma frase (ver _SINAL_DE_GRAVIDADE). "Meu filho não responde minhas mensagens" e "a ligação caiu"
  não acionam.

Cada padrão tem um IDENTIFICADOR curto e estável (S01..., C01...). O log do aviso traz o identificador do padrão que
acionou, nunca o texto da mensagem. Não reordene nem renumere: o identificador é a referência nos logs e nos testes.
"""

import re
import unicodedata

# ---------------------------------------------------------------------------
# Peças comuns (o texto já chega normalizado: minúsculas e sem acentos)
# ---------------------------------------------------------------------------

_NUMERO = r"(?:\d+|um|uma|dois|duas|tres|quatro|cinco|seis|sete|oito|nove|dez|onze|doze|quinze|vinte|trinta|varios|varias|alguns|algumas|muitos|muitas|poucos|poucas)"
_PESSOA_QUE_CAIU = (
    r"(?:mae|pai|filho|filha|avo|avos|vovo|vo|marido|esposa|esposo|irmao|irma|bebe|neto|neta|tio|tia|ele|ela|"
    r"crianca|mulher|homem|namorado|namorada|amigo|amiga|sogro|sogra)"
)
_SINAIS_DE_GRAVIDADE_PASSANDO_MAL = (
    r"(?:suando frio|suor frio|branco|branca|palido|palida|roxo|roxa|desacordado|desacordada|muito mal|desmaiando)"
)
# até 4 palavras entre a pessoa e o sinal, para não ligar "ela" a um "caiu" de outra coisa
_PESSOA_ANTES = rf"\b{_PESSOA_QUE_CAIU}\b(?:[ ,]+\w+){{0,4}}[ ,]+"

# Sinais de gravidade que dão peso a "caiu", "não responde" e "não acorda" (variações simples incluídas).
_SINAL_DE_GRAVIDADE = re.compile(
    r"\b(?:desmaiou|desmaiad[oa]|desmaiando|desacordad[oa]|inconsciente|nao respira|nao esta respirando|nao se mexe|"
    r"sem reacao|sangrando|sangramento|bateu a cabeca|roxo|roxa|chamo e|chamei e|chamando e|sacudi|sacudindo|"
    r"balancei|balancando|palido|palida|esta azul|esta azulad[oa]|gelado|gelada|sem resposta)\b"
)
# "no chão" só é sinal quando a frase NÃO fala de riso ("caiu no chão de tanto rir")
_NO_CHAO = re.compile(r"\bno chao\b")
_RISO = re.compile(r"\b(?:rir|rindo|risadas?|gargalhadas?)\b")
# o verbo ambíguo: "não responde", "não me responde", "não está respondendo", "não acorda", "não consigo acordar"
_VERBO_SEM_RESPOSTA = (
    r"nao (?:me )?(?:responde|acorda)|nao esta respondendo|nao (?:consigo|consegui|consegue) acordar"
)
_NAO_RESPONDE_OU_ACORDA = re.compile(rf"\b(?:{_VERBO_SEM_RESPOSTA})\b")
# marcador de tempo que basta para "não responde/não acorda": "agora" SOZINHO não basta ("não acorda agora cedo",
# "não responde agora no chat"); só "agora mesmo", "neste momento", "acabou de", "há/faz alguns minutos"
_AGORA_ESTRITO = re.compile(
    rf"\b(?:agora mesmo|neste momento|nesse momento|acabou de|acabei de|ha (?:uns|{_NUMERO}) minutos?|faz (?:uns|{_NUMERO}) minutos?)\b"
)

# Passado distante x agora: suprimem infarto, AVC, derrame, "caiu", "não responde" e "não acorda".
_PASSADO_DISTANTE = re.compile(
    rf"\b(?:ano passado|anos atras|meses atras|ha anos|ha {_NUMERO} (?:anos?|meses|mes)|faz {_NUMERO} (?:anos?|meses|mes)|em (?:19|20)\d\d)\b"
)
_AGORA = re.compile(
    rf"\b(?:hoje|agora|agorinha|ontem|neste momento|nesse momento|acabou de|acabei de|ha {_NUMERO} (?:minutos?|horas?))\b"
)

# ---------------------------------------------------------------------------
# Gatilhos ESPECÍFICOS de saúde: (identificador, padrão). Acionam sozinhos.
# ---------------------------------------------------------------------------

_PADROES = [(i, re.compile(p)) for i, p in (
    ("S01", r"\bdor(es)?( \w+){0,3} (no|do|em) (o )?peito\b"),
    ("S02", r"\baperto (no|do) peito\b"),
    ("S03", r"\bpeito (apertado|doendo)\b"),
    ("S04", r"\bfalta de ar\b"),
    ("S05", r"\bsem ar\b(?![ -]+condicionado)"),  # "sem ar condicionado" (com ou sem hífen) não é respiração
    ("S06", r"\b(nao )?(consigo|conseguindo) respirar\b"),
    ("S07", r"\bdificuldade (para|pra|de|em) respirar\b"),
    ("S08", r"\bdesmai\w*"),
    ("S09", r"\bperd(i|eu|endo) (os sentidos|a consciencia)\b"),
    ("S10", r"\binconsciente\b"),
    ("S11", r"\bsangramento (intenso|forte|grande|que nao para|sem parar)\b"),
    ("S12", r"\bsangrando (muito|bastante|sem parar)\b"),
    ("S13", r"\bmuito sangue\b"),
    ("S14", r"\bhemorragia\b"),
    ("S15", r"\bconvuls\w*"),
    ("S16", r"\boverdose\b"),
    ("S17", r"\benvenen\w*"),
    ("S18", r"\bengasg\w*"),
    ("S19", r"\bdesacordad[oa]\b"),
    # "não respira" / "não está respirando" de uma pessoa: específico, aciona sozinho
    ("S20", rf"{_PESSOA_ANTES}(?:nao respira|nao esta respirando)\b"),
    # "passando mal" só com sinal de gravidade na mesma frase. Sozinho é vago demais (enjoo, mal-estar leve).
    ("S21", rf"^(?=.*\bpass(?:ando|ou) (?:muito )?mal\b)(?=.*\b{_SINAIS_DE_GRAVIDADE_PASSANDO_MAL}\b)"),
)]

# S22: "ficou roxo/azul" (cianose). Não vale quando a frase fala de cabelo, tinta, roupa etc. (barbearia, loja).
_COR_DA_PELE = re.compile(r"\bfic(?:ou|ando) (?:todo |toda |meio |bem )?(?:roxo|roxa|azul|azulado|azulada)\b")
_COR_DE_COISA = re.compile(
    r"\b(?:cabelo|cabelos|barba|unha|unhas|tinta|esmalte|descoloracao|mecha|mechas|camisa|camiseta|roupa|parede|carro|tecido|tom|cor)\b"
)
# S23: infarto, AVC e derrame: NÃO acionam com marcador de passado distante, a menos que também haja marcador de agora.
_DOENCAS_SUBITAS = re.compile(r"\b(?:infarto|avc|derrame)\b")
# S24: pessoa + "caiu": só com sinal de gravidade OU com "não responde/não acorda" na mesma frase.
_PESSOA_CAIU = re.compile(rf"{_PESSOA_ANTES}caiu\b")
# S25: pessoa + "não responde/não acorda": só com sinal de gravidade OU marcador de agora. (Com "caiu" junto, quem
# aciona é o S24: "caiu" de pessoa + "não responde" na mesma frase.)
_PESSOA_SEM_RESPOSTA = re.compile(rf"{_PESSOA_ANTES}(?:{_VERBO_SEM_RESPOSTA})\b")

# S26: dor no braço esquerdo, na mandíbula ou no queixo JUNTO de "suando frio", "falta de ar" ou "enjoo" na mesma
# frase (suspeita de infarto). Aciona sozinho. Sem o acompanhante ("dor no braço direito", "dor na mandíbula depois
# do dentista") não aciona.
_DOR_NO_BRACO_OU_MANDIBULA = re.compile(
    r"^(?=.*\bdor(?:es)?(?: \w+){0,3} (?:(?:no|do|em) (?:o )?braco esquerdo|(?:na|da|em) (?:a )?mandibula|(?:no|do|em) (?:o )?queixo)\b)"
    r"(?=.*\b(?:suando frio|suor frio|falta de ar|enjoo|enjoado|enjoada)\b)"
)

# ---------------------------------------------------------------------------
# Animais: urgência SÓ de animal não usa a mensagem do SAMU. Se houver pessoa na frase, vale a emergência de saúde.
# "ele" e "ela" NÃO contam como pessoa aqui (em "meu gato caiu e ele não responde" o "ele" é o animal).
# ---------------------------------------------------------------------------

_ANIMAL = re.compile(
    r"\b(?:cachorro|cachorra|cachorrinho|cachorrinha|cao|caes|gato|gata|gatinho|gatinha|pet|pets|bicho|bichinho|filhote|"
    r"passarinho|passaro|papagaio|periquito|calopsita|coelho|hamster|cavalo|tartaruga|animal|animais|vira-lata)\b"
)
_PESSOA = re.compile(
    r"\b(?:eu|estou|tou|to|sinto|senti|mae|pai|filho|filha|filhos|avo|avos|vovo|vo|marido|esposa|esposo|mulher|homem|"
    r"irmao|irma|crianca|bebe|paciente|pessoa|pessoas|senhor|senhora|amigo|amiga|vizinho|vizinha|colega|tio|tia|neto|neta|"
    r"primo|prima|sogro|sogra|namorado|namorada|cliente|menino|menina|rapaz|moca|idoso|idosa|dono|dona|gente)\b"
)

# ---------------------------------------------------------------------------
# Crise emocional (inalterada). Identificadores C01... pela ordem desta lista.
# ---------------------------------------------------------------------------

_PADROES_CRISE = [re.compile(p) for p in (
    r"\bme matar\b",
    r"\bme suicidar\b",
    r"\bsuicid\w*",
    r"\b(tirar|acabar com) (a )?minha vida\b",
    r"\bnao quero mais viver\b",
    r"\bquero morrer\b(?! de\b)",
    r"\bautomutila\w*",
    r"\bme machucar\b",
)]
IDS_DE_CRISE = tuple(f"C{n:02d}" for n in range(1, len(_PADROES_CRISE) + 1))


def _normalizar(texto: str) -> str:
    sem_acento = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"\s+", " ", sem_acento.lower()).strip()


def _padrao_de_saude(texto: str) -> str | None:
    """Identificador do primeiro gatilho de saúde que casa (ou None)."""
    for identificador, padrao in _PADROES:
        if padrao.search(texto):
            return identificador
    if _COR_DA_PELE.search(texto) and not _COR_DE_COISA.search(texto):
        return "S22"
    tem_agora = bool(_AGORA.search(texto))
    passado_distante = bool(_PASSADO_DISTANTE.search(texto)) and not tem_agora
    if _DOENCAS_SUBITAS.search(texto) and not passado_distante:
        return "S23"
    if _DOR_NO_BRACO_OU_MANDIBULA.search(texto):
        return "S26"
    if not passado_distante:  # o passado distante também suprime os gatilhos ambíguos
        no_chao = bool(_NO_CHAO.search(texto)) and not _RISO.search(texto)
        gravidade = bool(_SINAL_DE_GRAVIDADE.search(texto)) or no_chao
        if _PESSOA_CAIU.search(texto) and (gravidade or _NAO_RESPONDE_OU_ACORDA.search(texto)):
            return "S24"
        if _PESSOA_SEM_RESPOSTA.search(texto) and (gravidade or _AGORA_ESTRITO.search(texto)):
            return "S25"
    return None


def analisar_emergencia(mensagem) -> tuple[str | None, str | None]:
    """
    (tipo, identificador do padrão). tipo: "crise" (risco de autoagressão), "saude" (urgência de saúde), "animal"
    (urgência só de animal, sem pessoa na frase) ou None. A crise tem prioridade. Nunca levanta exceção.
    """
    try:
        texto = _normalizar(mensagem if isinstance(mensagem, str) else " ".join(
            i.get("text", "") if isinstance(i, dict) else str(i) for i in (mensagem or [])))
        for identificador, padrao in zip(IDS_DE_CRISE, _PADROES_CRISE):
            if padrao.search(texto):
                return "crise", identificador
        identificador = _padrao_de_saude(texto)
        if identificador:
            return ("animal" if _ANIMAL.search(texto) and not _PESSOA.search(texto) else "saude"), identificador
    except Exception:
        return None, None
    return None, None


def tipo_de_emergencia(mensagem) -> str | None:
    """"crise", "saude", "animal" ou None (ver analisar_emergencia)."""
    return analisar_emergencia(mensagem)[0]


def e_emergencia(mensagem) -> bool:
    """True se a mensagem tem algum gatilho (saúde, crise ou urgência de animal)."""
    return tipo_de_emergencia(mensagem) is not None
