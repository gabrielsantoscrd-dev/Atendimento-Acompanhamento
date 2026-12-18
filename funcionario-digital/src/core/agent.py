"""
Agente orquestrador: ponto de entrada único que recebe uma mensagem,
classifica com o router, e despacha para o módulo de negócio certo.

Este é o "cérebro" que você chamaria a partir da API ou de um webhook
(ex: mensagem recebida do WhatsApp).
"""

import os
from src.config.business_config import (
    MENSAGEM_CRISE, MENSAGEM_EMERGENCIA, MENSAGEM_LIMITE_DIARIO, MOTIVO_LIMITE_DIARIO, MOTIVO_LIMITE_DIARIO_INSTANCIA, MENSAGEM_PEDIDO_DE_PESSOA, MENSAGEM_URGENCIA_ANIMAL, MOTIVO_AGENDAMENTO, MOTIVO_CRISE,
    MOTIVO_EMERGENCIA, MOTIVO_ENCAMINHAMENTO_PROMETIDO, MOTIVO_PEDIDO_DE_PESSOA, MOTIVO_URGENCIA_ANIMAL,
)
from src.core.auth import contato_eh_dono
from src.core.emergencia import analisar_emergencia
from src.core.limite_diario import (
    ja_alertou_a_instancia_hoje, ja_avisou_o_contato_hoje, ja_respondeu_pedido_de_pessoa_hoje, limite_excedido,
)
from src.core.intencoes import detectar_mudanca_de_preferencia, detectar_pedido_de_pessoa, detectar_promessa_da_resposta
from src.core.router import URGENCIA_NENHUMA, classificar
from src.modules.atendimento import handler as atendimento_handler
from src.modules.vendas import qualification as vendas_handler
from src.modules.financeiro import categorizer as financeiro_handler
from src.tools.campaign_tracking import resolver_origem_campanha
from src.tools.conversation_history import carregar_historico, salvar_turno, contar_mensagens_recentes
from src.tools.escalate import escalar_para_humano, escalar_para_humano_do_remetente
from src.tools.ficha_contato import agendamento_pendente, atualizar_ficha, registrar_urgencia, sanitizar_campo
from src.tools.notifications import notificar_escalonamento, notificar_falha_sistema, notificar_limite_da_instancia
from src.db.models import Lead
from src.logs.logger import identificador_conversa, logger

MENSAGEM_FALLBACK = (
    "Desculpa, tivemos uma instabilidade momentânea aqui. Já avisei nossa "
    "equipe e alguém vai te responder em breve."
)

MENSAGEM_RATE_LIMIT = (
    "Recebi várias mensagens suas rapidinho! Me dá só um minuto pra "
    "processar direitinho e te respondo em seguida 🙂"
)

# limite de mensagens por contato numa janela de 60s, antes de pedir pra
# esperar — protege contra custo de IA descontrolado em caso de spam/abuso
LIMITE_MENSAGENS_POR_MINUTO = int(os.getenv("RATE_LIMIT_MENSAGENS_POR_MINUTO", "10"))

# identificador de origem no log quando quem acionou a urgência foi o MODELO (o roteador), não um padrão de palavras
ORIGEM_DA_URGENCIA_DO_MODELO = {"saude": "M-S", "crise": "M-C", "animal": "M-A"}


