"""
Follow-up automático: identifica leads que não têm interação há X dias
e ainda não converteram e os reengaja por WhatsApp.

Desligado por padrão (FOLLOW_UP_ATIVO=false). Quando ligado, o envio é SEMPRE por template
aprovado (WHATSAPP_TEMPLATE_FOLLOW_UP, com o primeiro nome do lead como único parâmetro do corpo):
esses leads estão fora da janela de 24 horas, então texto livre nunca é enviado.

Esse módulo não roda sozinho — precisa ser disparado periodicamente
(cron job, Windows Task Scheduler, ou endpoint chamado manualmente).
Veja a seção "Follow-up automático" no README para como agendar isso.
"""

import os
import re
from datetime import datetime, timedelta, timezone
from src.config.business_config import TEXTO_REMOVIDO
from src.db.models import Lead
from src.core.llm_client import call_claude
from src.config.business_config import NOME_EMPRESA, TOM_DE_VOZ
from src.integrations import whatsapp_cloud_client as cloud
from src.logs.logger import logger, registrar_decisao
from src.tools.notifications import IDIOMA_PADRAO_DO_TEMPLATE

# limite de follow-ups automáticos por lead, pra não parecer spam
MAX_FOLLOW_UPS = 2

SYSTEM_PROMPT = f"""Você escreve uma mensagem curta de reengajamento (follow-up)
para um lead da {NOME_EMPRESA} que demonstrou interesse mas não respondeu
há alguns dias.

Regras:
- Tom {TOM_DE_VOZ}, soando humano — nunca robótico ou insistente.
- Máximo 2 frases.
- Não pressione, apenas reabra a conversa de forma leve (ex: perguntar se
  ainda tem interesse, ou oferecer ajuda adicional).
- Use o contexto da necessidade original do lead, se disponível.

Responda APENAS com o texto da mensagem, sem nada mais.
"""


def identificar_leads_para_followup(db, dias_sem_contato: int = 3) -> list[Lead]:
    """
    Retorna leads que:
    - não converteram nem foram descartados
    - não têm interação há `dias_sem_contato` dias ou mais
    - ainda não atingiram o limite de follow-ups automáticos
    """
    limite_data = datetime.now(timezone.utc) - timedelta(days=dias_sem_contato)
    return (
        db.query(Lead)
        .filter(
            Lead.status.notin_(["convertido", "descartado"]),
            Lead.contato != TEXTO_REMOVIDO,  # lead anonimizado pela retenção: não há para quem enviar
            Lead.ultimo_contato_em <= limite_data,
            Lead.follow_ups_enviados < MAX_FOLLOW_UPS,
        )
        .all()
    )


def gerar_mensagem_followup(lead: Lead) -> str:
    """Gera o texto da mensagem de follow-up usando o Claude."""
    contexto = f"Nome do lead: {lead.nome}. Necessidade original: {lead.necessidade or 'não especificada'}."
    response = call_claude(SYSTEM_PROMPT, [{"role": "user", "content": contexto}], max_tokens=200)
    return "".join(block.text for block in response.content if block.type == "text").strip()


def _primeiro_nome(lead: Lead) -> str:
    partes = (lead.nome or "").split()
    return partes[0] if partes else "cliente"


def executar_followups(db, dias_sem_contato: int = 3, enviar_de_verdade: bool = True) -> list[dict]:
    """
    Executa o ciclo: identifica leads frios e envia o template de follow-up (só com FOLLOW_UP_ATIVO=true
    e WHATSAPP_TEMPLATE_FOLLOW_UP definida). follow_ups_enviados e ultimo_contato_em só mudam quando o
    envio tem sucesso; status_envio guarda só o NOME do tipo da exceção em caso de falha.

    Retorna um resumo do que foi feito, útil pra log/relatório.
    """
    if os.getenv("FOLLOW_UP_ATIVO", "false").strip().lower() != "true":
        logger.info("Follow-up desativado (FOLLOW_UP_ATIVO=false): nada foi enviado.")
        return []
    template = os.getenv("WHATSAPP_TEMPLATE_FOLLOW_UP", "").strip()
    if not template:
        logger.error("Follow-up ativo, mas nada foi enviado: variável ausente: WHATSAPP_TEMPLATE_FOLLOW_UP.")
        return []
    idioma = os.getenv("WHATSAPP_TEMPLATE_IDIOMA", "").strip() or IDIOMA_PADRAO_DO_TEMPLATE

    leads = identificar_leads_para_followup(db, dias_sem_contato)
    resultados = []

    for lead in leads:
        enviado = False
        if not enviar_de_verdade:
            status_envio = "simulado (não enviado)"
        elif len(re.sub(r"\D", "", lead.contato or "")) < 10:
            status_envio = "sem telefone válido"
        else:
            try:
                cloud.enviar_template(lead.contato, template, idioma, [_primeiro_nome(lead)])
                enviado = True
                status_envio = "enviado"
            except Exception as exc:
                status_envio = f"falha: {type(exc).__name__}"

        if enviado:
            lead.follow_ups_enviados += 1
            lead.ultimo_contato_em = datetime.now(timezone.utc)
            db.commit()

        registrar_decisao(
            db, modulo="marketing", entrada=f"follow-up lead {lead.id}",
            acao_tomada=f"template {template} status={status_envio}",
            ferramentas_usadas=["followup_automatico"], confianca=0.8, contato=lead.contato,
        )

        resultados.append({
            "lead_id": lead.id,
            "nome": lead.nome,
            "template": template,
            "status_envio": status_envio,
        })

    return resultados
