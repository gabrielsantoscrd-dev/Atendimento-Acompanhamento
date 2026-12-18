"""
Exporta ou apaga os dados de UM contato (pedido do titular, LGPD). Só imprime CONTAGENS e o contato mascarado:
nunca textos de mensagens.

Uso (a partir de funcionario-digital/):
  python -m scripts.dados_do_contato exportar --contato 5511987654321 --saida ../exportacao.json --banco clientes/<cliente>/data/funcionario_digital.db
  python -m scripts.dados_do_contato apagar   --contato 5511987654321 --banco clientes/<cliente>/data/funcionario_digital.db
  python -m scripts.dados_do_contato apagar   --contato 5511987654321 --banco ... --confirmar

--banco é o arquivo SQLite (sem ele, vale DATABASE_URL). O número é aceito com ou sem o nono dígito e com qualquer
formatação. O arquivo exportado NUNCA pode ficar dentro do repositório.

apagar roda por padrão em SIMULAÇÃO (só conta). Com --confirmar, faz ANTES um backup do banco (mesmo mecanismo da
aplicação; se o backup falhar, nada é apagado) e então:
  - apaga as linhas de mensagens_conversas e whatsapp_eventos do contato;
  - troca nome, contato, necessidade e orçamento estimado dos leads do contato por "[removido]";
  - troca a pergunta dos atendimentos do contato por "[removido]" e anula o contato deles (achados pela UNIÃO de dois
    vínculos: a coluna contato, gravada desde a migração 0004, e o lead_id dos leads do contato; sem duplicar);
  - anula entrada, acao_tomada e contato dos logs de decisão do contato (coluna contato, desde a migração 0004);
  - apaga a ficha do contato (tabela contatos, migração 0005).
Linhas de atendimentos e de logs_decisao gravadas ANTES da migração 0004 não têm contato: os atendimentos antigos só
são achados se tiverem lead_id, e os logs antigos só saem pela retenção por prazo. NUNCA toca em receitas e despesas.
"""

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

RAIZ = Path(__file__).resolve().parents[1]
RAIZ_DO_REPOSITORIO = RAIZ.parent if (RAIZ.parent / ".git").exists() else RAIZ

NAO_VINCULAVEL = [
    "linhas de logs_decisao e de atendimentos gravadas ANTES da migração 0004 (sem a coluna contato; os atendimentos "
    "antigos sem lead_id também): só saem pela retenção por prazo",
    "cache do Redis (chat:<contato>): expira sozinho em 24 h e não é tocado por este script",
    "backups do banco: mantêm o dado até a rotação (BACKUP_INTERVAL_HORAS x 7 cópias)",
]
NAO_TOCADO = "receitas e despesas NÃO são tocadas (nem exportadas) por este script"


def _preparar_ambiente(banco: str | None) -> str:
    """Define DATABASE_URL (o backup da aplicação lê dela) e devolve a URL. O banco precisa existir."""
    if banco:
        caminho = Path(banco).resolve()
        if not caminho.is_file():
            raise FileNotFoundError(f"Banco não encontrado: {caminho}")
        url = f"sqlite:///{caminho.as_posix()}"
        os.environ["DATABASE_URL"] = url
    else:
        url = os.getenv("DATABASE_URL", "")
        if not url:
            raise FileNotFoundError("Informe --banco ou defina DATABASE_URL.")
    return url


def _formas_do_contato(contato: str) -> set[str]:
    """Todas as formas de gravação do número (com e sem o nono dígito) mais o texto informado (ex.: e-mail)."""
    from src.core.auth import variantes_do_numero

    return variantes_do_numero(contato) | ({contato.strip()} if contato.strip() else set())


