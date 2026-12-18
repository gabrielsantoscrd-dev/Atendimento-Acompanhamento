"""
Vínculo por contato (migração 0004): atendimentos e logs_decisao ganham a coluna contato, gravada SEMPRE com o
remetente injetado pelo código. O script dados_do_contato e a retenção por prazo passam a usá-la; leads anonimizados
também perdem a necessidade; eventos em erro são apagados depois do prazo, sem reabrir a deduplicação da Meta.
"""

import hashlib
import json
import logging
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy import String, create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import scripts.dados_do_contato as script
import src.core.agent as agent
import src.core.retencao as retencao
import src.core.whatsapp_worker as trabalhador
import src.db.migracoes as migracoes
from src.config.business_config import TEXTO_REMOVIDO
from src.db.models import Atendimento, Base, Lead, LogDecisao, WhatsAppEvento
from src.modules.atendimento import handler as atendimento
from src.modules.financeiro import categorizer
from src.modules.vendas import qualification
from src.tools import escalate
from src.logs.logger import registrar_decisao
from tests.test_autorizacao_financeiro import _chamada
from tests.test_llm_resilience import gemini  # noqa: F401  (fixture: cliente Gemini falso)
from tests.test_webhook_auth import (  # noqa: F401  (fixtures e helpers)
    ambiente, app_whatsapp, banco_whatsapp, eventos, payload_texto, postar, subir_app,
)

CLIENTE = "5511987654321"  # o remetente
CLIENTE_SEM_NONO = "551187654321"
OUTRO = "5521955554444"
SEGREDOS = ["PERGUNTA-SECRETA", "ENTRADA-SECRETA", "ACAO-SECRETA", "NECESSIDADE-SECRETA", "NOME-SECRETO", CLIENTE, CLIENTE_SEM_NONO]


def _ha(dias: float) -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=dias)


@pytest.fixture
def alertas(monkeypatch):
    for nome in ("notificar_escalonamento", "notificar_emergencia", "notificar_crise"):
        monkeypatch.setattr(f"src.tools.escalate.{nome}", lambda *a, **k: None)
    monkeypatch.setattr("src.tools.conversation_history._redis_client", None)


@pytest.fixture
def db(alertas):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    sessao = sessionmaker(bind=engine)()
    yield sessao
    sessao.close()


# ---------------------------------------------------------------------------
# 1. Migração 0004
# ---------------------------------------------------------------------------

@pytest.mark.migracoes_reais
def test_0004_aplica_sobre_um_banco_na_revisao_0003_com_dados_faz_backup_e_preserva(tmp_path, monkeypatch):
    caminho = tmp_path / "dados" / "app.db"
    url = f"sqlite:///{caminho.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    caminho.parent.mkdir()
    command.upgrade(migracoes._config_alembic(url), "0003")
    con = sqlite3.connect(caminho)
    con.execute("INSERT INTO leads (nome, contato) VALUES ('Ana', '5511900001111')")
    con.execute("INSERT INTO atendimentos (lead_id, canal, pergunta, motivo, escalado_para_humano) VALUES (1, 'whatsapp', 'antiga', 'm', 1)")
    con.execute("INSERT INTO atendimentos (canal, pergunta, escalado_para_humano) VALUES ('chat', 'sem lead', 0)")
    con.execute("INSERT INTO logs_decisao (modulo, entrada, acao_tomada, confianca) VALUES ('atendimento', 'e', 'a', 0.9)")
    con.commit()
    for tabela in ("atendimentos", "logs_decisao"):
        assert "contato" not in [r[1] for r in con.execute(f"PRAGMA table_info({tabela})")]
    con.close()

    migracoes.aplicar_migracoes()  # versionado e pendente: backup antes, depois o upgrade

    con = sqlite3.connect(caminho)
    try:
        for tabela in ("atendimentos", "logs_decisao"):
            colunas = {r[1]: r for r in con.execute(f"PRAGMA table_info({tabela})")}
            assert "contato" in colunas and colunas["contato"][3] == 0  # anulável
            assert colunas["contato"][2].upper().startswith("VARCHAR(200)")
            assert f"ix_{tabela}_contato" in [r[1] for r in con.execute(f"PRAGMA index_list({tabela})")]  # indexada
        assert con.execute("SELECT lead_id, pergunta, motivo, contato FROM atendimentos ORDER BY id").fetchall() == [
            (1, "antiga", "m", None), (None, "sem lead", None, None)]  # dados preservados; linhas antigas SEM contato
        assert con.execute("SELECT modulo, entrada, acao_tomada, confianca, contato FROM logs_decisao").fetchall() == [
            ("atendimento", "e", "a", 0.9, None)]
        assert con.execute("SELECT nome, contato FROM leads").fetchall() == [("Ana", "5511900001111")]
        assert con.execute("SELECT version_num FROM alembic_version").fetchone() == (
            ScriptDirectory.from_config(migracoes._config_alembic("sqlite://")).get_current_head(),)
    finally:
        con.close()
    backups = list((caminho.parent / "backups").glob("backup_app_*.db"))
    assert len(backups) == 1  # o backup prévio existe e ainda está na revisão anterior
    com = sqlite3.connect(backups[0])
    try:
        assert "contato" not in [r[1] for r in com.execute("PRAGMA table_info(atendimentos)")]
        assert com.execute("SELECT version_num FROM alembic_version").fetchone() == ("0003",)
    finally:
        com.close()


