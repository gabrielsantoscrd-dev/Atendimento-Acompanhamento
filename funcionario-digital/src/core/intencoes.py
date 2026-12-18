"""
Travas de INTENÇÃO decididas por código, sem IA (como a trava de emergência), para o princípio
"ação prometida = ação executada". Testado com o modelo real, o modelo às vezes PROMETE ("vou te passar para um
atendente", "já atualizei seu pedido") sem chamar a ferramenta; o prompt já proíbe isso e o modelo ignora.

1. detectar_pedido_de_pessoa (P01...): o cliente PEDE para falar com uma pessoa, um atendente, o dono, a equipe...
   O agente registra o escalonamento, avisa o dono e responde com uma mensagem fixa, sem chamar a IA.
2. detectar_promessa_da_resposta (E01...): a RESPOSTA do modelo promete encaminhamento ou atualização. Se nenhuma
   ferramenta de escalonamento foi chamada no turno, o agente executa o escalonamento por código.
3. detectar_mudanca_de_preferencia (M01): o cliente com agendamento JÁ solicitado muda o dia/turno/hora; o agente
   garante por código que o pedido existente foi atualizado.

Estão neste módulo (src/core, ao lado de emergencia.py) porque reutilizam a MESMA normalização da trava de emergência
(minúsculas e sem acentos). São listas de PALAVRAS-CHAVE, em português, sem contexto da conversa: recurso de melhor
esforço, não uma garantia. Cada padrão tem um identificador curto e estável; o log traz só o identificador, nunca o
texto. Não reordene nem renumere.
"""

import re

from src.core.emergencia import _normalizar


def _como_texto(mensagem) -> str:
    return _normalizar(mensagem if isinstance(mensagem, str) else " ".join(
        i.get("text", "") if isinstance(i, dict) else str(i) for i in (mensagem or [])))


# ---------------------------------------------------------------------------
# 1. Pedido do cliente para falar com uma pessoa
# ---------------------------------------------------------------------------

# "pessoa física/jurídica" não é pedido; o alvo precisa ser quem atende
_ALVO = (r"(?:pessoa(?! (?:fisica|juridica))|humano|humana|atendente|alguem(?: d[ao] equipe| ai| aqui)?|gerente|dono|dona|"
         r"responsavel|vendedor|vendedora|funcionario|funcionaria|equipe)")
_ARTIGO = r"(?:um |uma |o |a |os |as |alguma |algum |pro |pra |para (?:um |uma |o |a )?)?"
# na lacuna entre o verbo e o alvo não podem aparecer parentes/amigos nem palavras de "saber sobre" ("falar com minha
# esposa", "quero saber sobre a equipe")
_IMPEDE = (r"(?:esposa|esposo|marido|mulher|mae|pai|filho|filha|irmao|irma|amigo|amiga|namorado|namorada|avo|tio|tia|"
           r"primo|prima|sogro|sogra|vizinho|vizinha|colega|patrao|chefe|sobre|saber|informacao|informacoes|conhecer|contato)")
_LACUNA = rf"(?:(?!{_IMPEDE}\b)\w+ ){{0,3}}"

_PADROES_DE_PESSOA = [(i, re.compile(p)) for i, p in (
    # "falar com uma pessoa", "conversar com o dono", "ser atendido por um humano"
    ("P01", rf"\b(?:falar|fala|conversar|conversa|trocar uma ideia|ser atendid[oa]|atendimento) (?:com|por|de|do|da) {_ARTIGO}{_ALVO}\b"),
    # "quero um atendente", "preciso de um humano", "me passa para o dono", "pode me passar para a equipe", "chama um gerente"
    ("P02", rf"\b(?:quero|queria|preciso|precisava|precisamos|gostaria|pode(?:ria)? (?:me )?(?:passar|chamar|transferir|encaminhar)|"
            rf"(?:me )?pass(?:a|e|ar)|chama|chame|chamar|(?:me )?transfere|(?:me )?transfira|(?:me )?encaminha|(?:me )?encaminhe)"
            rf"(?: de| do| da)? {_LACUNA}{_ARTIGO}{_ALVO}\b"),
    # "tem alguém aí?", "tem alguma pessoa para me atender?", "tem algum atendente disponível?"
    ("P03", r"\btem (?:alguem|alguma pessoa|algum atendente|algum humano|gente) "
            r"(?:ai|aqui|ae|online|disponivel|livre|para me (?:atender|ajudar)|pra me (?:atender|ajudar)|que (?:possa )?me (?:atender|ajudar))\b"
            r"|\btem (?:alguem|gente)\W*$"),
    # "atendimento humano", "pessoa de verdade"
    ("P04", r"\b(?:atendimento|atendente) humano\b|\b(?:pessoa|humano|atendente|gente) (?:de verdade|real)\b"),
)]
# negação logo antes ("não quero falar com uma pessoa") ou marcador de passado ("ontem eu quis falar com o gerente")
_NEGACAO = re.compile(r"\b(?:nao|nem|sem)(?: \w+){0,3} (?:falar|conversar|quero|preciso|precisa|queria|precisar|chamar)\b")
_PASSADO = re.compile(r"\b(?:ontem|anteontem|semana passada|mes passado|ano passado|da outra vez|quando fui)\b")