def localizar(db, contato: str) -> dict:
    """Linhas do contato: ids de mensagens, eventos, leads, atendimentos (UNIÃO do vínculo por contato e por lead_id,
    sem duplicar) e logs de decisão (por contato)."""
    from src.db.models import Atendimento, Contato, Lead, LogDecisao, MensagemConversa, WhatsAppEvento
    from src.tools.crm import lead_e_do_remetente

    formas = _formas_do_contato(contato)
    mensagens = [i for (i,) in db.query(MensagemConversa.id).filter(MensagemConversa.contato.in_(formas)).all()]
    eventos = [i for (i,) in db.query(WhatsAppEvento.id).filter(WhatsAppEvento.contato.in_(formas)).all()]
    leads = [
        lead.id for lead in db.query(Lead).filter(Lead.contato.isnot(None)).all()
        if lead.contato in formas or lead_e_do_remetente(lead, contato)
    ]
    por_lead = (
        {i for (i,) in db.query(Atendimento.id).filter(Atendimento.lead_id.in_(leads)).all()} if leads else set()
    )
    por_contato = {i for (i,) in db.query(Atendimento.id).filter(Atendimento.contato.in_(formas)).all()}
    logs = [i for (i,) in db.query(LogDecisao.id).filter(LogDecisao.contato.in_(formas)).all()]
    fichas = [i for (i,) in db.query(Contato.id).filter(Contato.contato.in_(formas)).all()]
    return {"mensagens_conversas": mensagens, "whatsapp_eventos": eventos, "leads": leads,
            "atendimentos": sorted(por_lead | por_contato), "logs_decisao": logs, "contatos": fichas}


def _linha(obj, colunas: tuple[str, ...]) -> dict:
    saida = {}
    for coluna in colunas:
        valor = getattr(obj, coluna)
        saida[coluna] = valor.isoformat() if isinstance(valor, datetime) else valor
    return saida


def exportar(db, contato: str) -> dict:
    """Todos os dados do contato (com textos!) em um dicionário, para o arquivo JSON."""
    from src.db.models import Atendimento, Contato, Lead, LogDecisao, MensagemConversa, WhatsAppEvento

    achados = localizar(db, contato)

    def _buscar(modelo, ids, colunas):
        if not ids:
            return []
        return [_linha(o, colunas) for o in db.query(modelo).filter(modelo.id.in_(ids)).order_by(modelo.id).all()]

    return {
        "exportado_em": datetime.now(timezone.utc).isoformat(),
        "mensagens_conversas": _buscar(MensagemConversa, achados["mensagens_conversas"], ("id", "role", "conteudo", "criado_em")),
        "whatsapp_eventos": _buscar(WhatsAppEvento, achados["whatsapp_eventos"],
                                    ("id", "wamid", "tipo", "texto", "resposta", "status", "enviado_em", "recebido_em")),
        "leads": _buscar(Lead, achados["leads"], (
            "id", "nome", "contato", "origem", "campanha", "necessidade", "orcamento_estimado", "urgencia", "status",
            "score_qualificacao", "criado_em", "ultimo_contato_em")),
        "atendimentos": _buscar(
            Atendimento, achados["atendimentos"], ("id", "lead_id", "contato", "canal", "pergunta", "motivo", "criado_em")),
        "logs_decisao": _buscar(
            LogDecisao, achados["logs_decisao"],
            ("id", "modulo", "entrada", "acao_tomada", "ferramentas_usadas", "escalado", "confianca", "criado_em")),
        "ficha_do_contato": _buscar(
            Contato, achados["contatos"],
            ("id", "contato", "nome", "assunto", "situacao", "detalhe", "primeiro_contato_em", "ultimo_contato_em", "conversas",
             "atualizado_em")),
        "nao_vinculavel_a_um_contato": NAO_VINCULAVEL,
        "nao_incluido": NAO_TOCADO,
    }


def apagar(db, contato: str) -> dict[str, int]:
    """Apaga mensagens e eventos do contato, anonimiza seus leads e atendimentos e anula seus logs de decisão. Devolve
    as contagens."""
    from src.core.retencao import anonimizar_atendimentos, anonimizar_leads, anular_logs, em_lotes
    from src.db.models import Atendimento, Contato, Lead, LogDecisao, MensagemConversa, WhatsAppEvento

    achados = localizar(db, contato)
    contagens = {
        "mensagens_conversas": em_lotes(db, MensagemConversa, [MensagemConversa.id.in_(achados["mensagens_conversas"])])
        if achados["mensagens_conversas"] else 0,
        "whatsapp_eventos": em_lotes(db, WhatsAppEvento, [WhatsAppEvento.id.in_(achados["whatsapp_eventos"])])
        if achados["whatsapp_eventos"] else 0,
        "atendimentos": anonimizar_atendimentos(db, [Atendimento.id.in_(achados["atendimentos"])])
        if achados["atendimentos"] else 0,
        "logs_decisao": anular_logs(db, [LogDecisao.id.in_(achados["logs_decisao"])]) if achados["logs_decisao"] else 0,
        "leads": anonimizar_leads(db, [Lead.id.in_(achados["leads"])]) if achados["leads"] else 0,
        "contatos": em_lotes(db, Contato, [Contato.id.in_(achados["contatos"])]) if achados["contatos"] else 0,
    }
    return contagens