@pytest.mark.migracoes_reais
def test_0004_tem_downgrade_que_preserva_os_dados(tmp_path, monkeypatch):
    caminho = tmp_path / "app.db"
    url = f"sqlite:///{caminho.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    config = migracoes._config_alembic(url)
    command.upgrade(config, "head")
    con = sqlite3.connect(caminho)
    con.execute("INSERT INTO atendimentos (canal, pergunta, contato) VALUES ('chat', 'p', '5511900001111')")
    con.execute("INSERT INTO logs_decisao (modulo, entrada, contato) VALUES ('m', 'e', '5511900001111')")
    con.commit()
    con.close()

    command.downgrade(config, "0003")

    con = sqlite3.connect(caminho)
    try:
        for tabela in ("atendimentos", "logs_decisao"):
            assert "contato" not in [r[1] for r in con.execute(f"PRAGMA table_info({tabela})")]
        assert con.execute("SELECT pergunta FROM atendimentos").fetchall() == [("p",)]
        assert con.execute("SELECT entrada FROM logs_decisao").fetchall() == [("e",)]
    finally:
        con.close()


def test_o_modelo_e_a_migracao_dizem_o_mesmo_sobre_a_coluna():
    for modelo in (Atendimento, LogDecisao):
        coluna = modelo.__table__.c.contato
        assert isinstance(coluna.type, String) and coluna.type.length == 200 and coluna.nullable and coluna.index


# ---------------------------------------------------------------------------
# 1b. Gravação: SEMPRE o remetente injetado pelo código, nunca o que o modelo escolhe
# ---------------------------------------------------------------------------

def test_o_esquema_das_ferramentas_nao_ganhou_campo_de_contato():
    assert set(escalate.TOOL_ESCALAR["input_schema"]["properties"]) == {"motivo", "pergunta_original", "lead_id"}


@pytest.mark.parametrize("processar", [atendimento.processar_pergunta, qualification.processar_mensagem], ids=["atendimento", "vendas"])
def test_atendimento_escalado_pelo_modelo_grava_o_remetente_e_ignora_o_contato_do_modelo(db, gemini, processar):
    gemini(roteiro=[
        _chamada("escalar_para_humano", {"motivo": "reclamação", "pergunta_original": "p", "contato": OUTRO,
                                         "remetente": OUTRO, "contato_conversa": OUTRO}),
        "Vou chamar alguém.",
    ])

    processar(db, "quero reclamar", contato=CLIENTE)

    assert db.query(Atendimento).one().contato == CLIENTE  # nunca o OUTRO que o modelo tentou colocar


def test_ferramenta_do_remetente_grava_o_remetente_mesmo_com_campos_extras_no_argumento(db):
    escalate.escalar_para_humano_do_remetente(
        db, {"motivo": "m", "pergunta_original": "p", "contato": OUTRO, "remetente": OUTRO}, CLIENTE)

    assert db.query(Atendimento).one().contato == CLIENTE


