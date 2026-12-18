"""
Wrapper de LLM (Gemini) — mantém a MESMA interface que o resto do projeto
já usa (agent.py, router.py, módulos): call_claude(system_prompt, messages,
tools=None, max_tokens=...) retornando um objeto com .content (lista de
blocos texto/tool_use) e .stop_reason, no mesmo formato que a API da
Anthropic usa. Isso permite trocar de provedor sem mexer no resto do código.

Modo MOCK: quando LLM_MOCK=true, nenhuma chamada de rede é feita — útil
pra testar a estrutura do sistema sem gastar cota da API.
"""

import os
import json
import random
import time
import uuid
from types import SimpleNamespace
import httpx
from google import genai
from google.genai import types
from dotenv import load_dotenv

from src.logs.logger import logger

load_dotenv()

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
MOCK_MODE = os.getenv("LLM_MOCK", "false").lower() == "true"

TIMEOUT_PADRAO_SEGUNDOS = 30.0
MAX_TENTATIVAS = 3
ESPERA_MAXIMA_SEGUNDOS = 8.0
ORCAMENTO_TOTAL_SEGUNDOS = 90.0  # teto do tempo total (chamadas + esperas) de um call_claude


def _ler_timeout_segundos() -> float:
    """Lê LLM_TIMEOUT_SEGUNDOS (padrão 30); valor inválido ou não positivo volta ao padrão."""
    try:
        segundos = float(os.getenv("LLM_TIMEOUT_SEGUNDOS", str(TIMEOUT_PADRAO_SEGUNDOS)))
        return segundos if segundos > 0 else TIMEOUT_PADRAO_SEGUNDOS
    except ValueError:
        return TIMEOUT_PADRAO_SEGUNDOS


LLM_TIMEOUT_SEGUNDOS = _ler_timeout_segundos()

_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None


# ---------------------------------------------------------------------------
# Conversão: definições de tool no formato Anthropic -> formato Gemini
# ---------------------------------------------------------------------------

_TIPO_JSON_PARA_GEMINI = {
    "string": types.Type.STRING,
    "number": types.Type.NUMBER,
    "integer": types.Type.INTEGER,
    "boolean": types.Type.BOOLEAN,
    "array": types.Type.ARRAY,
    "object": types.Type.OBJECT,
}


def _propriedade_para_schema(prop: dict) -> types.Schema:
    kwargs = {
        "type": _TIPO_JSON_PARA_GEMINI.get(prop.get("type", "string"), types.Type.STRING),
    }
    if "description" in prop:
        kwargs["description"] = prop["description"]
    if "enum" in prop:
        kwargs["enum"] = prop["enum"]
    return types.Schema(**kwargs)


def _tools_anthropic_para_gemini(tools: list | None):
    """Converte a lista de tools (formato Anthropic) para types.Tool do Gemini."""
    if not tools:
        return None

    declaracoes = []
    for tool in tools:
        schema_input = tool.get("input_schema", {})
        propriedades = {
            nome: _propriedade_para_schema(spec)
            for nome, spec in schema_input.get("properties", {}).items()
        }
        parametros = types.Schema(
            type=types.Type.OBJECT,
            properties=propriedades,
            required=schema_input.get("required", []),
        )
        declaracoes.append(
            types.FunctionDeclaration(
                name=tool["name"],
                description=tool.get("description", ""),
                parameters=parametros,
            )
        )
    return [types.Tool(function_declarations=declaracoes)]


# ---------------------------------------------------------------------------
# Conversão: histórico de mensagens (formato Anthropic) -> Content do Gemini
# ---------------------------------------------------------------------------

def _bloco_para_dict(bloco):
    """Normaliza um bloco de conteúdo (pode ser dict ou SimpleNamespace) para dict."""
    if isinstance(bloco, dict):
        return bloco
    return {
        "type": getattr(bloco, "type", None),
        "text": getattr(bloco, "text", None),
        "name": getattr(bloco, "name", None),
        "input": getattr(bloco, "input", None),
        "id": getattr(bloco, "id", None),
        "thought_signature": getattr(bloco, "thought_signature", None),
    }


