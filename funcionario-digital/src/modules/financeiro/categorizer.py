"""
Módulo financeiro: identifica se uma mensagem descreve uma ENTRADA (venda,
pagamento recebido) ou SAÍDA (despesa) de caixa, e registra corretamente.
"""

from src.core.llm_client import call_claude
from src.tools import finance
from src.logs.logger import registrar_decisao
from src.config.business_config import MENSAGEM_FINANCEIRO_SOMENTE_RESPONSAVEL, NOME_EMPRESA

SYSTEM_PROMPT = f"""Você é o assistente financeiro da {NOME_EMPRESA}.

Sua tarefa é analisar a descrição de um lançamento financeiro e decidir se é:
- uma SAÍDA de caixa (despesa, compra, pagamento feito) → use `categorizar_despesa`
- uma ENTRADA de caixa (venda, contrato fechado, pagamento recebido) → use `registrar_receita`

Se o responsável perguntar como está o financeiro, o caixa ou o saldo, use `consultar_resumo_financeiro`
(últimos 7 dias) e responda curto, só com os números devolvidos: nunca estime nem invente valores, e diga
claramente que o período é de 7 dias. Para outros períodos, diga que só tem o resumo dos últimos 7 dias.

Categorias de despesa: Insumos, Utilidades, Marketing, Folha de pagamento, Aluguel, Outros.
Categorias de receita: Venda de serviço, Venda de produto, Contrato fechado, Outros.

Extraia o valor numérico da descrição sempre que possível. Se não tiver
certeza da categoria ou do tipo (entrada/saída), escolha o mais provável mas
registre confianca_categorizacao baixa (abaixo de 0.6) para sinalizar que
merece revisão humana depois.
"""

TOOLS = [finance.TOOL_CATEGORIZAR_DESPESA, finance.TOOL_REGISTRAR_RECEITA, finance.TOOL_CONSULTAR_RESUMO]


def categorizar(db, descricao: str, contato: str | None = None) -> dict:
    """
    Processa uma mensagem financeira (despesa OU receita) a partir de texto
    livre. SEMPRE retorna uma chave "resposta" com texto utilizável.
    """
    messages = [{"role": "user", "content": descricao}]

    for _ in range(3):
        response = call_claude(SYSTEM_PROMPT, messages, tools=TOOLS)

        if response.stop_reason != "tool_use":
            texto_final = "".join(
                block.text for block in response.content if block.type == "text"
            )
            return {"resposta": texto_final or "Não consegui entender esse lançamento, pode detalhar melhor?"}

        messages.append({"role": "assistant", "content": response.content})
        tool_results = []
        resultado_final = {}
        tipo_lancamento = None

        for block in response.content:
            if block.type != "tool_use":
                continue
            if block.name == "categorizar_despesa":
                resultado = finance.categorizar_despesa_do_remetente(db, block.input, contato)
                tipo_lancamento = "despesa"
            elif block.name == "registrar_receita":
                resultado = finance.registrar_receita_do_remetente(db, block.input, contato)
                tipo_lancamento = "receita"
            elif block.name == "consultar_resumo_financeiro":
                resultado = finance.consultar_resumo_financeiro_do_remetente(db, contato)
                tipo_lancamento = "consulta"
            else:
                resultado = {"erro": "tool desconhecida"}

            resultado_final = resultado
            tool_results.append({
                "type": "tool_result",
                "tool_use_id": block.id,
                "content": str(resultado),
            })

        messages.append({"role": "user", "content": tool_results})

        if resultado_final.get("recusado"):  # remetente não é o dono: nada foi gravado
            return {"resposta": MENSAGEM_FINANCEIRO_SOMENTE_RESPONSAVEL}

        if tipo_lancamento == "consulta":  # só leitura: devolve os números ao modelo, que redige a resposta
            registrar_decisao(
                db, modulo="financeiro", entrada=descricao,
                acao_tomada="resumo financeiro consultado",
                ferramentas_usadas=["consulta"], confianca=0.8, contato=contato,
            )
            continue

        registrar_decisao(
            db, modulo="financeiro", entrada=descricao,
            acao_tomada=f"{tipo_lancamento} registrada: {resultado_final}",
            ferramentas_usadas=[tipo_lancamento], confianca=0.8, contato=contato,
        )

        categoria = resultado_final.get("categoria", "não identificada")
        valor = resultado_final.get("valor")
        if tipo_lancamento == "receita":
            texto_confirmacao = f"Boa! Registrei essa entrada de R$ {valor:.2f} como \"{categoria}\". 💰"
        else:
            texto_confirmacao = f"Anotado! Categorizei como \"{categoria}\" e já registrei aqui. 👍"

        return {"resposta": texto_confirmacao, **resultado_final}

    return {"resposta": "Não consegui processar esse lançamento agora, pode tentar de novo?"}


def relatorio_semanal(db) -> dict:
    return finance.gerar_relatorio_semanal(db)