def processar_mensagem(db, mensagem: str, canal: str = "chat", contato: str | None = None) -> dict:
    """
    Ponto de entrada principal do funcionário digital.

    Args:
        db: sessão do banco de dados (SQLAlchemy Session)
        mensagem: texto recebido do usuário
        canal: origem da mensagem (whatsapp, site, chat, etc.)
        contato: identificador do remetente (ex: número de telefone) — usado
            para manter memória de conversa entre mensagens, limitar taxa de
            uso e notificar o dono do negócio em caso de escalonamento

    Returns:
        dict com a resposta e metadados (módulo usado, escalonamento, etc.)
        SEMPRE retorna uma "resposta" utilizável, mesmo em caso de falha
        interna ou limite de taxa — o cliente final nunca fica sem nenhuma
        resposta.
    """
    # trava de emergência: ANTES do limite de taxa e da IA. Registra o atendimento escalado (o que também avisa
    # o dono) e responde com a mensagem fixa de pronto-socorro/SAMU; não depende de o modelo acertar a ferramenta
    tipo, padrao = analisar_emergencia(mensagem)
    if tipo:
        return _atender_emergencia(db, mensagem, contato, tipo, padrao)

    # teto DIÁRIO de respostas (por contato e por instância): ANTES do pedido de pessoa e da IA. O dono nunca é limitado.
    # Passou do limite: uma única resposta fixa por contato no dia e, depois, silêncio. A primeira resposta fixa de
    # pedido de pessoa do dia continua sendo enviada. Emergência e crise já responderam acima e nunca são bloqueadas.
    qual_limite = _limite_que_bloqueia(db, mensagem, contato)
    if qual_limite:
        return atender_limite_diario(db, mensagem, contato, qual_limite)

    # pedido para falar com uma PESSOA (depois da emergência, ANTES do limite de taxa e da IA): por código, sem IA (o modelo às vezes promete encaminhar sem chamar a ferramenta).
    # O dono não é cliente: a mensagem dele segue o fluxo normal.
    if not (contato and contato_eh_dono(contato)):
        padrao_de_pessoa = detectar_pedido_de_pessoa(mensagem)
        if padrao_de_pessoa:
            return _atender_pedido_de_pessoa(db, mensagem, contato, padrao_de_pessoa)

    # proteção contra abuso/custo descontrolado: se esse contato mandou
    # mensagens demais na última janela de tempo, não chama a IA de novo
    if contato and contar_mensagens_recentes(db, contato, segundos=60) >= LIMITE_MENSAGENS_POR_MINUTO:
        logger.warning(f"Rate limit atingido para a conversa {identificador_conversa(contato)}")
        return {"resposta": MENSAGEM_RATE_LIMIT, "modulo": "rate_limit", "escalado": False}

    try:
        # o histórico (ainda sem esta mensagem) dá contexto ao roteador: "pode fechar, confirmo" segue as vendas
        categoria = classificar(mensagem, carregar_historico(db, contato) if contato else None)

        # SEGUNDA CAMADA de urgência: a classificação do roteador (mesma chamada, sem chamada extra). Só chega aqui se a
        # trava de palavras não acionou e o contato não estourou o limite por minuto nem o teto diário (esses seguem só
        # com a primeira camada). O dono não é afetado. Executa EXATAMENTE o caminho da trava de palavras.
        urgencia = getattr(categoria, "urgencia", URGENCIA_NENHUMA)  # uma str comum (testes) não traz urgência
        if urgencia != URGENCIA_NENHUMA and not (contato and contato_eh_dono(contato)):
            return _atender_emergencia(db, mensagem, contato, urgencia, ORIGEM_DA_URGENCIA_DO_MODELO[urgencia])
        if categoria == "financeiro" and not contato_eh_dono(contato):
            categoria = "atendimento"  # financeiro é só do dono; para os demais contatos, atendimento comum

        # detecção de tag de campanha (#codigo) na mensagem — dado estruturado,
        # não depende da IA interpretar a conversa, então é confiável mesmo se
        # o cliente final editar o texto pré-preenchido do anúncio
        origem_detectada = resolver_origem_campanha(mensagem)

        if categoria == "atendimento":
            resultado = atendimento_handler.processar_pergunta(db, mensagem, canal=canal, contato=contato)
        elif categoria == "vendas":
            resultado = vendas_handler.processar_mensagem(db, mensagem, contato=contato)
        elif categoria == "financeiro":
            resultado = financeiro_handler.categorizar(db, mensagem, contato=contato)
        else:
            resultado = {"resposta": "Não consegui entender sua mensagem, pode reformular?"}

        # se um lead foi registrado nesse turno e detectamos uma tag de campanha
        # confiável, sobrescrevemos a origem/campanha decidida pela IA pelo dado
        # estruturado — isso garante que o rastreamento não depende do jeito
        # que o cliente final escreveu a mensagem
        if origem_detectada and resultado.get("lead_id"):
            lead = db.query(Lead).filter(Lead.id == resultado["lead_id"]).first()
            if lead:
                lead.origem = origem_detectada["origem"]
                lead.campanha = origem_detectada["campanha"]
                db.commit()
                resultado["origem_detectada_automaticamente"] = True

        resultado["modulo"] = categoria
        acoes = resultado.pop("acoes", [])  # ferramentas deste turno: só para a ficha, não vão no resultado
        acoes = _garantir_atualizacao_do_agendamento(db, mensagem, contato, categoria, acoes)
        acoes = _garantir_encaminhamento_prometido(db, mensagem, contato, categoria, resultado, acoes)

        # salva o turno completo no histórico — centralizado aqui (em vez de
        # em cada módulo) pra evitar duplicação e garantir que TODO tipo de
        # mensagem entra na contagem de rate limit, não só atendimento/vendas
        if contato:
            salvar_turno(db, contato, "user", mensagem)
            salvar_turno(db, contato, "assistant", resultado.get("resposta", ""))
            # ficha do contato: por CÓDIGO, sem IA, só em mensagem processada com sucesso (não cria ficha para o dono)
            try:
                atualizar_ficha(db, contato, categoria, acoes)
            except Exception as exc:  # a ficha é apoio: nunca derruba a resposta
                db.rollback()
                logger.error(f"Falha ao atualizar a ficha do contato {identificador_conversa(contato)}: {type(exc).__name__}")

        # avisa o dono do negócio proativamente quando algo é escalado —
        # sem isso, ele só saberia olhando o dashboard manualmente
        if resultado.get("escalado"):
            notificar_escalonamento(mensagem, contato)

        return resultado

    except Exception as exc:
        # rede de segurança: qualquer falha inesperada (IA fora do ar, cota
        # esgotada, bug) não pode deixar o cliente sem NENHUMA resposta.
        # Loga o erro, avisa o dono, e devolve uma mensagem de fallback.
        logger.error(f"Falha ao processar mensagem da conversa {identificador_conversa(contato)}: {type(exc).__name__}")
        notificar_falha_sistema(str(exc))
        return {"resposta": MENSAGEM_FALLBACK, "modulo": "erro", "escalado": True}


