"""
Mostra o que AINDA FALTA adicionar para um cliente ir ao ar. Só nomes e situação: nenhum valor do .env é
exibido (nem parcialmente).

Uso:
    python -m scripts.conferir_cliente <nome-do-cliente>      # ex.: clinica-vitalis
    python -m scripts.conferir_cliente --pasta caminho/da/pasta/do/cliente

Confere, em clientes/<nome>/:
  - .env: variáveis obrigatórias preenchidas (não vazias, sem valor de exemplo, com o tamanho mínimo);
  - data/knowledge_base.md: preenchida (sem campos de modelo);
  - avisos: modo simulado da IA ligado, validação da base desligada, template de alerta ao dono ausente, tetos
    diários de respostas fora de uma faixa razoável, fuso horário do teto diário inválido.
Sai com código 0 quando nada obrigatório falta, e 1 caso contrário.
"""

import argparse
import re
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import dotenv_values

RAIZ = Path(__file__).resolve().parents[1]
CLIENTES_DIR = RAIZ / "clientes"

# (variável, onde obter/como preencher). O valor nunca é exibido.
OBRIGATORIAS = [
    ("CLIENTE_SLUG", "igual ao nome da pasta do cliente"),
    ("BUSINESS_NAME", "nome real do negócio (hoje o assistente se apresenta com ele)"),
    ("GEMINI_API_KEY", "chave da IA (Google AI Studio)"),
    ("SESSION_SECRET_KEY", "mínimo 32 caracteres; o novo_cliente já gera"),
    ("DASHBOARD_USER", "usuário do painel"),
    ("DASHBOARD_PASSWORD", "senha do painel (troque a de exemplo)"),
    ("OWNER_WHATSAPP_NUMBER", "WhatsApp do responsável, formato internacional, só dígitos"),
    ("WHATSAPP_PHONE_NUMBER_ID", "painel da Meta: WhatsApp > API Setup"),
    ("WHATSAPP_ACCESS_TOKEN", "token PERMANENTE de usuário do sistema (o de 24 h só serve para teste)"),
    ("WHATSAPP_APP_SECRET", "painel da Meta: Configurações do app > Básico"),
    ("WHATSAPP_VERIFY_TOKEN", "mínimo 32 caracteres; o novo_cliente já gera; vai também no painel da Meta"),
]
RECOMENDADAS = [
    ("WHATSAPP_TEMPLATE_ALERTA_DONO", "nome do template aprovado na Meta; sem ele o alerta ao dono só sai se ele conversou nas últimas 24 h"),
]
TAMANHO_MINIMO = {"SESSION_SECRET_KEY": 32, "WHATSAPP_VERIFY_TOKEN": 32}
VALORES_DE_EXEMPLO = ("coloqu", "troque", "nome-unico", "a-mesma", "sua-", "seu-", "preencha")
NOMES_DE_EXEMPLO = {"BUSINESS_NAME": {"Empresa Exemplo"}}


def _situacao(nome: str, valor: str | None, slug_da_pasta: str) -> str | None:
    """None se o campo está bom; senão o motivo (sem citar o valor)."""
    valor = (valor or "").strip().strip('"').strip("'")
    if not valor:
        return "vazio ou ausente"
    if valor.lower().startswith(VALORES_DE_EXEMPLO) or valor in NOMES_DE_EXEMPLO.get(nome, ()):
        return "ainda com o valor de exemplo"
    if nome in TAMANHO_MINIMO and len(valor) < TAMANHO_MINIMO[nome]:
        return f"curto demais (mínimo {TAMANHO_MINIMO[nome]} caracteres)"
    if nome == "OWNER_WHATSAPP_NUMBER" and len(re.sub(r"\D", "", valor)) < 10:
        return "número incompleto (use formato internacional, ex.: 5511999999999)"
    if nome == "CLIENTE_SLUG" and valor != slug_da_pasta:
        return "diferente do nome da pasta do cliente"
    return None


def _situacao_da_base(pasta: Path) -> str | None:
    """None se a base está preenchida; senão o motivo (vindo da própria validação da aplicação)."""
    from src.tools import knowledge_base

    caminho = pasta / "data" / "knowledge_base.md"
    knowledge_base.KB_PATH = caminho
    knowledge_base._cache = None
    try:
        knowledge_base.validar_base_conhecimento()
    except RuntimeError as exc:
        return str(exc).split(": ", 1)[-1].split(". Preencha")[0]
    return None


