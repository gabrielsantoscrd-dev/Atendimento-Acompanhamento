"""
Testes básicos do módulo de atendimento.

Como o módulo depende da API do Claude, os testes de integração completa
exigem ANTHROPIC_API_KEY configurada. Aqui testamos principalmente a parte
que NÃO depende de rede: leitura da base de conhecimento.
"""

from src.tools import knowledge_base


def test_carregar_base_conhecimento_contem_horario():
    conteudo = knowledge_base.carregar_base_conhecimento()
    assert "horário" in conteudo.lower() or "horario" in conteudo.lower()


def test_tool_definition_tem_campos_esperados():
    tool = knowledge_base.TOOL_DEFINITION
    assert tool["name"] == "consultar_base_conhecimento"
    assert "input_schema" in tool


def test_executar_retorna_string():
    resultado = knowledge_base.executar({"topico": "horário"})
    assert isinstance(resultado, str)
    assert len(resultado) > 0