def _atender_emergencia(db, mensagem, contato: str | None, tipo: str = "saude", padrao: str | None = None) -> dict:
    # (motivo gravado, mensagem ao cliente, tipo do alerta ao dono). Animal: escalonamento e alerta COMUNS, nunca os de emergência
    motivo, resposta, tipo_alerta = {
        "crise": (MOTIVO_CRISE, MENSAGEM_CRISE, "crise"),
        "animal": (MOTIVO_URGENCIA_ANIMAL, MENSAGEM_URGENCIA_ANIMAL, "escalonamento"),
    }.get(tipo, (MOTIVO_EMERGENCIA, MENSAGEM_EMERGENCIA, "emergencia"))
    # só o TIPO e o identificador do padrão que acionou (ex.: S24), nunca o texto da mensagem
    logger.warning(f"Possível emergência ({tipo}, padrão {padrao or '-'}) na conversa {identificador_conversa(contato)}: escalando.")
    texto = mensagem if isinstance(mensagem, str) else str(mensagem)
    try:
        # grava o motivo fixo e avisa o dono com o alerta próprio (emergência ou crise), chaveado pela conversa
        escalar_para_humano(db, {"motivo": motivo, "pergunta_original": texto[:500]}, remetente=contato,
                            tipo_alerta=tipo_alerta)
    except Exception as exc:  # a orientação ao cliente sai mesmo se o registro falhar; o dono é avisado do problema
        db.rollback()
        logger.error(f"Falha ao registrar a emergência da conversa {identificador_conversa(contato)}: {type(exc).__name__}")
        notificar_falha_sistema()
    if contato:
        try:
            salvar_turno(db, contato, "user", texto)
            salvar_turno(db, contato, "assistant", resposta)
            registrar_urgencia(db, contato, tipo)  # só o código do assunto e a situação, nunca detalhe
        except Exception as exc:
            db.rollback()
            logger.error(f"Falha ao salvar o histórico da emergência: {type(exc).__name__}")
    return {"resposta": resposta, "modulo": "emergencia", "escalado": True}