def conferir(pasta: Path) -> dict:
    """{'faltando': [(nome, motivo, dica)], 'recomendadas': [...], 'ok': [nome], 'base': motivo|None, 'avisos': [...]}"""
    env_path = pasta / ".env"
    if not env_path.exists():
        raise FileNotFoundError(f"{env_path} não existe. Crie o cliente com: python -m scripts.novo_cliente")
    valores = dotenv_values(env_path)
    slug = pasta.name

    faltando, ok = [], []
    for nome, dica in OBRIGATORIAS:
        motivo = _situacao(nome, valores.get(nome), slug)
        (faltando.append((nome, motivo, dica)) if motivo else ok.append(nome))
    recomendadas = [(n, "vazio ou ausente", d) for n, d in RECOMENDADAS if not (valores.get(n) or "").strip()]

    avisos = []
    if (valores.get("LLM_MOCK") or "").strip().lower() == "true":
        avisos.append("LLM_MOCK=true: a IA está simulada, o assistente não responde de verdade")
    if (valores.get("KNOWLEDGE_BASE_VALIDAR") or "").strip().lower() == "false":
        avisos.append("KNOWLEDGE_BASE_VALIDAR=false: a aplicação subiria com a base vazia (só para desenvolvimento)")
    if (valores.get("DATABASE_URL") or "").strip() and "sqlite" not in valores["DATABASE_URL"]:
        avisos.append("DATABASE_URL aponta para outro banco: confirme que é o do cliente")

    from src.core.retencao import VARIAVEIS_DE_RETENCAO

    for nome in VARIAVEIS_DE_RETENCAO:  # AVISO, nunca erro: o prazo é definido em contrato com o cliente
        bruto = (valores.get(nome) or "").strip()
        if not (bruto.isdigit() and int(bruto) > 0):
            avisos.append(f"{nome} não configurada (ausente, vazia, 0, inválida ou negativa): a retenção desta variável ficou "
                          "desligada e nenhum dado será apagado por esse prazo (defina conforme o contrato)")

    from src.core.limite_diario import (
        FAIXA_MAXIMA_INSTANCIA, FAIXA_MAXIMA_POR_CONTATO, FUSO_PADRAO, VARIAVEL_FUSO, VARIAVEL_INSTANCIA, VARIAVEL_POR_CONTATO,
    )

    # tetos diários de respostas (opcionais): AVISO se um valor deixaria o teto sem efeito; nunca mostra o valor
    for nome, maximo in ((VARIAVEL_POR_CONTATO, FAIXA_MAXIMA_POR_CONTATO), (VARIAVEL_INSTANCIA, FAIXA_MAXIMA_INSTANCIA)):
        bruto = (valores.get(nome) or "").strip()
        if not bruto:
            continue  # ausente: vale o padrão
        if not (bruto.isdigit() and int(bruto) > 0):
            avisos.append(f"{nome} inválida ou zero: o sistema usa o valor padrão")
        elif int(bruto) > maximo:
            avisos.append(f"{nome} acima de {maximo}: o teto diário deixa de proteger contra custo e abuso (revise o valor)")

    # fuso do "dia" do teto diário: AVISO se o nome não existe na base de fusos (nunca mostra o valor)
    fuso = (valores.get(VARIAVEL_FUSO) or "").strip()
    if fuso:
        try:
            ZoneInfo(fuso)
        except Exception:
            avisos.append(f"{VARIAVEL_FUSO} inválida: o sistema usa o padrão {FUSO_PADRAO} (use um nome como America/Sao_Paulo)")

    return {"faltando": faltando, "recomendadas": recomendadas, "ok": ok,
            "base": _situacao_da_base(pasta), "avisos": avisos}


def imprimir(pasta: Path, r: dict) -> None:
    print(f"=== Conferência do cliente: {pasta.name} ===\n")
    if r["ok"]:
        print("Prontos: " + ", ".join(r["ok"]) + "\n")
    if r["faltando"]:
        print("FALTA ADICIONAR no .env (obrigatório):")
        for nome, motivo, dica in r["faltando"]:
            print(f"  - {nome}: {motivo} — {dica}")
        print()
    print("Base de conhecimento: " + ("OK" if not r["base"] else f"FALTA — {r['base']}"))
    if r["recomendadas"]:
        print("\nRecomendado (não bloqueia):")
        for nome, motivo, dica in r["recomendadas"]:
            print(f"  - {nome}: {motivo} — {dica}")
    if r["avisos"]:
        print("\nAvisos:")
        for aviso in r["avisos"]:
            print(f"  - {aviso}")
    pendente = bool(r["faltando"] or r["base"])
    print("\n" + ("Ainda não está pronto para ir ao ar." if pendente else "Nada obrigatório falta. Siga o ONBOARDING_CLIENTE.md (testes e lançamento)."))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Mostra o que falta adicionar para um cliente ir ao ar (só nomes, sem valores).")
    ap.add_argument("cliente", nargs="?", help="nome da pasta em clientes/ (ex.: clinica-vitalis)")
    ap.add_argument("--pasta", help="caminho da pasta do cliente (alternativa ao nome)")
    args = ap.parse_args(argv)
    if not args.cliente and not args.pasta:
        ap.error("informe o nome do cliente ou --pasta")
    pasta = Path(args.pasta).resolve() if args.pasta else CLIENTES_DIR / args.cliente
    if not pasta.is_dir():
        print(f"Pasta não encontrada: {pasta}")
        return 2
    try:
        r = conferir(pasta)
    except FileNotFoundError as exc:
        print(exc)
        return 2
    imprimir(pasta, r)
    return 1 if (r["faltando"] or r["base"]) else 0


if __name__ == "__main__":
    sys.path.insert(0, str(RAIZ))
    sys.exit(main())
