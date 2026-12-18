from datetime import datetime, timedelta, timezone

from src.config.business_config import (
    MOTIVO_AGENDAMENTO, MOTIVO_ENCAMINHAMENTO_PROMETIDO, MOTIVO_PEDIDO_DE_PESSOA, MOTIVO_VENDA_CONFIRMADA,
)
from src.core.auth import variantes_do_numero
from src.db.models import Atendimento, Lead
from src.logs.logger import identificador_conversa, logger
from src.tools.crm import lead_e_do_remetente
from src.tools.ficha_contato import TAMANHO_DETALHE, atualizar_detalhe_da_ficha, sanitizar_campo
from src.tools.notifications import notificar_crise, notificar_emergencia, notificar_escalonamento

TAMANHO_MAXIMO_DO_MOTIVO = 100

# DEDUPLICAÇÃO POR CÓDIGO: se o MESMO contato (o remetente injetado pelo código, com as variantes do nono dígito) já tem
# um atendimento com o MESMO motivo fixo criado dentro da janela do motivo, um novo escalonamento com esse motivo
# ATUALIZA o atendimento existente (acrescenta o texto novo ao fim da pergunta) em vez de criar outro, sem novo alerta.
# Agendamento e venda confirmada: 24 horas. Pedido de pessoa e encaminhamento prometido pela IA: 1 hora.
# Os demais motivos (reclamação...) criam um registro por escalonamento; emergência e crise (tipo_alerta "emergencia" e
# "crise") NUNCA são deduplicadas.
JANELA_DE_DEDUPLICACAO = timedelta(hours=24)  # agendamento e venda confirmada
JANELA_DE_DEDUPLICACAO_DO_PEDIDO_DE_PESSOA = timedelta(hours=1)  # pedido de pessoa e encaminhamento prometido
JANELA_POR_MOTIVO = {
    MOTIVO_AGENDAMENTO: JANELA_DE_DEDUPLICACAO,
    MOTIVO_VENDA_CONFIRMADA: JANELA_DE_DEDUPLICACAO,
    MOTIVO_PEDIDO_DE_PESSOA: JANELA_DE_DEDUPLICACAO_DO_PEDIDO_DE_PESSOA,
    MOTIVO_ENCAMINHAMENTO_PROMETIDO: JANELA_DE_DEDUPLICACAO_DO_PEDIDO_DE_PESSOA,
}
MOTIVOS_DEDUPLICADOS = tuple(JANELA_POR_MOTIVO)
TAMANHO_MAXIMO_DA_PERGUNTA_ATUALIZADA = 500
SEPARADOR_DA_ATUALIZACAO = " | atualizado: "
MENSAGEM_PEDIDO_ATUALIZADO = {
    MOTIVO_PEDIDO_DE_PESSOA: "O pedido do cliente para falar com uma pessoa já estava registrado com a equipe e foi ATUALIZADO. "
                             "NÃO foi criado um novo registro.",
    MOTIVO_ENCAMINHAMENTO_PROMETIDO: "O encaminhamento deste cliente já estava registrado com a equipe e foi ATUALIZADO. "
                                     "NÃO foi criado um novo registro.",
    MOTIVO_AGENDAMENTO: "O pedido de agendamento deste cliente já estava registrado com a equipe e foi ATUALIZADO com a "
                        "preferência mais recente. NÃO foi criado um novo pedido.",
    MOTIVO_VENDA_CONFIRMADA: "A venda confirmada deste cliente já estava registrada com a equipe e foi ATUALIZADA. "
                             "NÃO foi criado um novo registro.",
}

TOOL_ESCALAR = {
    "name": "escalar_para_humano",
    "description": (
        "Escala o atendimento para um humano quando o assunto é sensível, "
        "envolve reclamação, condição médica específica, ou a confiança na "
        "resposta automática é baixa."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "motivo": {"type": "string"},
            "pergunta_original": {"type": "string"},
            "lead_id": {"type": "integer", "description": "opcional, se já houver lead associado"},
        },
        "required": ["motivo", "pergunta_original"],
    },
}