def _mensagens_para_gemini_contents(messages: list) -> list:
    """
    Converte o histórico de mensagens do formato usado no projeto (compatível
    com Anthropic) para o formato `types.Content` que o Gemini espera.

    Precisa lidar com 4 formatos de mensagem que aparecem no loop de tool use
    E no histórico de conversa carregado do Redis/banco:
    - {"role": "user", "content": "texto simples"}
    - {"role": "assistant", "content": "texto simples"}  <- turno vindo do
      histórico salvo (conversation_history.py), resposta final já em texto
    - {"role": "assistant", "content": [<blocos de texto e/ou tool_use>]}  <-
      turno "ao vivo" durante o loop de tool use (ainda não finalizado)
    - {"role": "user", "content": [{"type": "tool_result", ...}]}
    """
    contents = []
    id_para_nome = {}  # mapeia tool_use_id -> nome da função, pra montar a resposta da tool depois

    for msg in messages:
        role = msg.get("role")
        content = msg.get("content")

        # mensagem simples de usuário (string) — pergunta atual ou turno
        # de usuário vindo do histórico salvo
        if role == "user" and isinstance(content, str):
            contents.append(types.Content(role="user", parts=[types.Part.from_text(text=content)]))
            continue

        # turno de assistente vindo do HISTÓRICO salvo (Redis/banco) — já é
        # a resposta final em texto simples, não um bloco de tool use "ao
        # vivo". Sem tratar esse caso, as respostas anteriores da própria
        # IA eram silenciosamente descartadas do contexto, fazendo o
        # sistema "esquecer" o que ele mesmo já tinha dito.
        if role == "assistant" and isinstance(content, str):
            contents.append(types.Content(role="model", parts=[types.Part.from_text(text=content)]))
            continue

        # mensagem do assistente "ao vivo" com blocos (texto e/ou chamada de
        # tool), only aparece durante o loop de tool use dentro de uma
        # mesma chamada (não vem do histórico salvo)
        if role == "assistant" and isinstance(content, list):
            parts = []
            for bloco_raw in content:
                bloco = _bloco_para_dict(bloco_raw)
                if bloco.get("type") == "text" and bloco.get("text"):
                    parts.append(types.Part.from_text(text=bloco["text"]))
                elif bloco.get("type") == "tool_use":
                    nome = bloco.get("name")
                    tool_id = bloco.get("id")
                    if tool_id:
                        id_para_nome[tool_id] = nome
                    assinatura = bloco.get("thought_signature")
                    if assinatura:
                        # o Gemini 3.6 exige que a thought_signature emitida
                        # junto da chamada de função seja devolvida no turno
                        # seguinte — sem isso, a próxima chamada falha com 400
                        parts.append(types.Part(
                            function_call=types.FunctionCall(name=nome, args=bloco.get("input") or {}),
                            thought_signature=assinatura,
                        ))
                    else:
                        parts.append(types.Part.from_function_call(name=nome, args=bloco.get("input") or {}))
            if parts:
                contents.append(types.Content(role="model", parts=parts))
            continue

        # resultado de execução de tool, mandado de volta como "user"
        if role == "user" and isinstance(content, list):
            parts = []
            for item in content:
                if isinstance(item, dict) and item.get("type") == "tool_result":
                    nome = id_para_nome.get(item.get("tool_use_id"), "ferramenta_desconhecida")
                    parts.append(
                        types.Part.from_function_response(
                            name=nome,
                            response={"resultado": str(item.get("content", ""))},
                        )
                    )
            if parts:
                contents.append(types.Content(role="user", parts=parts))
            continue

    return contents


# ---------------------------------------------------------------------------
# Conversão: resposta do Gemini -> formato de resposta esperado (tipo Anthropic)
# ---------------------------------------------------------------------------

def _resposta_gemini_para_universal(response):
    blocos = []
    candidatos = getattr(response, "candidates", None) or []

    if candidatos and candidatos[0].content and candidatos[0].content.parts:
        for part in candidatos[0].content.parts:
            texto = getattr(part, "text", None)
            function_call = getattr(part, "function_call", None)
            assinatura = getattr(part, "thought_signature", None)
            if texto:
                blocos.append(SimpleNamespace(type="text", text=texto))
            elif function_call:
                args = dict(function_call.args) if function_call.args else {}
                blocos.append(SimpleNamespace(
                    type="tool_use",
                    name=function_call.name,
                    input=args,
                    id=f"call_{uuid.uuid4().hex[:12]}",
                    thought_signature=assinatura,
                ))

    if not blocos:
        blocos.append(SimpleNamespace(type="text", text=""))

    stop_reason = "tool_use" if any(b.type == "tool_use" for b in blocos) else "end_turn"
    return SimpleNamespace(content=blocos, stop_reason=stop_reason)


# ---------------------------------------------------------------------------
# Modo mock
# ---------------------------------------------------------------------------

