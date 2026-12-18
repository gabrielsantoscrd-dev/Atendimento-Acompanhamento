"""
Ferramentas de CRM: registrar novos leads e atualizar qualificação.
"""

from src.config.business_config import TEXTO_REMOVIDO
from src.core.auth import variantes_do_numero
from src.db.models import Lead, func_agora
from src.logs.logger import identificador_conversa, logger

# status possíveis de um lead (o dashboard, o relatório de conversão e o follow-up já usam "convertido")
STATUS_DO_LEAD = ["novo", "qualificado", "convertido", "descartado"]

TOOL_REGISTRAR_LEAD = {
    "name": "registrar_lead",
    "description": "Registra um novo lead (potencial cliente) no CRM. Se este cliente já tem um lead em aberto, ele é atualizado (o lead_id devolvido é o mesmo).",
    "input_schema": {
        "type": "object",
        "properties": {
            "nome": {"type": "string"},
            "contato": {"type": "string", "description": "email ou telefone"},
            "origem": {"type": "string", "description": "ex: whatsapp, site, indicação"},
            "necessidade": {"type": "string"},
            "orcamento_estimado": {"type": "string"},
            "urgencia": {"type": "string", "enum": ["baixa", "media", "alta"]},
        },
        "required": ["nome", "contato", "necessidade"],
    },
}

TOOL_ATUALIZAR_QUALIFICACAO = {
    "name": "atualizar_qualificacao_lead",
    "description": "Atualiza o score de qualificação e status de um lead existente.",
    "input_schema": {
        "type": "object",
        "properties": {
            "lead_id": {"type": "integer"},
            "score_qualificacao": {"type": "number", "description": "0 a 1"},
            "status": {"type": "string", "enum": STATUS_DO_LEAD},
        },
        "required": ["lead_id", "score_qualificacao", "status"],
    },
}


# leads "em aberto": só estes são reaproveitados; convertido ou descartado dá lugar a um lead novo
STATUS_EM_ABERTO = ("novo", "qualificado")


def _lead_em_aberto(db, contatos: list[str]) -> Lead | None:
    """Lead mais recente em aberto cujo contato é um dos informados (o do cliente ou o da conversa)."""
    contatos = [c for c in contatos if isinstance(c, str) and c.strip() and c != TEXTO_REMOVIDO]  # anonimizado nunca casa
    if not contatos:
        return None
    return (
        db.query(Lead)
        .filter(Lead.contato.in_(contatos), Lead.status.in_(STATUS_EM_ABERTO))
        .order_by(Lead.id.desc())
        .first()
    )


def registrar_lead(db, input_data: dict, contato_conversa: str | None = None) -> dict:
    """Cria o lead, ou atualiza o lead em aberto do mesmo cliente (mesmo contato informado ou da conversa)."""
    # na conversa, o lead é achado SÓ pelo número do remetente (vindo do código): o `contato` informado pelo modelo
    # não pode apontar para o lead de outro cliente. Sem conversa (chamada direta, painel), vale o contato informado.
    if contato_conversa:
        candidatos = [contato_conversa, *variantes_do_numero(contato_conversa)]
    else:
        candidatos = [input_data.get("contato")]
    existente = _lead_em_aberto(db, candidatos)
    if existente:
        for campo in ("nome", "necessidade", "orcamento_estimado", "urgencia"):
            if input_data.get(campo):
                setattr(existente, campo, input_data[campo])
        if input_data.get("origem") and input_data["origem"] != "não informado":
            existente.origem = input_data["origem"]
        existente.ultimo_contato_em = func_agora()
        db.commit()
        return {"lead_id": existente.id, "status": "lead existente atualizado"}
    lead = Lead(
        nome=input_data.get("nome"),
        # na conversa, o contato é o número do remetente (é ele que identifica o cliente e recebe o follow-up);
        # o contato que o modelo informou só vale quando não há conversa (ex.: chamada direta, painel)
        contato=contato_conversa or input_data.get("contato"),
        origem=input_data.get("origem", "não informado"),
        necessidade=input_data.get("necessidade"),
        orcamento_estimado=input_data.get("orcamento_estimado"),
        urgencia=input_data.get("urgencia", "media"),
        status="novo",
    )
    db.add(lead)
    db.commit()
    db.refresh(lead)
    return {"lead_id": lead.id, "status": "registrado com sucesso"}


def atualizar_qualificacao_lead(db, input_data: dict) -> dict:
    status = input_data.get("status")
    if not isinstance(status, str) or status not in STATUS_DO_LEAD:  # nada é gravado com status fora do conjunto
        return {"erro": "status inválido: use novo, qualificado, convertido ou descartado"}
    lead = db.query(Lead).filter(Lead.id == input_data["lead_id"]).first()
    if not lead:
        return {"erro": "lead não encontrado"}
    lead.score_qualificacao = input_data["score_qualificacao"]
    lead.status = status
    db.commit()
    return {"lead_id": lead.id, "status_atualizado": lead.status}


def lead_e_do_remetente(lead: Lead, remetente: str | None) -> bool:
    """True só se o contato do lead e o remetente são o mesmo número (só dígitos, com ou sem o nono dígito).
    Contato que não é número (ex.: e-mail) ou remetente ausente: False (falha fechada)."""
    do_lead = variantes_do_numero(lead.contato)
    return bool(do_lead) and bool(do_lead & variantes_do_numero(remetente))


def atualizar_qualificacao_lead_do_remetente(db, input_data: dict, remetente: str | None) -> dict:
    """Ferramenta exposta ao modelo: só atualiza o lead do PRÓPRIO remetente. O remetente vem do HANDLER, nunca do
    modelo. Lead inexistente e lead de outro contato dão o mesmo erro, e nada é gravado."""
    lead_id = input_data.get("lead_id")
    lead = db.query(Lead).filter(Lead.id == lead_id).first() if isinstance(lead_id, int) else None
    if lead is not None and not lead_e_do_remetente(lead, remetente):
        logger.warning(f"Atualização de lead recusada: o lead não é da conversa {identificador_conversa(remetente)}.")
        lead = None
    if lead is None:
        return {"erro": "lead não encontrado"}
    return atualizar_qualificacao_lead(db, input_data)