def test_sem_conversa_o_contato_fica_nulo(db):
    escalate.escalar_para_humano_do_remetente(db, {"motivo": "m", "pergunta_original": "p"}, None)

    assert db.query(Atendimento).one().contato is None


@pytest.mark.parametrize("mensagem", ["estou com dor no peito", "quero me matar", "meu cachorro engasgou com um osso"],
                         ids=["saude", "crise", "animal"])
def test_a_trava_de_emergencia_grava_o_contato_do_remetente(db, mensagem):
    agent.processar_mensagem(db, mensagem, canal="whatsapp", contato=CLIENTE)

    assert db.query(Atendimento).one().contato == CLIENTE


@pytest.mark.parametrize("modulo, processar", [
    ("atendimento", atendimento.processar_pergunta), ("vendas", qualification.processar_mensagem)])
def test_o_log_de_decisao_do_agente_grava_o_remetente(db, gemini, modulo, processar):
    gemini(roteiro=["funcionamos das 9h às 18h"])

    processar(db, "Qual o horário?", contato=CLIENTE)

    log = db.query(LogDecisao).one()
    assert log.modulo == modulo and log.contato == CLIENTE


def test_o_log_de_decisao_do_financeiro_grava_o_remetente(db, gemini, monkeypatch):
    monkeypatch.setenv("OWNER_WHATSAPP_NUMBER", CLIENTE)
    gemini(roteiro=[_chamada("consultar_resumo_financeiro", {}), "Entrou R$ 0 e saiu R$ 0 (7 dias)."])

    categorizer.categorizar(db, "como está o caixa?", contato=CLIENTE)

    assert db.query(LogDecisao).one().contato == CLIENTE


def test_log_de_decisao_sem_conversa_fica_sem_contato_e_o_contato_e_truncado(db):
    registrar_decisao(db, modulo="m", entrada="e", acao_tomada="a")
    registrar_decisao(db, modulo="m", entrada="e", acao_tomada="a", contato="9" * 500)

    logs = db.query(LogDecisao).order_by(LogDecisao.id).all()
    assert logs[0].contato is None and logs[1].contato == "9" * 200


def test_o_modelo_nao_tem_como_alterar_o_contato_do_log(db, gemini):
    # o argumento da ferramenta não chega a registrar_decisao: o contato vem do parâmetro do handler
    gemini(roteiro=[_chamada("escalar_para_humano", {"motivo": "m", "pergunta_original": "p", "contato": OUTRO}), "Ok."])

    atendimento.processar_pergunta(db, "oi", contato=CLIENTE)

    assert {l.contato for l in db.query(LogDecisao)} == {CLIENTE}
    assert db.query(Atendimento).one().contato == CLIENTE


# ---------------------------------------------------------------------------
# 1c. dados_do_contato: exportar, apagar e a simulação usam a nova coluna (união com o lead_id, sem duplicar)
# ---------------------------------------------------------------------------

@pytest.fixture
def banco(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "sqlite:///restaurado-pelo-monkeypatch.db")
    caminho = tmp_path / "cliente" / "data" / "funcionario_digital.db"
    caminho.parent.mkdir(parents=True)
    engine = create_engine(f"sqlite:///{caminho.as_posix()}")
    Base.metadata.create_all(engine)
    sessao = sessionmaker(bind=engine)()
    lead = Lead(nome="NOME-SECRETO", contato=CLIENTE, status="qualificado", necessidade="NECESSIDADE-SECRETA", origem="whatsapp")
    outro_lead = Lead(nome="Outro", contato=OUTRO, status="novo", necessidade="necessidade do outro")
    sessao.add_all([lead, outro_lead])
    sessao.flush()
    sessao.add_all([
        # só pelo contato (sem lead_id): o caso que antes não era vinculável
        Atendimento(canal="whatsapp", pergunta="PERGUNTA-SECRETA 1", motivo="reclamação", contato=CLIENTE),
        Atendimento(canal="whatsapp", pergunta="PERGUNTA-SECRETA 2", motivo="agendamento", contato=CLIENTE_SEM_NONO),
        # pelos DOIS vínculos (conta uma vez só)
        Atendimento(lead_id=lead.id, canal="whatsapp", pergunta="PERGUNTA-SECRETA 3", motivo="venda", contato=CLIENTE),
        # só pelo lead_id (linha anterior à migração: sem contato)
        Atendimento(lead_id=lead.id, canal="whatsapp", pergunta="PERGUNTA-SECRETA 4", motivo="antigo", contato=None),
        # de outro contato e linha antiga sem nenhum vínculo
        Atendimento(lead_id=outro_lead.id, canal="whatsapp", pergunta="pergunta do outro", contato=OUTRO),
        Atendimento(canal="whatsapp", pergunta="linha antiga sem vínculo", contato=None),
        LogDecisao(modulo="atendimento", entrada="ENTRADA-SECRETA 1", acao_tomada="ACAO-SECRETA 1", confianca=0.9, contato=CLIENTE),
        LogDecisao(modulo="vendas", entrada="ENTRADA-SECRETA 2", acao_tomada="ACAO-SECRETA 2", confianca=0.8, contato=CLIENTE_SEM_NONO),
        LogDecisao(modulo="atendimento", entrada="entrada do outro", acao_tomada="acao do outro", contato=OUTRO),
        LogDecisao(modulo="atendimento", entrada="log antigo sem contato", acao_tomada="acao antiga", contato=None),
    ])
    sessao.commit()
    sessao.close()
    engine.dispose()
    return caminho


