"""
Ajustes: texto fixo para mensagens que não são texto (com o aviso do SAMU), LOG_LEVEL ligado e a consistência
das variáveis entre o código e os três .env.example.
"""

import logging
import re
from pathlib import Path

import pytest

import src.logs.logger as logs
from src.config.business_config import MENSAGEM_APENAS_TEXTO

RAIZ = Path(__file__).resolve().parents[1]
EXEMPLOS = {
    "raiz": RAIZ.parent / ".env.example",
    "projeto": RAIZ / ".env.example",
    "template": RAIZ / "clientes" / "_template" / ".env.example",
}
SO_NO_TEMPLATE = {"CLIENTE_SLUG", "HOST_PORT"}


# ---- Mídia ----

def test_mensagem_de_midia_traz_o_texto_de_antes_e_o_aviso_do_samu_no_final():
    assert MENSAGEM_APENAS_TEXTO == (
        "Por enquanto só consigo ler mensagens de texto. Pode escrever sua dúvida por aqui? 🙂 "
        "Se for uma emergência, ligue para o SAMU (192)."
    )
    assert MENSAGEM_APENAS_TEXTO.startswith("Por enquanto só consigo ler mensagens de texto. Pode escrever sua dúvida por aqui? 🙂")
    assert MENSAGEM_APENAS_TEXTO.endswith("Se for uma emergência, ligue para o SAMU (192).")


# ---- LOG_LEVEL ----

@pytest.fixture
def nivel_do_logger():
    antes = logs.logger.level
    yield
    logs.logger.setLevel(antes)


def _avisos(caplog):
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING and "LOG_LEVEL" in r.getMessage()]


@pytest.mark.parametrize("valor, esperado", [
    ("DEBUG", logging.DEBUG), ("INFO", logging.INFO), ("WARNING", logging.WARNING), ("ERROR", logging.ERROR),
    ("CRITICAL", logging.CRITICAL), ("warning", logging.WARNING), (" error ", logging.ERROR),
])
def test_log_level_valido_e_aplicado_sem_aviso(monkeypatch, nivel_do_logger, caplog, valor, esperado):
    monkeypatch.setenv("LOG_LEVEL", valor)

    with caplog.at_level(logging.DEBUG, logger=logs.logger.name):
        logs._aplicar_nivel_do_log()
        assert logs.logger.level == esperado  # (dentro do bloco: o caplog restaura o nível ao sair)

    assert _avisos(caplog) == []


def test_sem_log_level_o_padrao_e_info_sem_aviso(monkeypatch, nivel_do_logger, caplog):
    monkeypatch.delenv("LOG_LEVEL", raising=False)

    with caplog.at_level(logging.DEBUG, logger=logs.logger.name):
        logs._aplicar_nivel_do_log()
        assert logs.logger.level == logging.INFO

    assert _avisos(caplog) == []


@pytest.mark.parametrize("valor", ["VERBOSE", "3", "info!", "banana"])
def test_log_level_invalido_volta_a_info_com_um_aviso_que_nao_repete_o_valor(monkeypatch, nivel_do_logger, caplog, valor):
    monkeypatch.setenv("LOG_LEVEL", valor)

    with caplog.at_level(logging.DEBUG, logger=logs.logger.name):
        logs._aplicar_nivel_do_log()
        assert logs.logger.level == logging.INFO

    avisos = _avisos(caplog)
    assert len(avisos) == 1 and "usando INFO" in avisos[0] and valor not in avisos[0]


def test_log_level_realmente_filtra_as_mensagens(monkeypatch, nivel_do_logger):
    monkeypatch.setenv("LOG_LEVEL", "ERROR")
    logs._aplicar_nivel_do_log()

    assert not logs.logger.isEnabledFor(logging.INFO) and not logs.logger.isEnabledFor(logging.WARNING)
    assert logs.logger.isEnabledFor(logging.ERROR)
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    logs._aplicar_nivel_do_log()
    assert logs.logger.isEnabledFor(logging.DEBUG)


# ---- Variáveis dos .env.example ----

