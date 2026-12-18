"""
Cria a estrutura de um novo cliente a partir do template, já preenchendo
o essencial (nome, porta) — pra você não precisar copiar/editar arquivos
manualmente toda vez que fechar um cliente novo.

Uso:
    python -m scripts.novo_cliente

O script pergunta o nome do cliente e a porta, e gera:
    clientes/<nome-do-cliente>/
        docker-compose.yml   (copiado do template)
        .env                 (copiado do template, já com nome/porta preenchidos)
        data/                (pasta vazia, o banco será criado no primeiro uso)

Depois é só:
    1. Editar clientes/<nome-do-cliente>/.env com as chaves reais (IA, credenciais da Meta, senha do
       dashboard, número do dono)
    2. Preencher clientes/<nome-do-cliente>/data/knowledge_base.md
    3. cd clientes/<nome-do-cliente> && docker compose -p cliente-<nome> up -d --build
    4. Acrescentar o domínio do cliente no Caddyfile e cadastrar o webhook no painel da Meta
"""

import re
import secrets
import shutil
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
TEMPLATE = RAIZ / "clientes" / "_template"
CLIENTES_DIR = RAIZ / "clientes"


def slugify(texto: str) -> str:
    """Transforma 'Clínica Vitalis' em 'clinica-vitalis'."""
    texto = texto.lower().strip()
    texto = re.sub(r"[áàâã]", "a", texto)
    texto = re.sub(r"[éê]", "e", texto)
    texto = re.sub(r"[íî]", "i", texto)
    texto = re.sub(r"[óôõ]", "o", texto)
    texto = re.sub(r"[ú]", "u", texto)
    texto = re.sub(r"[ç]", "c", texto)
    texto = re.sub(r"[^a-z0-9]+", "-", texto)
    return texto.strip("-")


def proxima_porta_livre() -> int:
    """Sugere a próxima porta disponível olhando os clientes já criados."""
    portas_em_uso = set()
    if CLIENTES_DIR.exists():
        for pasta in CLIENTES_DIR.iterdir():
            env_path = pasta / ".env"
            if env_path.exists():
                conteudo = env_path.read_text(encoding="utf-8")
                match = re.search(r"HOST_PORT=(\d+)", conteudo)
                if match:
                    portas_em_uso.add(int(match.group(1)))
    porta = 8001
    while porta in portas_em_uso:
        porta += 1
    return porta


def main():
    print("=== Criar novo cliente — Funcionário Digital ===\n")

    nome_negocio = input("Nome do negócio (ex: Clínica Vitalis): ").strip()
    if not nome_negocio:
        print("Nome não pode ser vazio.")
        return

    slug = slugify(nome_negocio)
    destino = CLIENTES_DIR / slug

    if destino.exists():
        print(f"Já existe um cliente em clientes/{slug}/. Escolha outro nome ou remova a pasta antes.")
        return

    porta_sugerida = proxima_porta_livre()
    porta_input = input(f"Porta para este cliente [{porta_sugerida}]: ").strip()
    porta = int(porta_input) if porta_input else porta_sugerida

    # copia a estrutura do template
    shutil.copytree(TEMPLATE, destino)
    (destino / "data").mkdir(exist_ok=True)

    # preenche o .env com nome e porta
    env_path = destino / ".env.example"
    env_final = destino / ".env"
    conteudo = env_path.read_text(encoding="utf-8")
    conteudo = conteudo.replace("HOST_PORT=8001", f"HOST_PORT={porta}")
    conteudo = conteudo.replace("BUSINESS_NAME=Empresa Exemplo", f"BUSINESS_NAME={nome_negocio}")
    conteudo = conteudo.replace("CLIENTE_SLUG=nome-unico-deste-cliente", f"CLIENTE_SLUG={slug}")
    # segredos únicos por cliente (chave de sessão do login e token de verificação do webhook).
    # WHATSAPP_APP_SECRET, WHATSAPP_ACCESS_TOKEN e WHATSAPP_PHONE_NUMBER_ID ficam vazios para o operador preencher.
    for nome_segredo in ("SESSION_SECRET_KEY", "WHATSAPP_VERIFY_TOKEN"):
        linha_segredo = f"{nome_segredo}={secrets.token_urlsafe(48)}"
        conteudo, substituicoes = re.subn(
            rf"^{nome_segredo}=.*$", lambda _: linha_segredo, conteudo, flags=re.MULTILINE
        )
        if not substituicoes:  # o template pode não ter a linha
            conteudo = conteudo.rstrip("\n") + f"\n\n# {nome_segredo} (único por cliente)\n{linha_segredo}\n"
    env_final.write_text(conteudo, encoding="utf-8")
    env_path.unlink()  # remove o .env.example copiado, já virou .env

    print(f"\nCliente criado em: clientes/{slug}/")
    print(f"Porta reservada: {porta}")
    print("\nPróximos passos:")
    print(
        f"  1. Edite clientes/{slug}/.env com as chaves reais (IA, credenciais da Meta: WHATSAPP_ACCESS_TOKEN, "
        "WHATSAPP_PHONE_NUMBER_ID e WHATSAPP_APP_SECRET; senha do dashboard; OWNER_WHATSAPP_NUMBER)"
    )
    print(f"  2. Preencha clientes/{slug}/data/knowledge_base.md com os dados do negócio")
    print(f"  3. cd clientes/{slug} && docker compose -p cliente-{slug} up -d --build")
    print(f"  4. Acrescente no Caddyfile o domínio do cliente apontando para app-{slug}:8000 e rode: docker compose restart caddy")
    print(
        "  5. No painel da Meta, cadastre o webhook https://DOMINIO-DO-CLIENTE/webhook/whatsapp com o "
        f"WHATSAPP_VERIFY_TOKEN gerado em clientes/{slug}/.env e assine o campo messages"
    )


if __name__ == "__main__":
    main()