def _linhas(caminho, sql):
    con = sqlite3.connect(caminho)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def _digest(caminho):
    con = sqlite3.connect(caminho)
    try:
        return hashlib.sha256("\n".join(con.iterdump()).encode()).hexdigest()
    finally:
        con.close()


def _rodar(args, capsys):
    codigo = script.main(args)
    return codigo, capsys.readouterr().out


def test_a_simulacao_conta_a_uniao_dos_vinculos_sem_duplicar_e_nao_altera_nada(banco, capsys):
    antes = _digest(banco)

    codigo, saida = _rodar(["apagar", "--contato", CLIENTE, "--banco", str(banco)], capsys)

    assert codigo == 0 and _digest(banco) == antes and "SIMULAÇÃO" in saida
    assert "atendimentos=4" in saida  # 1+2 por contato, 3 pelos dois vínculos, 4 só pelo lead_id: 4 linhas distintas
    assert "logs_decisao=2" in saida and "leads=1" in saida


@pytest.mark.parametrize("informado", [CLIENTE, CLIENTE_SEM_NONO, "+55 (11) 98765-4321"])
def test_variantes_do_nono_digito_acham_atendimentos_e_logs(banco, capsys, informado):
    _, saida = _rodar(["apagar", "--contato", informado, "--banco", str(banco)], capsys)

    assert "atendimentos=4" in saida and "logs_decisao=2" in saida


def test_confirmar_anonimiza_atendimentos_anula_os_logs_e_o_contato_e_nao_toca_nos_outros(banco, capsys):
    codigo, saida = _rodar(["apagar", "--contato", CLIENTE, "--banco", str(banco), "--confirmar"], capsys)

    assert codigo == 0 and "Backup do banco feito." in saida
    assert "atendimentos=4" in saida and "logs_decisao=2" in saida
    # atendimentos do alvo: pergunta removida, contato anulado, motivo e datas mantidos
    assert _linhas(banco, "SELECT pergunta, motivo, contato FROM atendimentos ORDER BY id") == [
        (TEXTO_REMOVIDO, "reclamação", None), (TEXTO_REMOVIDO, "agendamento", None), (TEXTO_REMOVIDO, "venda", None),
        (TEXTO_REMOVIDO, "antigo", None),
        ("pergunta do outro", None, OUTRO), ("linha antiga sem vínculo", None, None)]
    # logs do alvo: entrada, acao e contato anulados; módulo e confiança mantidos
    assert _linhas(banco, "SELECT modulo, entrada, acao_tomada, confianca, contato FROM logs_decisao ORDER BY id") == [
        ("atendimento", None, None, 0.9, None), ("vendas", None, None, 0.8, None),
        ("atendimento", "entrada do outro", "acao do outro", None, OUTRO),
        ("atendimento", "log antigo sem contato", "acao antiga", None, None)]
    # o lead do alvo: nome, contato e necessidade removidos; o do outro intacto
    assert _linhas(banco, f"SELECT nome, contato, necessidade, status, origem FROM leads WHERE contato = '{TEXTO_REMOVIDO}'") == [
        (TEXTO_REMOVIDO, TEXTO_REMOVIDO, TEXTO_REMOVIDO, "qualificado", "whatsapp")]
    assert _linhas(banco, f"SELECT necessidade FROM leads WHERE contato = '{OUTRO}'") == [("necessidade do outro",)]