def _resposta_mock(system_prompt: str, messages: list, tools: list | None):
    ultima_mensagem = ""
    for m in reversed(messages):
        if m.get("role") == "user" and isinstance(m.get("content"), str):
            ultima_mensagem = m["content"].lower()
            break

    if tools is None and "categoria" in system_prompt.lower():
        if any(p in ultima_mensagem for p in ["nota fiscal", "despesa", "r$", "lançamento", "gastei", "compra"]):
            categoria = "financeiro"
        elif any(p in ultima_mensagem for p in ["interesse", "orçamento", "contratar", "comprar", "meu nome"]):
            categoria = "vendas"
        else:
            categoria = "atendimento"
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text=json.dumps({"categoria": categoria}))],
            stop_reason="end_turn",
        )

    ja_chamou_tool = any(
        isinstance(m.get("content"), list)
        and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in m["content"])
        for m in messages
    )
    if ja_chamou_tool or not tools:
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text="[MOCK] Resposta simulada — dado salvo com sucesso no banco.")],
            stop_reason="end_turn",
        )

    primeira_tool = tools[0]
    nome_tool = primeira_tool["name"]
    input_simulado = {}
    if nome_tool == "registrar_lead":
        input_simulado = {"nome": "Lead de Teste (mock)", "contato": "mock@teste.com", "necessidade": ultima_mensagem[:80]}
    elif nome_tool == "categorizar_despesa":
        input_simulado = {"descricao_original": ultima_mensagem[:80], "categoria": "Outros", "valor": 99.9, "confianca_categorizacao": 0.5}
    elif nome_tool == "escalar_para_humano":
        input_simulado = {"motivo": "teste simulado", "pergunta_original": ultima_mensagem[:80]}
    elif nome_tool == "consultar_base_conhecimento":
        input_simulado = {"topico": ultima_mensagem[:40]}

    return SimpleNamespace(
        content=[SimpleNamespace(type="tool_use", name=nome_tool, input=input_simulado, id="mock_tool_1")],
        stop_reason="tool_use",
    )


# ---------------------------------------------------------------------------
# Função principal
# ---------------------------------------------------------------------------

def _registrar_consumo(response, duracao_ms: int) -> None:
    """Loga (INFO) só números: tokens de entrada, saída e total (se a resposta trouxer) e a duração."""
    uso = getattr(response, "usage_metadata", None)
    partes = []
    for rotulo, campo in (("entrada", "prompt_token_count"), ("saida", "candidates_token_count"), ("total", "total_token_count")):
        valor = getattr(uso, campo, None)
        if isinstance(valor, int):
            partes.append(f"{rotulo}={valor}")
    partes.append(f"duracao_ms={duracao_ms}")
    logger.info("Consumo da IA: " + " ".join(partes))


def call_claude(system_prompt: str, messages: list, tools: list | None = None, max_tokens: int = 1024):
    if MOCK_MODE:
        return _resposta_mock(system_prompt, messages, tools)

    if not _client:
        raise ValueError("GEMINI_API_KEY não foi encontrada nas variáveis de ambiente (.env).")

    contents = _mensagens_para_gemini_contents(messages)
    gemini_tools = _tools_anthropic_para_gemini(tools)

    config_base = dict(
        system_instruction=system_prompt or None,
        temperature=0.3,
        max_output_tokens=max_tokens,
        tools=gemini_tools,
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
    )

    inicio = time.monotonic()
    for tentativa in range(MAX_TENTATIVAS):
        restante = ORCAMENTO_TOTAL_SEGUNDOS - (time.monotonic() - inicio)
        # timeout explícito (em ms) por chamada, limitado ao que sobra do orçamento total
        config = types.GenerateContentConfig(
            **config_base,
            http_options=types.HttpOptions(timeout=int(min(LLM_TIMEOUT_SEGUNDOS, restante) * 1000)),
        )
        try:
            inicio_chamada = time.monotonic()
            response = _client.models.generate_content(
                model=GEMINI_MODEL,
                contents=contents,
                config=config,
            )
            _registrar_consumo(response, int((time.monotonic() - inicio_chamada) * 1000))
            return _resposta_gemini_para_universal(response)
        except Exception as exc:
            texto_erro = str(exc)
            codigo = getattr(exc, "code", None)
            cota_esgotada = codigo == 429 or "RESOURCE_EXHAUSTED" in texto_erro or "429" in texto_erro
            transitorio = (
                cota_esgotada
                or codigo == 503
                or "503" in texto_erro
                or "UNAVAILABLE" in texto_erro
                or codigo == 504  # Gateway Timeout
                or "504" in texto_erro
                or "DEADLINE_EXCEEDED" in texto_erro
                or isinstance(exc, (httpx.TimeoutException, TimeoutError))
            )
            espera = min(ESPERA_MAXIMA_SEGUNDOS, 2 ** tentativa) * random.uniform(0.5, 1.0)  # backoff exponencial com jitter
            restante = ORCAMENTO_TOTAL_SEGUNDOS - (time.monotonic() - inicio)
            if transitorio and tentativa < MAX_TENTATIVAS - 1 and restante > espera:
                time.sleep(espera)
                continue
            if cota_esgotada:
                raise RuntimeError(
                    "Cota da API de IA esgotada por hoje. Verifique o plano/limite "
                    "em https://aistudio.google.com ou troque o modelo em GEMINI_MODEL."
                ) from exc
            raise