def _atender_pedido_de_pessoa(db, mensagem, contato: str | None, padrao: str) -> dict:
    """Pedido para falar com uma pessoa: registra o escalonamento (que avisa o dono) e responde com a mensagem fixa."""
    logger.warning(f"Pedido para falar com uma pessoa (padrão {padrao}) na conversa {identificador_conversa(contato)}: escalando.")
    entrada = {"motivo": MOTIVO_PEDIDO_DE_PESSOA,
               "pergunta_original": sanitizar_campo(mensagem if isinstance(mensagem, str) else str(mensagem), 500) or MOTIVO_PEDIDO_DE_PESSOA}
    acoes = []
    try:
        acoes.append({"ferramenta": "escalar_para_humano", "input": entrada,
                      "resultado": escalar_para_humano_do_remetente(db, entrada, contato)})
    except Exception as exc:  # o cliente recebe a resposta mesmo se o registro falhar; o dono é avisado do problema
        db.rollback()
        logger.error(f"Falha ao registrar o pedido de pessoa da conversa {identificador_conversa(contato)}: {type(exc).__name__}")
        notificar_falha_sistema()
    if contato:
        try:
            salvar_turno(db, contato, "user", mensagem if isinstance(mensagem, str) else str(mensagem))
            salvar_turno(db, contato, "assistant", MENSAGEM_PEDIDO_DE_PESSOA)
            atualizar_ficha(db, contato, "atendimento", acoes)
        except Exception as exc:
            db.rollback()
            logger.error(f"Falha ao salvar o histórico do pedido de pessoa: {type(exc).__name__}")
    return {"resposta": MENSAGEM_PEDIDO_DE_PESSOA, "modulo": "pedido_de_pessoa", "escalado": True}


def _garantir_atualizacao_do_agendamento(db, mensagem, contato: str | None, categoria: str, acoes: list) -> list:
    """Se o contato tem um agendamento JÁ solicitado e a mensagem muda a preferência de dia/turno/hora, garante por
    código que o pedido foi atualizado (a deduplicação de escalar_para_humano atualiza o atendimento e o detalhe da
    ficha), mesmo que o modelo tenha dito que atualizou sem chamar a ferramenta. Nunca derruba a resposta."""
    try:
        if categoria not in ("atendimento", "vendas") or not contato or contato_eh_dono(contato):
            return acoes
        padrao = detectar_mudanca_de_preferencia(mensagem)
        if not padrao or not agendamento_pendente(db, contato):
            return acoes
        if any(a.get("ferramenta") == "escalar_para_humano" and (a.get("input") or {}).get("motivo") == MOTIVO_AGENDAMENTO
               for a in acoes):
            return acoes  # o modelo já chamou a ferramenta neste turno
        texto = sanitizar_campo(mensagem if isinstance(mensagem, str) else str(mensagem), 500)
        if not texto:
            return acoes
        entrada = {"motivo": MOTIVO_AGENDAMENTO, "pergunta_original": texto}
        resultado = escalar_para_humano_do_remetente(db, entrada, contato)
        logger.info(f"Mudança de preferência do agendamento garantida por código (padrão {padrao}, conversa {identificador_conversa(contato)}).")
        return [*acoes, {"ferramenta": "escalar_para_humano", "input": entrada, "resultado": resultado}]
    except Exception as exc:
        db.rollback()
        logger.error(f"Falha ao garantir a atualização do agendamento ({type(exc).__name__}).")
        return acoes


# ferramentas que REGISTRAM algo: "já anotei/atualizei" é cumprido se uma delas rodou no turno
FERRAMENTAS_DE_REGISTRO = ("registrar_lead", "atualizar_qualificacao_lead", "escalar_para_humano")


def _escalou_neste_turno(acoes: list) -> bool:
    return any(a.get("ferramenta") == "escalar_para_humano" and isinstance(a.get("resultado"), dict)
               and not a["resultado"].get("erro") for a in acoes)


def _registrou_neste_turno(acoes: list) -> bool:
    return any(a.get("ferramenta") in FERRAMENTAS_DE_REGISTRO and isinstance(a.get("resultado"), dict)
               and not a["resultado"].get("erro") for a in acoes)


