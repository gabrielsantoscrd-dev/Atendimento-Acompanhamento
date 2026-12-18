"""
Ferramentas de fluxo de caixa: registro de Receitas/Despesas com 
validação Pydantic e consistência de data via func_agora().
"""
from datetime import timedelta
from typing import Optional, Literal
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import func
from src.config.business_config import MENSAGEM_FINANCEIRO_SOMENTE_RESPONSAVEL
from src.core import fuso
from src.core.auth import contato_eh_dono
from src.db.models import Despesa, Receita, Lead, Atendimento, func_agora
from src.logs.logger import identificador_conversa, logger

# 1. Configurações de Categorias
CATEGORIAS_DESPESA = ["Insumos", "Utilidades", "Marketing", "Folha de pagamento", "Aluguel", "Outros"]
CATEGORIAS_RECEITA = ["Venda de serviço", "Venda de produto", "Contrato fechado", "Outros"]

# 2. Modelos de Validação (Blindagem)
class DespesaInput(BaseModel):
    descricao_original: str = Field(..., min_length=1)
    categoria: str 
    valor: float = Field(..., gt=0)
    confianca_categorizacao: float = Field(..., ge=0, le=1)

class ReceitaInput(BaseModel):
    descricao_original: str = Field(..., min_length=1)
    categoria: str 
    valor: float = Field(..., gt=0)
    lead_id: Optional[int] = None
    confianca_categorizacao: float = Field(..., ge=0, le=1)

# 3. Definições para IA (Tools)
TOOL_CATEGORIZAR_DESPESA = {
    "name": "categorizar_despesa",
    "description": "Registra uma SAÍDA de caixa (despesa).",
    "input_schema": {
        "type": "object",
        "properties": {
            "descricao_original": {"type": "string"},
            "categoria": {"type": "string", "enum": CATEGORIAS_DESPESA},
            "valor": {"type": "number"},
            "confianca_categorizacao": {"type": "number"}
        },
        "required": ["descricao_original", "categoria", "valor", "confianca_categorizacao"],
    },
}

TOOL_REGISTRAR_RECEITA = {
    "name": "registrar_receita",
    "description": "Registra uma ENTRADA de caixa (venda). Use apenas após confirmação.",
    "input_schema": {
        "type": "object",
        "properties": {
            "descricao_original": {"type": "string"},
            "categoria": {"type": "string", "enum": CATEGORIAS_RECEITA},
            "valor": {"type": "number"},
            "lead_id": {"type": "integer"},
            "confianca_categorizacao": {"type": "number"},
        },
        "required": ["descricao_original", "categoria", "valor", "confianca_categorizacao"],
    },
}

TOOL_CONSULTAR_RESUMO = {
    "name": "consultar_resumo_financeiro",
    "description": (
        "Consulta o resumo financeiro e operacional dos últimos 7 dias: receitas e despesas por categoria, "
        "totais, saldo, leads e atendimentos. Use quando o responsável perguntar como está o financeiro, "
        "o caixa ou o saldo. Não registra nada. Responda só com os números devolvidos, sem inventar."
    ),
    "input_schema": {"type": "object", "properties": {}},
}

# 4. Funções de Execução
def categorizar_despesa(db, input_data: dict, origem_lancamento: str = "chat") -> dict:
    try:
        dados = DespesaInput(**input_data)
        despesa = Despesa(
            descricao_original=dados.descricao_original,
            categoria=dados.categoria,
            valor=dados.valor,
            data_despesa=func_agora(),
            confianca_categorizacao=dados.confianca_categorizacao,
            origem_lancamento=origem_lancamento,
        )
        db.add(despesa)
        db.commit()
        db.refresh(despesa)
        return {"status": "sucesso", "despesa_id": despesa.id, "categoria": despesa.categoria, "valor": despesa.valor}
    except ValidationError as e:
        return {"status": "erro", "mensagem": str(e)}

def registrar_receita(db, input_data: dict, origem_lancamento: str = "chat") -> dict:
    try:
        dados = ReceitaInput(**input_data)
        receita = Receita(
            lead_id=dados.lead_id,
            descricao_original=dados.descricao_original,
            categoria=dados.categoria,
            valor=dados.valor,
            data_receita=func_agora(),
            confianca_categorizacao=dados.confianca_categorizacao,
            origem_lancamento=origem_lancamento,
        )
        db.add(receita)
        db.commit()
        db.refresh(receita)
        return {"status": "sucesso", "receita_id": receita.id, "categoria": receita.categoria, "valor": receita.valor}
    except ValidationError as e:
        return {"status": "erro", "mensagem": str(e)}

