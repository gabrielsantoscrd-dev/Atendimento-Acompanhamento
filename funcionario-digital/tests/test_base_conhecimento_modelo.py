"""Modelo da base de conhecimento: cobre o que o assistente precisa, não passa na validação até ser preenchido
e a cópia do template de cliente fica idêntica. A base do piloto (dados fictícios) está preenchida e válida."""

from pathlib import Path

import pytest

from src.tools import knowledge_base as kb

RAIZ = Path(__file__).resolve().parents[1]
MODELO = RAIZ / "data" / "knowledge_base.TEMPLATE.md"
COPIAS = [RAIZ / "clientes" / "_template" / "data" / "knowledge_base.md"]
PILOTO = RAIZ / "clientes" / "clinica-vitalis" / "data" / "knowledge_base.md"


def _validar(monkeypatch, caminho):
    monkeypatch.setattr(kb, "KB_PATH", caminho)
    monkeypatch.setattr(kb, "_cache", None)
    kb.validar_base_conhecimento()


def test_modelo_traz_as_secoes_que_os_testes_mostraram_ser_necessarias():
    texto = MODELO.read_text(encoding="utf-8")
    for secao in ("Horário de funcionamento", "Endereço", "Serviços e preços", "Formas de pagamento",
                  "Descontos e pacotes", "Agendamento", "cancelamento", "Perguntas frequentes",
                  "O que o assistente não deve responder", "Quando escalar para humano"):
        assert f"## {secao}" in texto or secao in texto
    assert "Não temos desconto à vista" in texto  # orienta a dizer também o que NÃO existe


@pytest.mark.parametrize("caminho", [MODELO, *COPIAS], ids=lambda c: c.parent.parent.name + "/" + c.name)
def test_modelo_nao_preenchido_e_recusado_pela_validacao(monkeypatch, caminho):
    with pytest.raises(RuntimeError, match="campo"):
        _validar(monkeypatch, caminho)


@pytest.mark.parametrize("copia", COPIAS, ids=lambda c: c.parent.parent.name)
def test_copias_do_modelo_sao_identicas(copia):
    assert copia.read_text(encoding="utf-8") == MODELO.read_text(encoding="utf-8")


def test_exemplo_preenchido_continua_valido(monkeypatch):
    _validar(monkeypatch, RAIZ / "data" / "knowledge_base.exemplo.md")


def test_guia_existe_e_aponta_o_simulador():
    guia = (RAIZ / "data" / "knowledge_base.GUIA.md").read_text(encoding="utf-8")
    assert "scripts.simular_whatsapp" in guia and "Checklist" in guia and "NÃO existe" in guia
    assert "knowledge_base.GUIA.md" in (RAIZ / "README.md").read_text(encoding="utf-8")


@pytest.mark.skipif(not PILOTO.is_file(), reason="o piloto fica só na máquina local: pastas de clientes não são versionadas")
def test_base_do_piloto_esta_preenchida_valida_e_sem_campos_de_modelo(monkeypatch):
    _validar(monkeypatch, PILOTO)
    texto = PILOTO.read_text(encoding="utf-8")
    assert "[NOME DA EMPRESA]" not in texto and "Clínica Saúde & Vida" in texto
    for dado in ("07h30 às 19h00", "R$ 180,00", "Não aceitamos", "plano de saúde", "O assistente não confirma horário nem coleta CPF"):
        assert dado in texto
