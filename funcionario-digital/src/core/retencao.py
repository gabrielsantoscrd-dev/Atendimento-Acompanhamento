"""
Retenção automática por prazo dos dados pessoais guardados no banco (LGPD). Chamada pelo trabalhador do WhatsApp
no máximo 1 vez a cada 24 h, junto da retenção da caixa (whatsapp_worker._limpar_se_devido).

Cinco variáveis, todas opcionais (ausente, vazia ou 0 = NÃO apagar):
- RETENCAO_CONVERSAS_DIAS: apaga as linhas de mensagens_conversas mais antigas que N dias;
- RETENCAO_LOGS_DECISAO_DIAS: anula entrada, acao_tomada e contato de logs_decisao (módulo, confiança e datas ficam);
- RETENCAO_ATENDIMENTOS_DIAS: troca a pergunta dos atendimentos por "[removido]" e anula o contato (motivo e datas
  ficam);
- RETENCAO_LEADS_DIAS: troca nome, contato, necessidade e orçamento estimado dos leads sem atividade há N dias por "[removido]" (status,
  canal e datas ficam, para os relatórios);
- RETENCAO_CONTATOS_DIAS: apaga a linha da ficha do contato (tabela contatos) depois de N dias sem contato.
O valor mínimo é 2 dias (menor que isso vira 2, com WARNING). Valor inválido ou negativo = não apagar, com WARNING.

NUNCA toca em receitas e despesas. Tudo roda em lotes de 500 linhas e o log traz só CONTAGENS por tabela.
"""

import os
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, case, func, or_

from src.config.business_config import TEXTO_REMOVIDO
from src.db.models import Atendimento, Contato, Lead, LogDecisao, MensagemConversa
from src.logs.logger import logger

TAMANHO_DO_LOTE = 500
DIAS_MINIMOS = 2
VARIAVEIS_DE_RETENCAO = (
    "RETENCAO_CONVERSAS_DIAS",
    "RETENCAO_LOGS_DECISAO_DIAS",
    "RETENCAO_ATENDIMENTOS_DIAS",
    "RETENCAO_LEADS_DIAS",
    "RETENCAO_CONTATOS_DIAS",
)


def _ler_dias(nome: str) -> tuple[int | None, str | None]:
    """(dias, aviso). dias None = não apagar. O aviso (se houver) nunca cita o valor lido."""
    bruto = os.getenv(nome, "").strip()
    if not bruto:
        return None, None
    try:
        dias = int(bruto)
    except ValueError:
        return None, f"{nome} inválida (use um número inteiro de dias): a retenção desta variável está desligada."
    if dias == 0:
        return None, None
    if dias < 0:
        return None, f"{nome} negativa: a retenção desta variável está desligada."
    if dias < DIAS_MINIMOS:
        return DIAS_MINIMOS, f"{nome} abaixo do mínimo de {DIAS_MINIMOS} dias: usando {DIAS_MINIMOS}."
    return dias, None


def registrar_configuracao() -> None:
    """Na subida: um INFO por variável desligada e um WARNING por valor inválido ou abaixo do mínimo."""
    for nome in VARIAVEIS_DE_RETENCAO:
        dias, aviso = _ler_dias(nome)
        if aviso:
            logger.warning(aviso)
        elif dias is None:
            logger.info(f"{nome} não configurada: nenhum dado será apagado por esse prazo.")


def _limite(dias: int) -> datetime:
    """Instante de corte (UTC, sem fuso, como o banco guarda)."""
    return (datetime.now(timezone.utc) - timedelta(days=dias)).replace(tzinfo=None)


def em_lotes(db, modelo, filtros: list, atualizacao: dict | None = None) -> int:
    """Apaga (atualizacao None) ou atualiza as linhas que casam com `filtros`, em lotes de TAMANHO_DO_LOTE com um
    commit por lote. Os filtros precisam excluir as linhas já tratadas. Devolve quantas linhas foram afetadas."""
    total = 0
    while True:
        ids = [i for (i,) in db.query(modelo.id).filter(*filtros).order_by(modelo.id).limit(TAMANHO_DO_LOTE).all()]
        if not ids:
            return total
        consulta = db.query(modelo).filter(modelo.id.in_(ids))
        if atualizacao is None:
            consulta.delete(synchronize_session=False)
        else:
            consulta.update(atualizacao, synchronize_session=False)
        db.commit()
        total += len(ids)


