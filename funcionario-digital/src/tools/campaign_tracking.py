"""
Rastreamento confiável de origem de lead via tags de campanha.

Como funciona: o cliente (dono do negócio) cria anúncios "click-to-WhatsApp"
(Instagram Ads, Google Ads) usando um link no formato:

    https://wa.me/SEU_NUMERO?text=Ol%C3%A1!%20Tenho%20interesse%20%23promo-verao

Isso pré-preenche a mensagem do WhatsApp com uma tag no formato #codigo-da-campanha.
Quando a mensagem chega, extraímos a tag e consultamos o mapeamento em
data/campaign_tags.json para saber de qual canal/campanha ela veio.

Isso é dado ESTRUTURADO — não depende da IA interpretar a conversa, então é
confiável mesmo se o cliente final apagar parte do texto ou escrever algo
diferente do esperado (a tag, se presente, continua identificável).
"""

import json
import re
from pathlib import Path

CAMPAIGN_TAGS_PATH = Path(__file__).resolve().parents[2] / "data" / "campaign_tags.json"

_TAG_REGEX = re.compile(r"#([a-zA-Z0-9\-_]+)")

_cache: dict | None = None


def _carregar_mapeamento() -> dict:
    global _cache
    if _cache is None:
        if CAMPAIGN_TAGS_PATH.exists():
            _cache = json.loads(CAMPAIGN_TAGS_PATH.read_text(encoding="utf-8"))
        else:
            _cache = {}
    return _cache


def detectar_tag(texto: str) -> str | None:
    """Procura um padrão #tag na mensagem. Retorna a primeira tag encontrada (minúscula) ou None."""
    if not texto:
        return None
    match = _TAG_REGEX.search(texto)
    return match.group(1).lower() if match else None


def resolver_origem_campanha(texto: str) -> dict | None:
    """
    Detecta e resolve a tag de campanha de uma mensagem, retornando
    {"origem": ..., "campanha": ...} se a tag for conhecida, ou None se
    não houver tag ou ela não estiver cadastrada no mapeamento.
    """
    tag = detectar_tag(texto)
    if not tag:
        return None

    mapeamento = _carregar_mapeamento()
    dados = mapeamento.get(tag)
    if not dados:
        return {"origem": "anúncio (tag não cadastrada)", "campanha": tag}

    return {"origem": dados.get("origem", "anúncio"), "campanha": dados.get("campanha", tag)}


def gerar_link_whatsapp(numero: str, mensagem: str, tag: str) -> str:
    """
    Utilitário pra gerar o link pronto de anúncio click-to-WhatsApp com a tag
    embutida, pra facilitar a criação de campanhas.
    """
    from urllib.parse import quote

    texto_completo = f"{mensagem} #{tag}"
    return f"https://wa.me/{numero}?text={quote(texto_completo)}"
