"""A infraestrutura (compose, Caddyfile, env examples, novo_cliente e README) não depende mais da Evolution API."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

import scripts.novo_cliente as novo_cliente

PROJETO = Path(__file__).resolve().parents[1]
REPO = PROJETO.parent
# pastas de clientes não são versionadas: o piloto só é conferido onde ele existe (na máquina local)
PILOTO = PROJETO / "clientes" / "clinica-vitalis" / "docker-compose.yml"
COMPOSE_DO_PILOTO = [PILOTO] if PILOTO.is_file() else []
ARQUIVOS = [
    PROJETO / "docker-compose.yml", PROJETO / "Caddyfile", PROJETO / ".env.example", PROJETO / "README.md",
    PROJETO / "clientes" / "_template" / "docker-compose.yml", PROJETO / "clientes" / "_template" / ".env.example",
    *COMPOSE_DO_PILOTO, PROJETO / "scripts" / "novo_cliente.py",
    REPO / "docker-compose.yml", REPO / "Caddyfile", REPO / ".env.example",
]
COMPOSES_DE_CLIENTE = [
    PROJETO / "clientes" / "_template" / "docker-compose.yml",
    *COMPOSE_DO_PILOTO,
    REPO / "docker-compose.yml",
]


@pytest.mark.parametrize("arquivo", ARQUIVOS, ids=lambda a: str(a.relative_to(REPO)))
def test_arquivo_de_infra_nao_cita_a_evolution_api(arquivo):
    assert "evolution" not in arquivo.read_text(encoding="utf-8").lower()


@pytest.mark.parametrize("caminho, ignorado", [
    ("funcionario-digital/clientes/um-cliente/data/knowledge_base.md", True),
    ("funcionario-digital/clientes/um-cliente/docker-compose.yml", True),
    ("funcionario-digital/clientes/um-cliente/.env", True),
    ("funcionario-digital/clientes/_template/data/knowledge_base.md", False),
    ("funcionario-digital/clientes/_template/docker-compose.yml", False),
    ("funcionario-digital/clientes/_template/.env.example", False),
])
def test_o_gitignore_bloqueia_pastas_de_clientes_e_mantem_o_modelo(caminho, ignorado):
    # --no-index: avalia só as regras, mesmo para arquivos que já estejam versionados
    codigo = subprocess.run(["git", "check-ignore", "-q", "--no-index", caminho], cwd=REPO).returncode

    assert (codigo == 0) is ignorado


def test_compose_compartilhado_so_tem_o_caddy_e_a_rede():
    texto = (PROJETO / "docker-compose.yml").read_text(encoding="utf-8")
    servicos = re.findall(r"^  ([a-z0-9_-]+):\s*$", texto.split("\nservices:")[1].split("\nvolumes:")[0], flags=re.MULTILINE)

    assert servicos == ["caddy"]
    assert "8080" not in texto and "postgres" not in texto.lower()
    assert "name: funcionario-digital-net" in texto and "./Caddyfile:/etc/caddy/Caddyfile" in texto


def test_o_compose_compartilhado_tem_o_caddyfile_ao_lado():
    caddyfile = PROJETO / "Caddyfile"
    assert caddyfile.is_file()  # sem ele o Docker criaria uma PASTA no lugar do arquivo montado
    assert "app-" in caddyfile.read_text(encoding="utf-8")


@pytest.mark.parametrize("compose", COMPOSES_DE_CLIENTE, ids=lambda a: str(a.relative_to(REPO)))
def test_container_do_cliente_tem_nome_proprio_pelo_cliente_slug(compose):
    texto = compose.read_text(encoding="utf-8")

    assert "container_name: app-${CLIENTE_SLUG:?" in texto  # sem a variável o compose recusa subir
    assert "funcionario-digital-net" in texto


def test_env_do_template_tem_cliente_slug_e_nenhuma_variavel_da_evolution():
    linhas = (PROJETO / "clientes" / "_template" / ".env.example").read_text(encoding="utf-8").splitlines()

    assert "CLIENTE_SLUG=nome-unico-deste-cliente" in linhas
    assert not any(l.startswith("EVOLUTION_") for l in linhas)


def _criar(monkeypatch, tmp_path, nome, capsys=None):
    clientes = tmp_path / "clientes"
    if not (clientes / "_template").exists():
        shutil.copytree(PROJETO / "clientes" / "_template", clientes / "_template")
    monkeypatch.setattr(novo_cliente, "CLIENTES_DIR", clientes)
    monkeypatch.setattr(novo_cliente, "TEMPLATE", clientes / "_template")
    respostas = iter([nome, ""])
    monkeypatch.setattr("builtins.input", lambda *_: next(respostas))
    novo_cliente.main()
    return (clientes / novo_cliente.slugify(nome) / ".env").read_text(encoding="utf-8")


def test_novo_cliente_preenche_cliente_slug_com_o_nome_da_pasta(monkeypatch, tmp_path):
    conteudo = _criar(monkeypatch, tmp_path, "Clínica Aurora")

    assert re.findall(r"^CLIENTE_SLUG=(.*)$", conteudo, flags=re.MULTILINE) == ["clinica-aurora"]
    assert "EVOLUTION" not in conteudo and "nome-unico-deste-cliente" not in conteudo


def test_novo_cliente_orienta_sobre_meta_e_caddy_e_nao_sobre_a_evolution(monkeypatch, tmp_path, capsys):
    _criar(monkeypatch, tmp_path, "Loja Sol")
    saida = capsys.readouterr().out

    assert "evolution" not in saida.lower()
    for trecho in ("WHATSAPP_ACCESS_TOKEN", "WHATSAPP_PHONE_NUMBER_ID", "WHATSAPP_APP_SECRET", "OWNER_WHATSAPP_NUMBER",
                   "app-loja-sol:8000", "docker compose restart caddy", "/webhook/whatsapp", "WHATSAPP_VERIFY_TOKEN"):
        assert trecho in saida, trecho


def test_readme_de_producao_descreve_caddy_e_webhook_por_cliente():
    texto = (PROJETO / "README.md").read_text(encoding="utf-8")
    secao = texto[texto.index("## Produção — rodando vários clientes"):texto.index("## Migrações do banco")]

    assert "Caddy" in secao and "CLIENTE_SLUG" in secao and "/webhook/whatsapp" in secao
    assert "app-<nome-do-cliente>:8000" in secao and "Atenção" not in secao