def anonimizar_leads(db, filtros: list) -> int:
    """Troca nome, contato, necessidade e orçamento estimado (textos livres) dos leads que casam com `filtros` (e ainda
    não foram tratados) por "[removido]". Necessidade e orçamento nulos continuam nulos. Status, canal e datas ficam."""
    return em_lotes(
        db, Lead,
        [*filtros, or_(Lead.nome != TEXTO_REMOVIDO, Lead.contato != TEXTO_REMOVIDO,
                       and_(Lead.necessidade.isnot(None), Lead.necessidade != TEXTO_REMOVIDO),
                       and_(Lead.orcamento_estimado.isnot(None), Lead.orcamento_estimado != TEXTO_REMOVIDO))],
        {"nome": TEXTO_REMOVIDO, "contato": TEXTO_REMOVIDO,
         "necessidade": case((Lead.necessidade.isnot(None), TEXTO_REMOVIDO), else_=None),
         "orcamento_estimado": case((Lead.orcamento_estimado.isnot(None), TEXTO_REMOVIDO), else_=None)},
    )


def anonimizar_atendimentos(db, filtros: list) -> int:
    """Troca a pergunta dos atendimentos que casam com `filtros` por "[removido]" e ANULA o contato (motivo e datas
    ficam). Só pega o que ainda não foi tratado."""
    return em_lotes(
        db, Atendimento, [*filtros, or_(Atendimento.pergunta != TEXTO_REMOVIDO, Atendimento.contato.isnot(None))],
        {"pergunta": TEXTO_REMOVIDO, "contato": None},
    )


def anular_logs(db, filtros: list) -> int:
    """Anula entrada, acao_tomada e contato dos logs de decisão que casam com `filtros` (módulo, confiança e datas
    ficam). Só pega o que ainda não foi tratado."""
    return em_lotes(
        db, LogDecisao,
        [*filtros, or_(LogDecisao.entrada.isnot(None), LogDecisao.acao_tomada.isnot(None), LogDecisao.contato.isnot(None))],
        {"entrada": None, "acao_tomada": None, "contato": None},
    )


def aplicar_retencao(db) -> dict[str, int]:
    """Aplica as retenções configuradas. Devolve {tabela: linhas afetadas} só das que rodaram. Uma tabela que falha
    não impede as outras (o log traz só o tipo da exceção)."""
    contagens: dict[str, int] = {}
    tarefas = (
        ("mensagens_conversas", "RETENCAO_CONVERSAS_DIAS",
         lambda corte: em_lotes(db, MensagemConversa, [MensagemConversa.criado_em < corte])),
        ("logs_decisao", "RETENCAO_LOGS_DECISAO_DIAS",
         lambda corte: anular_logs(db, [LogDecisao.criado_em < corte])),
        ("atendimentos", "RETENCAO_ATENDIMENTOS_DIAS",
         lambda corte: anonimizar_atendimentos(db, [Atendimento.criado_em < corte])),
        ("leads", "RETENCAO_LEADS_DIAS",
         lambda corte: anonimizar_leads(db, [func.coalesce(Lead.ultimo_contato_em, Lead.criado_em) < corte])),
        ("contatos", "RETENCAO_CONTATOS_DIAS",
         lambda corte: em_lotes(db, Contato, [Contato.ultimo_contato_em < corte])),
    )
    for tabela, variavel, executar in tarefas:
        dias, aviso = _ler_dias(variavel)
        if aviso:
            logger.warning(aviso)
        if dias is None:
            continue
        try:
            contagens[tabela] = executar(_limite(dias))
        except Exception as exc:
            db.rollback()
            logger.error(f"Retenção de {tabela} falhou: {type(exc).__name__}")
    if contagens:
        logger.info("Retenção por prazo (contagens): " + ", ".join(f"{t}={n}" for t, n in contagens.items()) + ".")
    return contagens