def detectar_pedido_de_pessoa(texto) -> str | None:
    """Identificador (P01...) se a mensagem PEDE para falar com uma pessoa; None para relato no passado, terceira
    pessoa ("o atendente foi educado"), "pessoa física/jurídica" e falar com parente ou amigo. Nunca levanta exceção."""
    try:
        normalizado = _como_texto(texto)
        for identificador, padrao in _PADROES_DE_PESSOA:
            achado = padrao.search(normalizado)
            if not achado:
                continue
            antes = normalizado[max(0, achado.start() - 40):achado.end()]
            if _NEGACAO.search(antes) or _PASSADO.search(antes):
                continue
            return identificador
    except Exception:
        return None
    return None


# ---------------------------------------------------------------------------
# 2. Promessa na RESPOSTA do modelo
# ---------------------------------------------------------------------------

# promessa de ENCAMINHAMENTO ou de aviso à equipe (exige que escalar_para_humano tenha sido chamada no turno)
_PADROES_DE_PROMESSA = [(i, re.compile(p)) for i, p in (
    ("E01", r"\bvou te passar\b|\bja te passei\b|\bvou (?:te )?passar (?:seu caso|sua duvida|voce)\b"),
    ("E02", r"\bpass(?:ar|ando) (?:\w+ ){0,4}?(?:para|pra|pro|ao) (?:um |uma |o |a )?(?:\w+ )?(?:atendente|pessoa|humano|equipe|gerente|dono|responsavel)\b"),
    ("E03", r"\bvou (?:te )?chamar (?:alguem|um atendente|uma pessoa|o responsavel|o dono|o gerente|a equipe)\b|\bvou pedir (?:para|pra) (?:alguem|uma pessoa)\b"
            r"|\bchamando (?:alguem|um atendente|uma pessoa|o dono|a equipe|o gerente)\b"),
    ("E04", r"\buma pessoa (?:da (?:nossa )?equipe )?(?:vai|ira|ja vai)\b"),
    ("E05", r"\b(?:a |nossa |a nossa )equipe (?:vai|ira|ja)\b"),
    ("E06", r"\bja (?:avisei|encaminhei|passei)\b|\bpassei o recado\b"),
    ("E07", r"\bte (?:chamam|retornam|respondem|ligam)\b|\bte chama(?! (?:a )?atencao)\b|\bvao (?:entrar em contato|te chamar|te retornar|te responder|te ligar)\b"
            r"|\b(?:alguem|ela|ele|eles|elas) (?:ja )?(?:vai|vao) te (?:chamar|ligar|responder|retornar)\b|\balguem te (?:chama|liga|responde|retorna)\b"),
    # gerúndio: "já tô te transferindo", "tô passando o seu contato" (acrescentado depois do teste com o modelo real)
    ("E09", r"\b(?:transferindo|encaminhando) (?:voce|o seu|seu|sua|a sua)\b|\bte (?:transferindo|encaminhando|passando)\b"
            r"|\b(?:passando|encaminhando|transferindo) (?:o |a )?(?:seu|sua) (?:contato|caso|pedido|duvida|solicitacao|atendimento)\b"),
    # "vou avisar a equipe para atualizar seu pedido" (acrescentado depois do teste com o modelo real)
    ("E10", r"\b(?:vou|to|estou) (?:te )?(?:avisar|avisando|acionar|acionando|notificar|notificando) (?:a |nossa |a nossa |o )?(?:equipe|gerente|dono|responsavel|atendente)\b"),
    # "vou te encaminhar direto para a equipe" (acrescentado depois do teste com o modelo real)
    ("E11", r"\bvou (?:te |lhe )?(?:encaminhar|transferir)\b"),
)]
# promessa de REGISTRO ("já anotei", "já atualizei"): basta qualquer ferramenta que registra (lead, qualificação, escalonamento)
_PADROES_DE_REGISTRO = [("E08", re.compile(r"\bja (?:anotei|atualizei|registrei)\b"))]


def detectar_promessa_da_resposta(resposta) -> tuple[str, str] | None:
    """(identificador, tipo) se a resposta do modelo promete encaminhamento ("encaminhamento": E01 a E07 e E09 a E11) ou registro
    ("registro": E08). Encaminhamento tem prioridade. Nunca levanta exceção."""
    try:
        normalizado = _como_texto(resposta)
        for identificador, padrao in _PADROES_DE_PROMESSA:
            if padrao.search(normalizado):
                return identificador, "encaminhamento"
        for identificador, padrao in _PADROES_DE_REGISTRO:
            if padrao.search(normalizado):
                return identificador, "registro"
    except Exception:
        return None
    return None


# ---------------------------------------------------------------------------
# 3. Mudança de preferência de um agendamento já solicitado
# ---------------------------------------------------------------------------

# marcador de mudança E referência a turno/dia/hora na mesma mensagem ("na verdade pode ser à tarde")
_MARCADOR_DE_MUDANCA = re.compile(
    r"\b(?:na verdade|mudei de ideia|prefiro|seria melhor|trocar|mudar|remarcar|em vez|ao inves|"
    r"pode ser(?! que\b)|melhor (?:de|a|ao|no|na|pela|pelo))\b"
)
_REFERENCIA_DE_TEMPO = re.compile(
    r"\b(?:manha|tarde|noite|madrugada|cedo|amanha|hoje|segunda|terca|quarta|quinta|sexta|sabado|domingo|"
    r"semana|\d{1,2} ?h|\d{1,2}:\d{2}|\d{1,2} horas?)\b"
)


def detectar_mudanca_de_preferencia(mensagem) -> str | None:
    """"M01" se a mensagem muda a preferência de dia/turno/hora (marcador de mudança + referência de tempo)."""
    try:
        texto = _como_texto(mensagem)
        if _MARCADOR_DE_MUDANCA.search(texto) and _REFERENCIA_DE_TEMPO.search(texto):
            return "M01"
    except Exception:
        return None
    return None