def _recusar_se_nao_for_dono(remetente: str | None) -> dict | None:
    """None se o remetente for o dono; senão o erro devolvido ao modelo (nada é gravado). Fecha em caso de dúvida."""
    if contato_eh_dono(remetente):
        return None
    logger.warning(f"Lançamento financeiro recusado: remetente não é o responsável (conversa {identificador_conversa(remetente)}).")
    return {"status": "erro", "recusado": True, "mensagem": MENSAGEM_FINANCEIRO_SOMENTE_RESPONSAVEL}


def categorizar_despesa_do_remetente(db, input_data: dict, remetente: str | None) -> dict:
    """Ferramenta de despesa exposta ao modelo: só o dono lança. O remetente vem do HANDLER, nunca do modelo."""
    return _recusar_se_nao_for_dono(remetente) or categorizar_despesa(db, input_data, origem_lancamento="chat")


def registrar_receita_do_remetente(db, input_data: dict, remetente: str | None) -> dict:
    """Ferramenta de receita exposta ao modelo: só o dono lança. O remetente vem do HANDLER, nunca do modelo."""
    return _recusar_se_nao_for_dono(remetente) or registrar_receita(db, input_data, origem_lancamento="chat")


def consultar_resumo_financeiro_do_remetente(db, remetente: str | None) -> dict:
    """Ferramenta de consulta exposta ao modelo: só o dono vê os números. O remetente vem do HANDLER."""
    return _recusar_se_nao_for_dono(remetente) or gerar_relatorio_semanal(db)


def gerar_relatorio_semanal(db) -> dict:
    inicio = func_agora() - timedelta(days=7)
    despesas = db.query(Despesa.categoria, func.sum(Despesa.valor)).filter(Despesa.data_despesa >= inicio).group_by(Despesa.categoria).all()
    receitas = db.query(Receita.categoria, func.sum(Receita.valor)).filter(Receita.data_receita >= inicio).group_by(Receita.categoria).all()
    
    total_d = sum(v for _, v in despesas if v) or 0
    total_r = sum(v for _, v in receitas if v) or 0
    
    total_atendimentos = db.query(Atendimento).filter(Atendimento.criado_em >= inicio).count()
    resolvidos_auto = db.query(Atendimento).filter(Atendimento.criado_em >= inicio, Atendimento.resolvido_automaticamente == True).count()
    
    return {
        "periodo": "últimos 7 dias",
        "despesas_por_categoria": {c: v for c, v in despesas},
        "receitas_por_categoria": {c: v for c, v in receitas},
        "total_despesas": float(total_d),
        "total_receitas": float(total_r),
        "saldo": float(total_r - total_d),
        "total_leads": db.query(Lead).filter(Lead.criado_em >= inicio).count(),
        "leads_qualificados": db.query(Lead).filter(Lead.criado_em >= inicio, Lead.status == "qualificado").count(),
        "total_atendimentos": total_atendimentos,
        "taxa_resolucao_automatica": round(resolvidos_auto/total_atendimentos, 2) if total_atendimentos else 0,
    }

def gerar_fluxo_caixa_diario(db, dias: int = 7) -> list[dict]:
    """Entradas e saídas por DIA LOCAL (fuso FUSO_HORARIO): os dias começam e terminam à meia-noite do fuso, e o último é
    "hoje" no fuso. Os horários no banco continuam em UTC; só o agrupamento por dia usa o fuso."""
    primeiro_dia = fuso.agora().date() - timedelta(days=dias - 1)
    inicio_utc = fuso.meia_noite_utc(primeiro_dia)
    despesas = db.query(Despesa).filter(Despesa.data_despesa >= inicio_utc).all()
    receitas = db.query(Receita).filter(Receita.data_receita >= inicio_utc).all()

    por_dia = { primeiro_dia + timedelta(days=i): {"entrada": 0.0, "saida": 0.0} for i in range(dias) }
    for d in despesas:
        dia = por_dia.get(fuso.dia_local(d.data_despesa))
        if dia is not None: dia["saida"] += d.valor or 0
    for r in receitas:
        dia = por_dia.get(fuso.dia_local(r.data_receita))
        if dia is not None: dia["entrada"] += r.valor or 0
    
    return [
        {
            "dia": d.strftime("%d/%m"), 
            "entrada": v["entrada"], 
            "saida": v["saida"],
            "saldo": v["entrada"] - v["saida"]
        } for d, v in sorted(por_dia.items())
    ]