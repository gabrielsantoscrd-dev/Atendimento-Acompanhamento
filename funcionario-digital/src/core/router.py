import json
from src.core.llm_client import call_claude
from src.logs.logger import logger

CATEGORIAS_VALIDAS = ("atendimento", "vendas", "financeiro")

# SEGUNDA CAMADA de urgência (a primeira é a trava de palavras-chave de emergencia.py): o próprio roteador classifica a
# urgência na MESMA chamada, sem chamada extra. Valor ausente, inválido ou JSON malformado vira "nenhuma".
URGENCIA_NENHUMA = "nenhuma"
URGENCIAS_VALIDAS = (URGENCIA_NENHUMA, "saude", "crise", "animal")

# contexto dado ao classificador: só as últimas mensagens da conversa, cada uma cortada, para uma
# resposta curta ("pode fechar, confirmo") seguir o assunto anterior sem aumentar o custo
MENSAGENS_DE_CONTEXTO = 2
TAMANHO_MAXIMO_POR_MENSAGEM = 300


SYSTEM_PROMPT_ROTEADOR = """Você é um classificador de intenções de um assistente de WhatsApp de uma empresa.
Classifique a MENSAGEM ATUAL em UMA categoria:
- financeiro: SÓ quando a mensagem registra ou consulta o dinheiro DA EMPRESA: lançar despesa ou receita ("paguei 120 de luz", "recebi 350 de um cliente"), caixa, saldo, resumo financeiro.
- vendas: o cliente quer contratar, comprar, pedir orçamento ou preço, ou está se apresentando (nome, contato) com interesse em um serviço.
- atendimento: todo o resto: dúvidas gerais, horários, agendamento, cancelamento, reclamação, nota fiscal, pagamento do próprio cliente, saudações e agradecimentos.
Cancelar, remarcar, reclamar ou pedir ajuda NUNCA é financeiro. Na dúvida entre financeiro e outra categoria, escolha a outra.
Relato de urgência ou risco à saúde (sintomas graves, perda de consciência, sangramento), reclamação e pedido para falar com uma pessoa são SEMPRE atendimento, mesmo no meio de uma conversa de vendas.
Se houver contexto, use-o só para entender respostas curtas (uma confirmação como "sim" ou "pode fechar" segue o assunto da conversa).

Além da categoria, avalie a URGÊNCIA da MENSAGEM ATUAL (use o contexto, se houver, para entender a situação):
- saude: risco imediato à vida ou à integridade de uma pessoa (sem respirar, inconsciente ou não reage, sangramento que não para, ingestão de substância tóxica ou de remédios em excesso, sinais de AVC ou de infarto, convulsão, queda grave, bebê ou criança em estado grave, dor forte no peito).
- crise: desejo ou intenção de morrer, de se ferir ou de desaparecer.
- animal: risco imediato à vida de um animal.
- nenhuma: qualquer outro caso, incluindo relatos de fatos passados (semana passada, ano passado), situações já resolvidas (a pessoa diz que já está bem), figuras de linguagem que usam "morrer" ou "matar" como exagero, e queixas leves ou consultas de rotina.
Em dúvida entre "nenhuma" e uma urgência com risco imediato, escolha a urgência.
Responda APENAS com um JSON no formato: {"categoria": "atendimento" | "vendas" | "financeiro", "urgencia": "nenhuma" | "saude" | "crise" | "animal"}"""


class CategoriaInvalidaError(Exception):
    """O modelo devolveu uma categoria fora das previstas (o valor não vai para o log)."""


class CategoriaClassificada(str):
    """A categoria (continua sendo uma str: compara e se usa como antes) com a urgência classificada na mesma chamada
    em `.urgencia` ("nenhuma", "saude", "crise" ou "animal"). Quem recebe uma str comum lê "nenhuma"."""

    urgencia: str = URGENCIA_NENHUMA

    def __new__(cls, categoria: str, urgencia: str = URGENCIA_NENHUMA):
        objeto = super().__new__(cls, categoria)
        objeto.urgencia = urgencia if urgencia in URGENCIAS_VALIDAS else URGENCIA_NENHUMA
        return objeto