def test_repetir_o_apagar_nao_encontra_mais_nada_e_as_linhas_antigas_sem_vinculo_ficam(banco, capsys):
    _rodar(["apagar", "--contato", CLIENTE, "--banco", str(banco), "--confirmar"], capsys)

    _, saida = _rodar(["apagar", "--contato", CLIENTE, "--banco", str(banco)], capsys)

    assert "atendimentos=0" in saida and "logs_decisao=0" in saida
    assert _linhas(banco, "SELECT COUNT(*) FROM atendimentos WHERE contato IS NULL AND pergunta = 'linha antiga sem vínculo'") == [(1,)]


def test_exportar_traz_atendimentos_e_logs_sem_duplicar_e_sem_dados_de_outros(banco, capsys, tmp_path):
    saida_json = tmp_path / "pedidos" / "titular.json"

    codigo, saida = _rodar(["exportar", "--contato", CLIENTE_SEM_NONO, "--banco", str(banco), "--saida", str(saida_json)], capsys)

    assert codigo == 0 and "atendimentos=4" in saida and "logs_decisao=2" in saida
    dados = json.loads(saida_json.read_text(encoding="utf-8"))
    ids = [a["id"] for a in dados["atendimentos"]]
    assert len(ids) == len(set(ids)) == 4  # sem duplicar a linha que tem os dois vínculos
    assert sorted(a["pergunta"] for a in dados["atendimentos"]) == [f"PERGUNTA-SECRETA {n}" for n in (1, 2, 3, 4)]
    assert sorted(l["entrada"] for l in dados["logs_decisao"]) == ["ENTRADA-SECRETA 1", "ENTRADA-SECRETA 2"]
    texto = saida_json.read_text(encoding="utf-8")
    assert "pergunta do outro" not in texto and "entrada do outro" not in texto and "log antigo" not in texto


def test_a_saida_do_script_nunca_traz_texto_nem_o_numero(banco, capsys, tmp_path):
    _, a = _rodar(["apagar", "--contato", CLIENTE, "--banco", str(banco)], capsys)
    _, b = _rodar(["apagar", "--contato", CLIENTE, "--banco", str(banco), "--confirmar"], capsys)
    _, c = _rodar(["exportar", "--contato", CLIENTE, "--banco", str(banco), "--saida", str(tmp_path / "e.json")], capsys)

    for saida in (a, b, c):
        for segredo in SEGREDOS:
            assert segredo not in saida, segredo


def test_o_aviso_diz_o_que_continua_de_fora(banco, capsys):
    _, saida = _rodar(["apagar", "--contato", CLIENTE, "--banco", str(banco)], capsys)

    assert "ANTES da migração 0004" in saida and "Redis" in saida and "backups" in saida
    assert "receitas e despesas NÃO são tocadas" in saida


# ---------------------------------------------------------------------------
# 1d. Retenção por prazo: atendimentos anulam o contato; logs anulam entrada, acao e contato
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _sem_variaveis_de_retencao(monkeypatch):
    for nome in retencao.VARIAVEIS_DE_RETENCAO:
        monkeypatch.delenv(nome, raising=False)


def test_a_retencao_de_atendimentos_anula_tambem_o_contato(db, monkeypatch):
    db.add_all([
        Atendimento(canal="w", pergunta="PERGUNTA-SECRETA velha", motivo="reclamação", contato=CLIENTE, criado_em=_ha(20)),
        Atendimento(canal="w", pergunta="pergunta recente", motivo="agendamento", contato=OUTRO, criado_em=_ha(1)),
    ])
    db.commit()
    monkeypatch.setenv("RETENCAO_ATENDIMENTOS_DIAS", "10")

    assert retencao.aplicar_retencao(db) == {"atendimentos": 1}

    velha, recente = db.query(Atendimento).order_by(Atendimento.id).all()
    assert (velha.pergunta, velha.contato, velha.motivo) == (TEXTO_REMOVIDO, None, "reclamação")
    assert velha.criado_em is not None
    assert (recente.pergunta, recente.contato) == ("pergunta recente", OUTRO)
    assert retencao.aplicar_retencao(db) == {"atendimentos": 0}  # nada a refazer


