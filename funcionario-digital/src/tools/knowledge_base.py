"""
Busca simples na base de conhecimento (data/knowledge_base.md).

Isso é uma versão simplificada de RAG: carrega o arquivo inteiro em memória
e deixa o próprio Claude localizar a informação relevante dentro do contexto.
Para uma base maior, o próximo passo seria trocar por embeddings + busca
vetorial (ex: chromadb, pgvector), mas para um MVP isso é suficiente e
muito mais simples de manter.
"""

import re
from pathlib import Path

KB_PATH = Path(__file__).resolve().parents[2] / "data" / "knowledge_base.md"

_cache: str | None = None


def carregar_base_conhecimento() -> str:
    """Carrega (com cache em memória) o conteúdo da base de conhecimento."""
    global _cache
    if _cache is None:
        _cache = KB_PATH.read_text(encoding="utf-8")
    return _cache


TAMANHO_MINIMO_UTIL = 200

# Campos de modelo (data/knowledge_base.TEMPLATE.md): "[NOME DA EMPRESA]" no título e
# textos entre colchetes que começam a linha, como "[Ex: ...]", "[Liste ...]" ou
# "[Se aplicável ...]". Links markdown ("[texto](url)") não contam.
_NOME_DE_MODELO = "[NOME DA EMPRESA]"
_CAMPO_DE_MODELO = re.compile(r"^[ \t]*\[(?![^\]\n]*\]\()[^\n]*", re.MULTILINE)


def validar_base_conhecimento() -> None:
    """
    Levanta RuntimeError (com o caminho esperado e o que falta) se a base de conhecimento
    estiver ausente, vazia, com menos de TAMANHO_MINIMO_UTIL caracteres úteis (sem espaços
    e sem linhas de título "#") ou ainda com campos de modelo por preencher.
    """
    try:
        texto = carregar_base_conhecimento()
    except FileNotFoundError as exc:
        raise RuntimeError(
            f"Base de conhecimento não encontrada em {KB_PATH}: o arquivo não existe. "
            "Crie-o a partir do modelo (knowledge_base.TEMPLATE.md) e preencha com os dados reais do negócio."
        ) from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise RuntimeError(
            f"Base de conhecimento em {KB_PATH} não pôde ser lida ({type(exc).__name__}). "
            "Verifique a permissão do arquivo e se ele está em UTF-8."
        ) from exc

    problemas = []
    uteis = sum(len("".join(linha.split())) for linha in texto.splitlines() if not linha.lstrip().startswith("#"))
    if uteis == 0:
        problemas.append("o arquivo está vazio")
    elif uteis < TAMANHO_MINIMO_UTIL:
        problemas.append(f"tem só {uteis} caracteres úteis (mínimo {TAMANHO_MINIMO_UTIL})")

    campos = [m.group(0).strip()[:50] for m in _CAMPO_DE_MODELO.finditer(texto)]
    if _NOME_DE_MODELO in texto:
        campos.insert(0, _NOME_DE_MODELO)
    if campos:
        problemas.append(f"ainda tem {len(campos)} campo(s) de modelo por preencher, como: {campos[0]}")

    if problemas:
        raise RuntimeError(
            f"Base de conhecimento inválida em {KB_PATH}: " + "; ".join(problemas) + ". "
            "Preencha o arquivo com os dados reais do negócio "
            "(ou defina KNOWLEDGE_BASE_VALIDAR=false apenas em desenvolvimento)."
        )


# Definição da tool no formato esperado pela API do Claude (tool use)
TOOL_DEFINITION = {
    "name": "consultar_base_conhecimento",
    "description": (
        "Consulta a base de conhecimento da empresa (horários, serviços, "
        "preços, políticas) para responder dúvidas de clientes."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "topico": {
                "type": "string",
                "description": "O tópico ou palavra-chave que o cliente está perguntando sobre",
            }
        },
        "required": ["topico"],
    },
}


def executar(input_data: dict) -> str:
    """
    Executa a tool: por ora retorna a base inteira (o Claude filtra o que
    é relevante). Em uma versão mais robusta, faria busca semântica aqui.
    """
    return carregar_base_conhecimento()