def interpretar_urgencia(dados) -> str:
    """A urgência do JSON do roteador; ausente, de tipo errado ou fora de URGENCIAS_VALIDAS vira "nenhuma"."""
    valor = dados.get("urgencia") if isinstance(dados, dict) else None
    if isinstance(valor, str) and valor.strip().lower() in URGENCIAS_VALIDAS:
        return valor.strip().lower()
    return URGENCIA_NENHUMA


def _montar_entrada(texto_mensagem: str, historico: list[dict] | None) -> str:
    """Mensagem atual, precedida (se houver) das últimas mensagens da conversa como contexto."""
    recentes = [
        m for m in (historico or [])[-MENSAGENS_DE_CONTEXTO:]
        if isinstance(m, dict) and isinstance(m.get("content"), str) and m["content"].strip()
    ]
    if not recentes:
        return texto_mensagem
    contexto = "\n".join(
        f"{'cliente' if m.get('role') == 'user' else 'atendente'}: {m['content'][:TAMANHO_MAXIMO_POR_MENSAGEM]}"
        for m in recentes
    )
    return f"Contexto (mensagens anteriores da conversa):\n{contexto}\n\nMensagem atual:\n{texto_mensagem}"


def classificar(mensagem, historico: list[dict] | None = None) -> str:
    """
    Classifica a mensagem de entrada em um dos módulos válidos. `historico` (opcional) são as mensagens
    anteriores da conversa: só as últimas MENSAGENS_DE_CONTEXTO entram, para que uma confirmação curta
    siga o assunto anterior. O fallback por palavras-chave olha só a mensagem atual.
    """
    # Garante que 'mensagem' seja convertida para string simples caso venha como lista
    if isinstance(mensagem, list):
        texto_mensagem = " ".join(
            item.get("text", "") if isinstance(item, dict) else str(item)
            for item in mensagem
        )
    else:
        texto_mensagem = str(mensagem)

    system_prompt = SYSTEM_PROMPT_ROTEADOR
    entrada = _montar_entrada(texto_mensagem, historico)
    urgencia = URGENCIA_NENHUMA  # só muda quando o JSON foi lido e trouxe uma urgência válida

    try:
        resposta = call_claude(system_prompt, [{"role": "user", "content": entrada}], max_tokens=64)
        conteudo = "".join(b.text for b in resposta.content if b.type == "text").strip()

        # Limpa formatação Markdown de código se o LLM retornar
        if conteudo.startswith("```json"):
            conteudo = conteudo.replace("```json", "").replace("```", "").strip()
        elif conteudo.startswith("```"):
            conteudo = conteudo.replace("```", "").strip()

        dados = json.loads(conteudo)
        urgencia = interpretar_urgencia(dados)  # antes da categoria: uma urgência válida não se perde por categoria inválida
        categoria = dados.get("categoria", "atendimento")
        if categoria not in CATEGORIAS_VALIDAS:
            raise CategoriaInvalidaError()
        return CategoriaClassificada(categoria, urgencia)
    except Exception as exc:
        # Fallback defensivo por palavra-chave se a IA ou o JSON falharem.
        # Só o tipo da exceção vai para o log: a mensagem pode conter dados pessoais do cliente.
        logger.error(f"Classificação por IA falhou ({type(exc).__name__}); usando palavras-chave.")
        if not isinstance(exc, CategoriaInvalidaError):  # a IA não respondeu (429, 503, timeout) ou o JSON é inválido
            logger.warning(f"Urgência por IA indisponível ({type(exc).__name__}): só a trava de palavras-chave atua.")
        msg_lower = texto_mensagem.lower()
        if any(
            p in msg_lower
            for p in ["nota fiscal", "despesa", "r$", "lançamento", "gastei"]
        ):
            return CategoriaClassificada("financeiro", urgencia)
        elif any(
            p in msg_lower
            for p in [
                "interesse",
                "orçamento",
                "contratar",
                "comprar",
                "meu nome",
            ]
        ):
            return CategoriaClassificada("vendas", urgencia)
        return CategoriaClassificada("atendimento", urgencia)


# Alias para compatibilidade de nomes
classificar_mensagem = classificar