def test_a_retencao_de_logs_anula_entrada_acao_e_contato_e_mantem_modulo_e_confianca(db, monkeypatch):
    db.add_all([
        LogDecisao(modulo="atendimento", entrada="ENTRADA-SECRETA", acao_tomada="ACAO-SECRETA", confianca=0.9, contato=CLIENTE, criado_em=_ha(20)),
        LogDecisao(modulo="vendas", entrada="recente", acao_tomada="recente", confianca=0.8, contato=OUTRO, criado_em=_ha(1)),
    ])
    db.commit()
    monkeypatch.setenv("RETENCAO_LOGS_DECISAO_DIAS", "10")

    assert retencao.aplicar_retencao(db) == {"logs_decisao": 1}

    velho, recente = db.query(LogDecisao).order_by(LogDecisao.id).all()
    assert (velho.entrada, velho.acao_tomada, velho.contato) == (None, None, None)
    assert (velho.modulo, velho.confianca) == ("atendimento", 0.9)
    assert (recente.entrada, recente.contato) == ("recente", OUTRO)


def test_a_retencao_aproveita_linhas_com_so_o_contato_restante(db, monkeypatch):
    db.add(LogDecisao(modulo="m", entrada=None, acao_tomada=None, contato=CLIENTE, criado_em=_ha(20)))
    db.commit()
    monkeypatch.setenv("RETENCAO_LOGS_DECISAO_DIAS", "10")

    assert retencao.aplicar_retencao(db) == {"logs_decisao": 1}
    assert db.query(LogDecisao).one().contato is None


# ---------------------------------------------------------------------------
# 2. Leads anonimizados também perdem a necessidade
# ---------------------------------------------------------------------------

def test_orcamento_estimado_e_texto_curto_de_ate_100_caracteres():
    coluna = Lead.__table__.c.orcamento_estimado
    assert isinstance(coluna.type, String) and coluna.type.length == 100  # String(100): texto livre, não numérico


def test_a_retencao_de_leads_troca_a_necessidade_e_o_orcamento_e_mantem_status_e_canal(db, monkeypatch):
    db.add_all([
        Lead(nome="NOME-SECRETO", contato=CLIENTE, necessidade="NECESSIDADE-SECRETA", orcamento_estimado="até 500 reais",
             status="qualificado", origem="instagram", ultimo_contato_em=_ha(20)),
        Lead(nome="Sem necessidade", contato=OUTRO, necessidade=None, orcamento_estimado="1000", status="novo",
             origem="site", ultimo_contato_em=_ha(20)),
        Lead(nome="Recente", contato="5511900009999", necessidade="necessidade recente", status="novo", ultimo_contato_em=_ha(1)),
    ])
    db.commit()
    monkeypatch.setenv("RETENCAO_LEADS_DIAS", "10")

    assert retencao.aplicar_retencao(db) == {"leads": 2}

    a, b, c = db.query(Lead).order_by(Lead.id).all()
    assert (a.nome, a.contato, a.necessidade) == (TEXTO_REMOVIDO, TEXTO_REMOVIDO, TEXTO_REMOVIDO)
    assert (a.orcamento_estimado, a.status, a.origem) == (TEXTO_REMOVIDO, "qualificado", "instagram")
    assert (b.nome, b.contato, b.necessidade) == (TEXTO_REMOVIDO, TEXTO_REMOVIDO, None)  # nula continua nula
    assert (b.orcamento_estimado, b.status, b.origem) == (TEXTO_REMOVIDO, "novo", "site")
    assert (c.nome, c.necessidade) == ("Recente", "necessidade recente")
    assert c.orcamento_estimado is None  # nulo continua nulo


