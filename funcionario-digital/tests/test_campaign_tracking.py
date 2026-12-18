"""
Testes do rastreamento de origem via tag de campanha.
"""

from src.tools.campaign_tracking import detectar_tag, resolver_origem_campanha, gerar_link_whatsapp


def test_detectar_tag_presente():
    assert detectar_tag("Olá! Tenho interesse #promo-verao") == "promo-verao"


def test_detectar_tag_ausente():
    assert detectar_tag("Olá, quero saber mais sobre vocês") is None


def test_resolver_tag_cadastrada():
    resultado = resolver_origem_campanha("Oi #promo-verao")
    assert resultado["origem"] == "instagram-ads"
    assert resultado["campanha"] == "Promoção de Verão 2026"


def test_resolver_tag_nao_cadastrada():
    resultado = resolver_origem_campanha("Oi #campanha-inexistente-123")
    assert resultado is not None
    assert resultado["campanha"] == "campanha-inexistente-123"


def test_resolver_sem_tag():
    assert resolver_origem_campanha("Mensagem sem nenhuma tag") is None


def test_gerar_link_whatsapp():
    link = gerar_link_whatsapp("5511999999999", "Ola", "promo-verao")
    assert link.startswith("https://wa.me/5511999999999?text=")
    assert "promo-verao" in link
