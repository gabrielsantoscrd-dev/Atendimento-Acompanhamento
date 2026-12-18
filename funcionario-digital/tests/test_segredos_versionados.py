"""
Proteção contra segredos no repositório: varre TODOS os arquivos versionados (git ls-files) atrás de padrões de chaves
conhecidos. Em caso de falha mostra só o CAMINHO do arquivo e o NOME do padrão, nunca o valor encontrado.

Este arquivo não contém chaves de exemplo: os padrões são montados por pedaços e os exemplos de teste são gerados em
tempo de execução, para que a própria varredura não se acuse.
"""

import re
import subprocess
from pathlib import Path

import pytest

RAIZ_DO_PROJETO = Path(__file__).resolve().parents[1]

_B = "BEGIN"
PADROES = {
    "chave de API do Google (prefixo AIza)": re.compile("AI" + "za" + r"[0-9A-Za-z_\-]{30,}"),
    "chave da Anthropic (prefixo sk-ant-)": re.compile("sk" + "-ant-" + r"[0-9A-Za-z_\-]{10,}"),
    "chave com prefixo sk-": re.compile(r"(?<![0-9A-Za-z])sk" + "-" + r"[0-9A-Za-z_\-]{30,}"),
    "token do GitHub (prefixo ghp_)": re.compile("gh" + "p_" + r"[0-9A-Za-z]{20,}"),
    "token do Slack (prefixo xox)": re.compile("xo" + "x" + r"[abprs]-[0-9A-Za-z\-]{10,}"),
    "chave privada do age (AGE-SECRET-KEY-)": re.compile("AGE" + "-SECRET-" + "KEY-1" + r"[0-9A-Z]{20,}"),
    "bloco de chave privada": re.compile("-----" + _B + r" (?:[A-Z]+ )*PRIVATE KEY(?: BLOCK)?-----"),
}


def _arquivos_versionados() -> list[Path]:
    raiz_git = Path(subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=RAIZ_DO_PROJETO, capture_output=True,
                                   check=True, text=True).stdout.strip())
    # a partir da raiz do repositório (não da subpasta), para varrer TUDO o que está versionado
    saida = subprocess.run(["git", "ls-files", "-z"], cwd=raiz_git, capture_output=True, check=True).stdout
    return [raiz_git / p for p in saida.decode("utf-8").split("\0") if p]


def achados(textos: dict[str, str]) -> list[tuple[str, str]]:
    """(caminho, nome do padrão) de cada padrão que casa em cada texto. Nunca devolve o valor encontrado."""
    return sorted({(caminho, nome) for caminho, texto in textos.items() for nome, padrao in PADROES.items() if padrao.search(texto)})


def test_nenhum_arquivo_versionado_contem_chave_de_api_ou_segredo():
    textos = {}
    for caminho in _arquivos_versionados():
        if caminho.is_file():
            textos[caminho.as_posix()] = caminho.read_bytes().decode("utf-8", errors="ignore")
    assert len(textos) > 50  # a varredura de fato leu o projeto

    encontrados = achados(textos)

    # só caminho e nome do padrão na mensagem: o valor nunca é exibido
    assert not encontrados, "Segredo versionado em: " + "; ".join(f"{c} ({n})" for c, n in encontrados)


@pytest.mark.parametrize("nome, exemplo", [
    ("chave de API do Google (prefixo AIza)", "AI" + "za" + "x" * 35),
    ("chave da Anthropic (prefixo sk-ant-)", "sk" + "-ant-" + "x" * 20),
    ("chave com prefixo sk-", "sk" + "-" + "y" * 40),
    ("token do GitHub (prefixo ghp_)", "gh" + "p_" + "z" * 36),
    ("token do Slack (prefixo xox)", "xo" + "xb-" + "1" * 20),
    ("chave privada do age (AGE-SECRET-KEY-)", "AGE" + "-SECRET-" + "KEY-1" + "Q" * 50),
    ("bloco de chave privada", "-----" + "BEGIN" + " RSA PRIVATE KEY-----"),
    ("bloco de chave privada", "-----" + "BEGIN" + " PRIVATE KEY-----"),
])
def test_os_padroes_reconhecem_exemplos_gerados_em_tempo_de_execucao(nome, exemplo):
    assert (("arquivo.py", nome) in achados({"arquivo.py": f'chave = "{exemplo}"'}))


@pytest.mark.parametrize("texto", [
    "task-" + "a" * 40,  # sk- dentro de uma palavra não é chave
    "AI" + "za curta",
    "os.getenv(\"GEMINI_API_KEY\")",
    "ghp_ curto",
])
def test_os_padroes_nao_acusam_texto_comum(texto):
    assert achados({"arquivo.py": texto}) == []


def test_o_relatorio_de_falha_nao_traz_o_valor_encontrado():
    segredo = "AI" + "za" + "Q" * 35
    encontrados = achados({"x/y.py": f'k="{segredo}"'})
    mensagem = "; ".join(f"{c} ({n})" for c, n in encontrados)

    assert encontrados == [("x/y.py", "chave de API do Google (prefixo AIza)")]
    assert segredo not in mensagem and "QQQ" not in mensagem