def escalar_para_humano(db, input_data: dict, remetente: str | None = None, tipo_alerta: str = "escalonamento") -> dict:
    """Registra o atendimento escalado (com o motivo, truncado) e avisa o dono. `remetente` só chaveia o alerta
    (nunca vai no texto). `tipo_alerta`: "escalonamento", "emergencia", "crise" ou "sem_alerta"."""
    motivo = str(input_data.get("motivo") or "").strip()[:TAMANHO_MAXIMO_DO_MOTIVO] or None
    if tipo_alerta == "escalonamento" and remetente and motivo in MOTIVOS_DEDUPLICADOS:
        existente = _atendimento_recente(db, remetente, motivo)
        if existente is not None:
            return _atualizar_atendimento_existente(db, existente, input_data, remetente, motivo)
    atendimento = Atendimento(
        lead_id=input_data.get("lead_id"),
        motivo=motivo,
        contato=(str(remetente)[:200] if remetente else None),  # o REMETENTE injetado pelo handler, nunca o do modelo
        canal="não especificado",
        pergunta=input_data["pergunta_original"],
        resposta=None,
        resolvido_automaticamente=False,
        escalado_para_humano=True,
        confianca=0.0,
    )
    db.add(atendimento)
    db.commit()
    
    # alerta unificado ao dono (só um motivo fixo: nunca o texto da pergunta)
    # "sem_alerta": o chamador cuida do aviso ao dono (teto diário da instância: um único alerta por dia)
    {"emergencia": notificar_emergencia, "crise": notificar_crise, "sem_alerta": lambda contato=None: None}.get(
        tipo_alerta, notificar_escalonamento)(contato=remetente)
    
    return {
        "status": "escalado",
        "motivo": input_data.get("motivo"),
        "atendimento_id": atendimento.id,
    }


def _atendimento_recente(db, remetente: str, motivo: str) -> Atendimento | None:
    """O atendimento mais recente do MESMO contato (variantes do nono dígito) com este motivo, criado na janela do motivo."""
    formas = variantes_do_numero(remetente) | {str(remetente).strip()}
    limite = (datetime.now(timezone.utc) - JANELA_POR_MOTIVO[motivo]).replace(tzinfo=None)  # UTC sem fuso, como o banco guarda
    return (
        db.query(Atendimento)
        .filter(Atendimento.contato.in_(formas), Atendimento.motivo == motivo, Atendimento.criado_em >= limite)
        .order_by(Atendimento.id.desc())
        .first()
    )


def _atualizar_atendimento_existente(db, existente: Atendimento, input_data: dict, remetente: str, motivo: str) -> dict:
    """ACRESCENTA o texto novo (sanitizado) ao fim da pergunta existente (" | atualizado: <novo>"), preservando o início,
    truncando em 500 e sem repetir um texto que já esteja contido nela. O detalhe da ficha vira o pedido mais recente.
    Sem novo alerta."""
    novo = sanitizar_campo(input_data.get("pergunta_original"), TAMANHO_MAXIMO_DA_PERGUNTA_ATUALIZADA)
    atual = existente.pergunta or ""
    if novo and novo not in atual:
        existente.pergunta = (atual + SEPARADOR_DA_ATUALIZACAO + novo)[:TAMANHO_MAXIMO_DA_PERGUNTA_ATUALIZADA]
    db.commit()
    if motivo == MOTIVO_AGENDAMENTO:
        atualizar_detalhe_da_ficha(db, remetente, sanitizar_campo(input_data.get("pergunta_original"), TAMANHO_DETALHE))
    logger.info(f"Escalonamento deduplicado: atendimento existente atualizado (conversa {identificador_conversa(remetente)}).")
    return {
        "status": "atualizado",
        "mensagem": MENSAGEM_PEDIDO_ATUALIZADO[motivo],
        "motivo": motivo,
        "atendimento_id": existente.id,
    }


def escalar_para_humano_do_remetente(db, input_data: dict, remetente: str | None) -> dict:
    """Ferramenta exposta ao modelo. O remetente vem do HANDLER, nunca do modelo. Se o modelo informar um `lead_id`,
    ele precisa ser de um lead do próprio remetente; senão, erro e NADA é gravado nem avisado."""
    lead_id = input_data.get("lead_id")
    if lead_id is not None:
        lead = db.query(Lead).filter(Lead.id == lead_id).first() if isinstance(lead_id, int) else None
        if lead is None or not lead_e_do_remetente(lead, remetente):
            logger.warning(f"Escalonamento recusado: lead_id que não é da conversa {identificador_conversa(remetente)}.")
            return {"erro": "lead não encontrado"}
    return escalar_para_humano(db, input_data, remetente=remetente)
