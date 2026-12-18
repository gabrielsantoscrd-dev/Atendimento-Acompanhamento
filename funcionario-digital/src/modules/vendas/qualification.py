"""
Módulo de vendas: conduz a qualificação de um lead, registra no CRM e, quando o cliente
confirma o fechamento, marca o lead como convertido e escala para uma pessoa finalizar.
Nenhuma receita é registrada por aqui: lançamento financeiro é só do dono.
"""

from src.core.llm_client import call_claude
from src.modules.vendas.prompts import SYSTEM_PROMPT
from src.tools import crm, escalate, knowledge_base
from src.tools.conversation_history import carregar_historico
from src.tools.ficha_contato import bloco_da_ficha
from src.logs.logger import registrar_decisao

TOOLS = [
    crm.TOOL_REGISTRAR_LEAD,
    crm.TOOL_ATUALIZAR_QUALIFICACAO,
    knowledge_base.TOOL_DEFINITION,
    escalate.TOOL_ESCALAR,  # fora do escopo da empresa: oferecer encaminhar a uma pessoa
]

TOOL_EXECUTORS = {
    "registrar_lead": crm.registrar_lead,
    "atualizar_qualificacao_lead": crm.atualizar_qualificacao_lead_do_remetente,
    "consultar_base_conhecimento": lambda db, input_data: knowledge_base.executar(input_data),
    "escalar_para_humano": escalate.escalar_para_humano_do_remetente,
}
# estas recebem também o remetente (vindo do código, nunca do modelo): só mexem em lead do próprio remetente
FERRAMENTAS_COM_REMETENTE = {"registrar_lead", "atualizar_qualificacao_lead", "escalar_para_humano"}


def processar_mensagem(db, mensagem: str, contato: str | None = None) -> dict:
    """
    Processa uma mensagem de um potencial cliente, deixando o Claude decidir
    se já tem informação suficiente para registrar/qualificar o lead, ou
    para registrar a venda quando o cliente confirma o fechamento.
    """
    historico = carregar_historico(db, contato) if contato else []
    messages = historico + [{"role": "user", "content": mensagem}]
    ferramentas_usadas = []
    resultado_tools = {}
    acoes = []  # ferramentas chamadas neste turno (nome, entrada, resultado): o agente atualiza a ficha do contato com elas
    # a ficha do contato (se houver) vai no PROMPT DE SISTEMA, nunca no histórico
    sistema = SYSTEM_PROMPT + bloco_da_ficha(db, contato)

    for _ in range(5):
        response = call_claude(sistema, messages, tools=TOOLS)

        if response.stop_reason != "tool_use":
            texto_final = "".join(
                block.text for block in response.content if block.type == "text"
            )
            registrar_decisao(
                db, modulo="vendas", entrada=mensagem, acao_tomada=texto_final,
                ferramentas_usadas=ferramentas_usadas, confianca=0.8, contato=contato,
            )
            return {"resposta": texto_final, **resultado_tools, "acoes": acoes}

        messages.append({"role": "assistant", "content": response.content})
        tool_results = []
        for block in response.content:
            if block.type != "tool_use":
                continue
            nome_tool = block.name
            ferramentas_usadas.append(nome_tool)
            executor = TOOL_EXECUTORS.get(nome_tool)
            if executor is None:
                resultado = {"erro": "tool desconhecida"}
            elif nome_tool in FERRAMENTAS_COM_REMETENTE:
                resultado = executor(db, block.input, contato)
            else:
                resultado = executor(db, block.input)
            if isinstance(resultado, dict):
                resultado_tools.update(resultado)
            else:
                resultado_tools[nome_tool] = resultado

            acoes.append({"ferramenta": nome_tool, "input": dict(block.input or {}), "resultado": resultado})
            tool_results.append({
                "type": "tool_result",
                "tool_use_id": block.id,
                "content": str(resultado),
            })

        messages.append({"role": "user", "content": tool_results})

    registrar_decisao(
        db, modulo="vendas", entrada=mensagem,
        acao_tomada="limite de iterações excedido", ferramentas_usadas=ferramentas_usadas,
        confianca=0.0, contato=contato,
    )
    resposta_seguranca = "Vou pedir para um consultor entrar em contato com você."
    return {"resposta": resposta_seguranca, **resultado_tools, "acoes": acoes}