def _caminho_de_saida(saida: str) -> Path:
    caminho = Path(saida).resolve()
    if caminho == RAIZ_DO_REPOSITORIO or RAIZ_DO_REPOSITORIO in caminho.parents:
        raise ValueError("A saída não pode ficar dentro do repositório (o arquivo tem dados pessoais). Use outra pasta.")
    return caminho


def _imprimir_avisos() -> None:
    print("\nO que NÃO é vinculável a um contato (e não é tocado por este script):")
    for item in NAO_VINCULAVEL:
        print(f"  - {item}")
    print(f"  - {NAO_TOCADO}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Exporta ou apaga os dados de um contato (só imprime contagens).")
    sub = ap.add_subparsers(dest="comando", required=True)
    for nome, ajuda in (("exportar", "grava os dados do contato em um JSON fora do repositório"),
                        ("apagar", "apaga/anonimiza os dados do contato (simulação, a menos que --confirmar)")):
        p = sub.add_parser(nome, help=ajuda)
        p.add_argument("--contato", required=True, help="número do contato (com ou sem o nono dígito)")
        p.add_argument("--banco", help="arquivo SQLite do cliente (sem ele, vale DATABASE_URL)")
        if nome == "exportar":
            p.add_argument("--saida", required=True, help="arquivo JSON de saída (fora do repositório)")
        else:
            p.add_argument("--confirmar", action="store_true", help="aplica de verdade (faz backup antes)")
    args = ap.parse_args(argv)

    sys.path.insert(0, str(RAIZ))
    try:
        url = _preparar_ambiente(args.banco)
        from src.logs.logger import mascarar_telefone

        if not _formas_do_contato(args.contato):
            print("Contato inválido.")
            return 2
        saida = _caminho_de_saida(args.saida) if args.comando == "exportar" else None
    except (FileNotFoundError, ValueError) as exc:
        print(exc)
        return 2

    engine = create_engine(url)
    db = sessionmaker(bind=engine)()
    try:
        mascarado = mascarar_telefone("".join(c for c in args.contato if c.isdigit()) or args.contato)
        print(f"Contato: {mascarado}")
        try:
            if args.comando == "exportar":
                dados = exportar(db, args.contato)
                saida.parent.mkdir(parents=True, exist_ok=True)
                saida.write_text(json.dumps(dados, ensure_ascii=False, indent=2), encoding="utf-8")
                print("Exportado (contagens): " + ", ".join(
                    f"{t}={len(dados[t])}" for t in ("mensagens_conversas", "whatsapp_eventos", "leads", "atendimentos", "logs_decisao",
                                                      "ficha_do_contato")))
                print(f"Arquivo gravado em: {saida}")
                _imprimir_avisos()
                return 0

            achados = localizar(db, args.contato)
            encontrados = {k: len(v) for k, v in achados.items()}
            print("Encontrados: " + ", ".join(f"{t}={n}" for t, n in encontrados.items()))
            if not args.confirmar:
                print("SIMULAÇÃO: nada foi alterado. Rode de novo com --confirmar para aplicar (faz backup antes).")
                _imprimir_avisos()
                return 0

            from src.db.backup import realizar_backup_banco

            if realizar_backup_banco() is None:
                print("O backup antes de apagar falhou: NADA foi apagado. Corrija o backup e tente de novo.")
                return 3
            print("Backup do banco feito.")
            contagens = apagar(db, args.contato)
            print("Apagado/anonimizado (contagens): " + ", ".join(f"{t}={n}" for t, n in contagens.items()))
            _imprimir_avisos()
            return 0
        except SQLAlchemyError as exc:
            print(f"Falha ao ler o banco ({type(exc).__name__}). O schema está migrado?")
            return 2
    finally:
        db.close()
        engine.dispose()


if __name__ == "__main__":
    sys.exit(main())