def _garantir_encaminhamento_prometido(db, mensagem, contato: str | None, categoria: str, resultado: dict, acoes: list) -> list:
    """AÇÃO PROMETIDA = AÇÃO EXECUTADA. Se a resposta do modelo promete encaminhar ou avisar a equipe (E01 a E07 e E09 a E11) e
    nenhum escalar_para_humano foi chamado com sucesso neste turno, o código faz o escalonamento (pela mesma função da
    ferramenta, com a deduplicação). A promessa de registro ("já anotei", E08) é cumprida por qualquer ferramenta de
    registro. A resposta do modelo é mantida. No log: só o tipo e o identificador do padrão, nunca o texto."""
    try:
        if categoria not in ("atendimento", "vendas") or (contato and contato_eh_dono(contato)):
            return acoes
        promessa = detectar_promessa_da_resposta(resultado.get("resposta"))
        if not promessa:
            return acoes
        padrao, tipo = promessa
        if _escalou_neste_turno(acoes) or (tipo == "registro" and _registrou_neste_turno(acoes)):
            return acoes  # a ação prometida foi executada pelo modelo
        texto = sanitizar_campo(mensagem if isinstance(mensagem, str) else str(mensagem), 500)
        if not texto:
            return acoes
        entrada = {"motivo": MOTIVO_ENCAMINHAMENTO_PROMETIDO, "pergunta_original": texto}
        retorno = escalar_para_humano_do_remetente(db, entrada, contato)
        if retorno.get("status") == "escalado":
            resultado["escalado"] = True
        logger.warning(f"Promessa sem ferramenta ({tipo}, padrão {padrao}) na conversa {identificador_conversa(contato)}: "
                       f"escalonamento feito pelo código.")
        return [*acoes, {"ferramenta": "escalar_para_humano", "input": entrada, "resultado": retorno}]
    except Exception as exc:
        db.rollback()
        logger.error(f"Falha ao garantir o encaminhamento prometido ({type(exc).__name__}).")
        return acoes


def _limite_que_bloqueia(db, mensagem, contato: str | None) -> str | None:
    """"contato" ou "instancia" se o teto diário bloqueia esta mensagem; None se ela segue. Exceção: o pedido de pessoa
    cuja resposta fixa ainda não foi dada hoje a este contato."""
    qual = limite_excedido(db, contato)
    if not qual:
        return None
    try:
        if detectar_pedido_de_pessoa(mensagem) and not ja_respondeu_pedido_de_pessoa_hoje(db, contato, MENSAGEM_PEDIDO_DE_PESSOA):
            return None
    except Exception as exc:
        db.rollback()
        logger.error(f"Falha ao consultar o pedido de pessoa do dia ({type(exc).__name__}).")
    return qual


def atender_limite_diario(db, mensagem, contato: str, qual: str) -> dict:
    """Passou do teto diário. Na primeira vez no dia para este contato: escalonamento comum com motivo fixo (e, no teto da
    instância, UM alerta ao dono por dia) e a resposta fixa. Depois: silêncio (o worker encerra o evento sem enviar).
    No log, só o tipo do limite e o identificador curto da conversa, nunca texto."""
    motivo = MOTIVO_LIMITE_DIARIO if qual == "contato" else MOTIVO_LIMITE_DIARIO_INSTANCIA
    silencio = {"resposta": None, "modulo": "limite_diario_silencio", "escalado": False, "sem_resposta": True}
    try:
        if ja_avisou_o_contato_hoje(db, contato, MOTIVO_LIMITE_DIARIO) or ja_avisou_o_contato_hoje(db, contato, MOTIVO_LIMITE_DIARIO_INSTANCIA):
            logger.info(f"Teto diário ({qual}) já atingido: sem resposta para a conversa {identificador_conversa(contato)}.")
            return silencio
        primeiro_alerta_da_instancia = qual == "instancia" and not ja_alertou_a_instancia_hoje(db, motivo)
        logger.warning(f"Teto diário de respostas ({qual}) atingido na conversa {identificador_conversa(contato)}: resposta fixa e escalonamento.")
        escalar_para_humano(db, {"motivo": motivo, "pergunta_original": motivo}, remetente=contato,
                            tipo_alerta="escalonamento" if qual == "contato" else "sem_alerta")
        if primeiro_alerta_da_instancia:
            notificar_limite_da_instancia()
    except Exception as exc:
        db.rollback()
        logger.error(f"Falha ao tratar o teto diário da conversa {identificador_conversa(contato)}: {type(exc).__name__}")
        notificar_falha_sistema()
        return silencio
    try:
        salvar_turno(db, contato, "user", mensagem if isinstance(mensagem, str) else str(mensagem))
        salvar_turno(db, contato, "assistant", MENSAGEM_LIMITE_DIARIO)
    except Exception as exc:
        db.rollback()
        logger.error(f"Falha ao salvar o histórico do teto diário: {type(exc).__name__}")
    return {"resposta": MENSAGEM_LIMITE_DIARIO, "modulo": "limite_diario", "escalado": True}