def test_lead_ja_anonimizado_antes_ainda_perde_a_necessidade_na_proxima_rodada(db, monkeypatch):
    db.add(Lead(nome=TEXTO_REMOVIDO, contato=TEXTO_REMOVIDO, necessidade="NECESSIDADE-SECRETA", status="novo", ultimo_contato_em=_ha(20)))
    db.commit()
    monkeypatch.setenv("RETENCAO_LEADS_DIAS", "10")

    assert retencao.aplicar_retencao(db) == {"leads": 1}
    assert db.query(Lead).one().necessidade == TEXTO_REMOVIDO
    assert retencao.aplicar_retencao(db) == {"leads": 0}


# ---------------------------------------------------------------------------
# 3. whatsapp_eventos em erro: apagados depois do prazo (piso de 8 dias), sem reabrir a deduplicação
# ---------------------------------------------------------------------------

@pytest.fixture
def caixa(tmp_path):
    engine = create_engine(f"sqlite:///{(tmp_path / 'caixa.db').as_posix()}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    fabrica = sessionmaker(bind=engine, autoflush=False)
    yield fabrica
    engine.dispose()


def _evento(fabrica, wamid, status, dias, texto="TEXTO-SECRETO"):
    db = fabrica()
    db.add(WhatsAppEvento(wamid=wamid, contato=CLIENTE, tipo="text", texto=texto, status=status, recebido_em=_ha(dias)))
    db.commit()
    db.close()


def _limpar(fabrica):
    db = fabrica()
    try:
        return trabalhador.limpar_caixa(db)
    finally:
        db.close()


def _wamids(fabrica):
    return sorted(e["wamid"] for e in eventos(fabrica))


def test_evento_em_erro_e_apagado_depois_do_prazo_dos_concluidos_e_o_texto_e_anulado_antes(caixa, monkeypatch):
    monkeypatch.delenv("WHATSAPP_RETENCAO_ERRO_DIAS", raising=False)
    monkeypatch.delenv("WHATSAPP_RETENCAO_CONCLUIDOS_DIAS", raising=False)  # padrões: 7 e 14
    for wamid, status, dias in [("erro-5d", "erro", 5), ("erro-9d", "erro", 9), ("erro-15d", "erro", 15), ("conc-15d", "concluido", 15)]:
        _evento(caixa, wamid, status, dias)

    anulados, apagados = _limpar(caixa)

    assert _wamids(caixa) == ["erro-5d", "erro-9d"]  # os de 15 dias (erro e concluído) saíram
    assert apagados == 2
    por_wamid = {e["wamid"]: e for e in eventos(caixa)}
    assert por_wamid["erro-5d"]["texto"] == "TEXTO-SECRETO"  # ainda dentro dos 7 dias: texto mantido
    assert por_wamid["erro-9d"]["texto"] is None  # passou de 7 dias: texto anulado, linha (wamid) mantida
    assert anulados >= 1


def test_o_piso_de_8_dias_vale_para_os_eventos_em_erro(caixa, monkeypatch):
    monkeypatch.setenv("WHATSAPP_RETENCAO_CONCLUIDOS_DIAS", "1")  # abaixo do piso: vira 8
    for wamid, dias in [("erro-6d", 6), ("erro-7d", 7), ("erro-7-9d", 7.9), ("erro-8-1d", 8.1), ("erro-20d", 20)]:
        _evento(caixa, wamid, "erro", dias)

    _limpar(caixa)

    assert _wamids(caixa) == ["erro-6d", "erro-7-9d", "erro-7d"]  # nunca apagado antes de 8 dias


def test_erro_so_e_apagado_com_o_prazo_configurado_acima_do_piso(caixa, monkeypatch):
    monkeypatch.setenv("WHATSAPP_RETENCAO_CONCLUIDOS_DIAS", "30")
    _evento(caixa, "erro-20d", "erro", 20)
    _evento(caixa, "erro-31d", "erro", 31)

    _limpar(caixa)

    assert _wamids(caixa) == ["erro-20d"]


def test_eventos_em_andamento_nunca_sao_apagados(caixa, monkeypatch):
    monkeypatch.setenv("WHATSAPP_RETENCAO_CONCLUIDOS_DIAS", "8")
    for wamid, status in [("pend", "pendente"), ("proc", "processando"), ("env", "a_enviar")]:
        _evento(caixa, wamid, status, 40)

    _limpar(caixa)

    assert _wamids(caixa) == ["env", "pend", "proc"]


def test_apagar_um_evento_antigo_nao_reabre_a_deduplicacao_dentro_da_janela_de_reenvio_da_meta(app_whatsapp, monkeypatch):
    monkeypatch.setenv("WHATSAPP_RETENCAO_CONCLUIDOS_DIAS", "1")  # o piso de 8 dias é o que protege
    _evento(app_whatsapp.fabrica, "wamid.NA-JANELA", "erro", 6)  # a Meta ainda pode reenviar (até 7 dias)

    _limpar(app_whatsapp.fabrica)  # a limpeza roda, mas o evento de 6 dias fica
    resposta = postar(app_whatsapp, payload_texto(wamid="wamid.NA-JANELA", texto="reenvio da Meta"))

    assert resposta.status_code == 200
    linhas = [e for e in eventos(app_whatsapp.fabrica) if e["wamid"] == "wamid.NA-JANELA"]
    assert len(linhas) == 1 and linhas[0]["status"] == "erro"  # continua UMA linha: o reenvio foi ignorado


def test_depois_da_janela_o_evento_e_apagado_e_um_reenvio_tardio_e_tratado_como_novo(app_whatsapp, monkeypatch):
    monkeypatch.setenv("WHATSAPP_RETENCAO_CONCLUIDOS_DIAS", "1")
    _evento(app_whatsapp.fabrica, "wamid.FORA-DA-JANELA", "erro", 9)  # a Meta já desistiu (7 dias)

    _limpar(app_whatsapp.fabrica)
    assert [e for e in eventos(app_whatsapp.fabrica) if e["wamid"] == "wamid.FORA-DA-JANELA"] == []

    postar(app_whatsapp, payload_texto(wamid="wamid.FORA-DA-JANELA", texto="reenvio tardio"))
    linhas = [e for e in eventos(app_whatsapp.fabrica) if e["wamid"] == "wamid.FORA-DA-JANELA"]
    assert len(linhas) == 1 and linhas[0]["status"] == "pendente"


# ---------------------------------------------------------------------------
# Nenhum log contém texto
# ---------------------------------------------------------------------------

def test_nenhum_log_da_retencao_e_da_gravacao_contem_texto_nem_contato(db, caplog, monkeypatch):
    db.add_all([
        Atendimento(canal="w", pergunta="PERGUNTA-SECRETA", contato=CLIENTE, criado_em=_ha(20)),
        LogDecisao(modulo="m", entrada="ENTRADA-SECRETA", acao_tomada="ACAO-SECRETA", contato=CLIENTE, criado_em=_ha(20)),
        Lead(nome="NOME-SECRETO", contato=CLIENTE, necessidade="NECESSIDADE-SECRETA", ultimo_contato_em=_ha(20)),
    ])
    db.commit()
    for nome in retencao.VARIAVEIS_DE_RETENCAO:
        monkeypatch.setenv(nome, "10")

    with caplog.at_level(logging.DEBUG):
        retencao.aplicar_retencao(db)
        retencao.registrar_configuracao()
        agent.processar_mensagem(db, "estou com dor no peito", canal="whatsapp", contato=CLIENTE)
        registrar_decisao(db, modulo="m", entrada="ENTRADA-SECRETA", acao_tomada="ACAO-SECRETA", contato=CLIENTE)

    for segredo in SEGREDOS:
        assert segredo not in caplog.text, segredo
    assert "Retenção por prazo (contagens): " in caplog.text


# ---------------------------------------------------------------------------
# Documentação
# ---------------------------------------------------------------------------

def test_readme_e_onboarding_descrevem_o_que_apagar_por_contato_cobre_e_o_que_fica_de_fora():
    raiz = Path(__file__).resolve().parents[1]
    readme = " ".join((raiz / "README.md").read_text(encoding="utf-8").split())
    onboarding = " ".join((raiz / "ONBOARDING_CLIENTE.md").read_text(encoding="utf-8").split())

    for texto in (readme, onboarding):
        assert "migração 0004" in texto and "anteriores à migração" in texto
        assert "backups" in texto and "Redis" in texto
    assert "logs de decisão" in readme and "atendimentos" in readme and "necessidade" in readme
    assert "eventos em erro" in readme and "8 dias" in readme
    assert "só saem pela retenção por prazo" in readme
