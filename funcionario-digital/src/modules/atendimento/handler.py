"""
Módulo de atendimento: responde dúvidas de clientes usando a base de
conhecimento, e escala para humano quando necessário.
"""

from src.core.llm_client import call_claude
from src.modules.atendimento.prompts import SYSTEM_PROMPT
from src.tools import knowledge_base, escalate
from src.tools.conversation_history import carregar_historico
from src.tools.ficha_contato import bloco_da_ficha
from src.logs.logger import registrar_decisao

TOOLS = [knowledge_base.TOOL_DEFINITION, escalate.TOOL_ESCALAR]

# mapeia nome da tool -> função executora (todas recebem (db, input_data))
TOOL_EXECUTORS = {
    "consultar_base_conhecimento": lambda db, input_data: knowledge_base.executar(input_data),
    # recebe também o remetente (vindo do código, nunca do modelo): só escala lead do próprio remetente
    "escalar_para_humano": escalate.escalar_para_humano_do_remetente,
}
FERRAMENTAS_COM_REMETENTE = {"escalar_para_humano"}


def processar_pergunta(db, pergunta: str, canal: str = "chat", contato: str | None = None) -> dict:
    """
    Processa uma pergunta de atendimento, permitindo que o Claude chame
    ferramentas (consultar base de conhecimento, escalar) até chegar a
    uma resposta final em texto.

    Se `contato` for informado, o histórico recente de conversa com esse
    contato é carregado antes de processar, dando continuidade à conversa
    (sem isso, cada mensagem seria tratada como se fosse a primeira).
    """
    historico = carregar_historico(db, contato) if contato else []
    messages = historico + [{"role": "user", "content": pergunta}]
    ferramentas_usadas = []
    acoes = []  # ferramentas chamadas neste turno (nome, entrada, resultado): o agente atualiza a ficha do contato com elas
    escalado = False
    # a ficha do contato (se houver) vai no PROMPT DE SISTEMA, nunca no histórico
    sistema = SYSTEM_PROMPT + bloco_da_ficha(db, contato)

    # loop de tool use: o Claude pode chamar ferramentas várias vezes
    # antes de dar a resposta final em texto
    for _ in range(5):  # limite de segurança para evitar loop infinito
        response = call_claude(sistema, messages, tools=TOOLS)

        if response.stop_reason != "tool_use":
            # resposta final em texto
            texto_final = "".join(
                block.text for block in response.content if block.type == "text"
            )
            registrar_decisao(
                db,
                modulo="atendimento",
                entrada=pergunta,
                acao_tomada=texto_final,
                ferramentas_usadas=ferramentas_usadas,
                escalado=escalado,
                confianca=0.9 if not escalado else 0.3,
                contato=contato,
            )
            return {"resposta": texto_final, "escalado": escalado, "acoes": acoes}

        # há chamada(s) de tool a processar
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

            # um escalonamento deduplicado (pedido já registrado e atualizado) não é novo: não conta nem alerta de novo
            if nome_tool == "escalar_para_humano" and not (isinstance(resultado, dict) and resultado.get("status") == "atualizado"):
                escalado = True
            acoes.append({"ferramenta": nome_tool, "input": dict(block.input or {}), "resultado": resultado})
            tool_results.append({
                "type": "tool_result",
                "tool_use_id": block.id,
                "content": str(resultado),
            })

        messages.append({"role": "user", "content": tool_results})

    # se chegou aqui, excedeu o limite de iterações — resposta de segurança
    registrar_decisao(
        db, modulo="atendimento", entrada=pergunta,
        acao_tomada="limite de iterações excedido, escalado por segurança",
        ferramentas_usadas=ferramentas_usadas, escalado=True, confianca=0.0, contato=contato,
    )
    resposta_seguranca = "Vou encaminhar sua dúvida para um atendente humano."
    return {"resposta": resposta_seguranca, "escalado": True, "acoes": acoes}