def _nomes(caminho: Path) -> set[str]:
    return set(re.findall(r"^([A-Z][A-Z0-9_]+)=", caminho.read_text(encoding="utf-8"), flags=re.MULTILINE))


def _comentario_antes(caminho: Path, variavel: str) -> str:
    linhas = caminho.read_text(encoding="utf-8").splitlines()
    i = next(k for k, l in enumerate(linhas) if l.startswith(f"{variavel}="))
    j = i
    while j > 0 and linhas[j - 1].startswith("#"):
        j -= 1
    return " ".join(l.lstrip("# ").strip() for l in linhas[j:i])


def test_os_tres_exemplos_tem_o_mesmo_conjunto_de_nomes_exceto_cliente_slug_e_host_port():
    raiz, projeto, template = (_nomes(EXEMPLOS[k]) for k in ("raiz", "projeto", "template"))

    assert raiz == projeto == template - SO_NO_TEMPLATE
    assert SO_NO_TEMPLATE <= template and not (SO_NO_TEMPLATE & (raiz | projeto))  # só no template


@pytest.mark.parametrize("chave", list(EXEMPLOS))
def test_escalation_confidence_threshold_saiu_dos_exemplos(chave):
    assert "ESCALATION_CONFIDENCE_THRESHOLD" not in EXEMPLOS[chave].read_text(encoding="utf-8")


@pytest.mark.parametrize("chave", list(EXEMPLOS))
def test_redis_e_docs_estao_documentados_com_comentario(chave):
    caminho = EXEMPLOS[chave]
    texto = caminho.read_text(encoding="utf-8")
    assert re.search(r"^REDIS_HOST=$", texto, flags=re.MULTILINE)  # vazio
    assert "REDIS_PORT=6379" in texto and re.search(r"^ENABLE_DOCS=false$", texto, flags=re.MULTILINE)
    assert "VAZIA" in _comentario_antes(caminho, "REDIS_HOST") and "REDIS_PORT" in _comentario_antes(caminho, "REDIS_HOST")
    assert "/docs" in _comentario_antes(caminho, "ENABLE_DOCS") and "produção" in _comentario_antes(caminho, "ENABLE_DOCS")


def test_toda_variavel_lida_no_codigo_esta_nos_exemplos_e_vice_versa():
    codigo = "\n".join(p.read_text(encoding="utf-8") for p in (RAIZ / "src").rglob("*.py"))
    lidas = set(re.findall(r"(?:os\.getenv|_env|_dias_de_retencao)\(\s*[\"']([A-Z][A-Z0-9_]+)[\"']", codigo))
    lidas |= {"WHATSAPP_RETENCAO_CONCLUIDOS_DIAS"}  # lida em outra linha do mesmo cálculo
    from src.core.retencao import VARIAVEIS_DE_RETENCAO

    lidas |= set(VARIAVEIS_DE_RETENCAO)  # lidas em laço, por nome, em src/core/retencao.py
    from src.core.limite_diario import VARIAVEL_FUSO, VARIAVEL_INSTANCIA, VARIAVEL_POR_CONTATO

    lidas |= {VARIAVEL_POR_CONTATO, VARIAVEL_INSTANCIA, VARIAVEL_FUSO}  # lidas por nome via ler_limite em src/core/limite_diario.py
    exemplos = _nomes(EXEMPLOS["template"])

    assert sorted(lidas - exemplos) == []  # nada lido no código fica sem documentação
    so_fora_do_python = {"CLIENTE_SLUG", "HOST_PORT", "FORWARDED_ALLOW_IPS"}  # compose e Dockerfile
    assert sorted(exemplos - lidas - so_fora_do_python) == []  # nada documentado fica sem efeito


def test_backup_dir_nao_e_lida_por_ninguem_e_saiu_do_simulador():
    for caminho in list((RAIZ / "src").rglob("*.py")) + [RAIZ / "scripts" / "simular_whatsapp.py"]:
        assert "BACKUP_DIR" not in caminho.read_text(encoding="utf-8"), caminho
