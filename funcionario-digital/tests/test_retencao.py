"""
Retenção automática por prazo (src/core/retencao.py): cada variável apaga ou anula só o que deve, ausente/vazio/0 não
apaga nada, mínimo de 2 dias, receitas e despesas intactas, lotes de 500, log só com contagens, lead anonimizado nunca
reaproveitado e a janela de 24 horas intacta.
"""

import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import src.core.retencao as retencao
import src.core.whatsapp_worker as trabalhador
from src.config.business_config import TEXTO_REMOVIDO
from src.db.models import Atendimento, Base, Despesa, Lead, LogDecisao, MensagemConversa, Receita, WhatsAppEvento
from src.integrations import whatsapp_cloud_client as cloud
from src.modules.marketing.follow_up import identificar_leads_para_followup
from src.tools import crm
from src.tools.conversation_history import ultima_mensagem_recebida_em
from tests.test_conferir_cliente import _preencher, cliente  # noqa: F401  (fixture e helper)
import scripts.conferir_cliente as cc

RAIZ = Path(__file__).resolve().parents[1]
VARIAVEIS = retencao.VARIAVEIS_DE_RETENCAO
SEGREDOS = ["TEXTO-SECRETO-DA-MENSAGEM", "NOME-SECRETO-DO-LEAD", "5511987654321", "PERGUNTA-SECRETA", "ENTRADA-SECRETA", "ACAO-SECRETA"]


def _ha(dias: float) -> datetime:
    """Instante há N dias, UTC sem fuso (como o banco guarda)."""
    return datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=dias)


@pytest.fixture(autouse=True)
def _sem_variaveis_de_retencao(monkeypatch):
    for nome in VARIAVEIS:
        monkeypatch.delenv(nome, raising=False)


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    sessao = sessionmaker(bind=engine)()
    yield sessao
    sessao.close()


def _popular(db):
    """Uma linha ANTIGA (20 dias) e uma RECENTE (1 dia) de cada tabela com dado pessoal, mais receitas e despesas."""
    lead_antigo = Lead(nome="Ana", contato="5511900001111", origem="whatsapp", status="qualificado", necessidade="n",
                       criado_em=_ha(30), ultimo_contato_em=_ha(20))
    lead_novo = Lead(nome="Bia", contato="5511900002222", origem="instagram", status="novo",
                     criado_em=_ha(2), ultimo_contato_em=_ha(1))
    db.add_all([lead_antigo, lead_novo])
    db.flush()
    db.add_all([
        MensagemConversa(contato="5511900001111", role="user", conteudo="msg antiga", criado_em=_ha(20)),
        MensagemConversa(contato="5511900001111", role="user", conteudo="msg recente", criado_em=_ha(1)),
        LogDecisao(modulo="atendimento", entrada="entrada antiga", acao_tomada="acao antiga", confianca=0.9, criado_em=_ha(20)),
        LogDecisao(modulo="vendas", entrada="entrada recente", acao_tomada="acao recente", confianca=0.8, criado_em=_ha(1)),
        Atendimento(lead_id=lead_antigo.id, canal="whatsapp", pergunta="pergunta antiga", motivo="reclamação", criado_em=_ha(20)),
        Atendimento(lead_id=lead_novo.id, canal="whatsapp", pergunta="pergunta recente", motivo="agendamento", criado_em=_ha(1)),
        Receita(lead_id=lead_antigo.id, descricao_original="receita antiga", valor=100.0, data_receita=_ha(40), criado_em=_ha(40)),
        Despesa(descricao_original="despesa antiga", valor=50.0, data_despesa=_ha(40), criado_em=_ha(40)),
    ])
    db.commit()


def _foto(db):
    """Tudo que há nas tabelas, para comparar antes e depois."""
    return {
        "mensagens": sorted((m.conteudo, m.criado_em) for m in db.query(MensagemConversa)),
        "logs": sorted((l.modulo, l.entrada, l.acao_tomada, l.confianca) for l in db.query(LogDecisao)),
        "atendimentos": sorted((a.pergunta, a.motivo, a.lead_id, a.canal) for a in db.query(Atendimento)),
        "leads": sorted((l.nome, l.contato, l.status, l.origem, l.necessidade) for l in db.query(Lead)),
        "receitas": sorted((r.descricao_original, r.valor, r.lead_id) for r in db.query(Receita)),
        "despesas": sorted((d.descricao_original, d.valor) for d in db.query(Despesa)),
    }


# ---- Cada variável faz só o que deve ----

@pytest.mark.parametrize("variavel, tabela_afetada", [
    ("RETENCAO_CONVERSAS_DIAS", "mensagens"), ("RETENCAO_LOGS_DECISAO_DIAS", "logs"),
    ("RETENCAO_ATENDIMENTOS_DIAS", "atendimentos"), ("RETENCAO_LEADS_DIAS", "leads"),
])
def test_cada_variavel_so_mexe_na_sua_tabela(db, monkeypatch, variavel, tabela_afetada):
    _popular(db)
    antes = _foto(db)
    monkeypatch.setenv(variavel, "10")

    retencao.aplicar_retencao(db)

    depois = _foto(db)
    assert depois[tabela_afetada] != antes[tabela_afetada]
    for tabela in antes:
        if tabela != tabela_afetada:
            assert depois[tabela] == antes[tabela], tabela


def test_conversas_apaga_so_as_linhas_antigas(db, monkeypatch):
    _popular(db)
    monkeypatch.setenv("RETENCAO_CONVERSAS_DIAS", "10")

    contagens = retencao.aplicar_retencao(db)

    assert contagens == {"mensagens_conversas": 1}
    assert [m.conteudo for m in db.query(MensagemConversa)] == ["msg recente"]


def test_logs_de_decisao_anulam_entrada_e_acao_e_mantem_modulo_confianca_e_data(db, monkeypatch):
    _popular(db)
    antiga = db.query(LogDecisao).filter_by(modulo="atendimento").one()
    data = antiga.criado_em
    monkeypatch.setenv("RETENCAO_LOGS_DECISAO_DIAS", "10")

    contagens = retencao.aplicar_retencao(db)

    db.refresh(antiga)
    assert contagens == {"logs_decisao": 1}
    assert (antiga.entrada, antiga.acao_tomada) == (None, None)
    assert (antiga.modulo, antiga.confianca, antiga.criado_em) == ("atendimento", 0.9, data)
    recente = db.query(LogDecisao).filter_by(modulo="vendas").one()
    assert (recente.entrada, recente.acao_tomada) == ("entrada recente", "acao recente")


def test_atendimentos_trocam_a_pergunta_e_mantem_motivo_datas_e_vinculo(db, monkeypatch):
    _popular(db)
    antigo = db.query(Atendimento).filter_by(motivo="reclamação").one()
    data, lead_id = antigo.criado_em, antigo.lead_id
    monkeypatch.setenv("RETENCAO_ATENDIMENTOS_DIAS", "10")

    contagens = retencao.aplicar_retencao(db)

    db.refresh(antigo)
    assert contagens == {"atendimentos": 1}
    assert (antigo.pergunta, antigo.motivo, antigo.criado_em, antigo.lead_id) == (TEXTO_REMOVIDO, "reclamação", data, lead_id)
    assert db.query(Atendimento).filter_by(motivo="agendamento").one().pergunta == "pergunta recente"


def test_leads_inativos_trocam_nome_e_contato_e_mantem_status_e_canal(db, monkeypatch):
    _popular(db)
    monkeypatch.setenv("RETENCAO_LEADS_DIAS", "10")

    contagens = retencao.aplicar_retencao(db)

    assert contagens == {"leads": 1}
    antigo = db.query(Lead).filter_by(status="qualificado").one()
    assert (antigo.nome, antigo.contato) == (TEXTO_REMOVIDO, TEXTO_REMOVIDO)
    assert (antigo.origem, antigo.status) == ("whatsapp", "qualificado")
    novo = db.query(Lead).filter_by(status="novo").one()
    assert (novo.nome, novo.contato) == ("Bia", "5511900002222")


def test_lead_sem_ultimo_contato_usa_a_data_de_criacao(db, monkeypatch):
    db.add(Lead(nome="Sem", contato="5511900003333", status="novo", criado_em=_ha(30)))
    db.commit()
    db.execute(text("UPDATE leads SET ultimo_contato_em = NULL"))  # o ORM aplicaria o padrão a um None explícito
    db.commit()
    monkeypatch.setenv("RETENCAO_LEADS_DIAS", "10")

    assert retencao.aplicar_retencao(db) == {"leads": 1}


# ---- Ausente, vazio ou 0: não apaga nada ----

@pytest.mark.parametrize("valor", [None, "", "   ", "0"])
def test_ausente_vazio_ou_zero_nao_apaga_nada(db, monkeypatch, valor):
    _popular(db)
    antes = _foto(db)
    for nome in VARIAVEIS:
        if valor is not None:
            monkeypatch.setenv(nome, valor)

    assert retencao.aplicar_retencao(db) == {}

    assert _foto(db) == antes


@pytest.mark.parametrize("valor", ["abc", "-5", "1.5"])
def test_valor_invalido_ou_negativo_nao_apaga_nada_e_avisa(db, monkeypatch, caplog, valor):
    _popular(db)
    antes = _foto(db)
    monkeypatch.setenv("RETENCAO_CONVERSAS_DIAS", valor)

    with caplog.at_level(logging.INFO):
        assert retencao.aplicar_retencao(db) == {}

    assert _foto(db) == antes
    avisos = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING and "RETENCAO_CONVERSAS_DIAS" in r.getMessage()]
    assert len(avisos) == 1 and valor not in avisos[0]


# ---- Mínimo de 2 dias ----

def test_valor_abaixo_de_2_vira_2_com_warning(db, monkeypatch, caplog):
    db.add_all([
        MensagemConversa(contato="5511900001111", role="user", conteudo="tem 3 dias", criado_em=_ha(3)),
        MensagemConversa(contato="5511900001111", role="user", conteudo="tem 1,5 dia", criado_em=_ha(1.5)),
    ])
    db.commit()
    monkeypatch.setenv("RETENCAO_CONVERSAS_DIAS", "1")  # com 1 dia, a de 1,5 dia também seria apagada

    with caplog.at_level(logging.INFO):
        retencao.aplicar_retencao(db)

    assert [m.conteudo for m in db.query(MensagemConversa)] == ["tem 1,5 dia"]
    avisos = [r for r in caplog.records if r.levelno == logging.WARNING and "mínimo de 2 dias" in r.getMessage()]
    assert len(avisos) == 1 and "RETENCAO_CONVERSAS_DIAS" in avisos[0].getMessage()


def test_dias_lidos_pelo_leitor():
    import os

    for valor, esperado in [("2", 2), ("30", 30), ("1", 2), ("0", None), ("", None), ("x", None), ("-1", None)]:
        os.environ["RETENCAO_LEADS_DIAS"] = valor
        try:
            assert retencao._ler_dias("RETENCAO_LEADS_DIAS")[0] == esperado, valor
        finally:
            del os.environ["RETENCAO_LEADS_DIAS"]
    assert retencao.DIAS_MINIMOS == 2


# ---- Receitas e despesas nunca são tocadas ----

def test_receitas_e_despesas_ficam_intactas_com_todas_as_retencoes_ligadas(db, monkeypatch):
    _popular(db)
    antes = (_foto(db)["receitas"], _foto(db)["despesas"])
    for nome in VARIAVEIS:
        monkeypatch.setenv(nome, "2")

    retencao.aplicar_retencao(db)

    assert (_foto(db)["receitas"], _foto(db)["despesas"]) == antes
    assert db.query(Receita).count() == 1 and db.query(Despesa).count() == 1
    assert db.query(Receita).one().lead_id is not None  # o vínculo com o lead anonimizado continua


def test_o_modulo_nao_menciona_receitas_nem_despesas_no_codigo():
    codigo = (RAIZ / "src" / "core" / "retencao.py").read_text(encoding="utf-8")
    codigo_sem_docstring = codigo.split('"""', 2)[2]
    assert "Receita" not in codigo_sem_docstring and "Despesa" not in codigo_sem_docstring


# ---- Lotes ----

def test_o_lote_padrao_e_de_500():
    assert retencao.TAMANHO_DO_LOTE == 500


def test_em_lotes_de_500_um_commit_por_lote(db, monkeypatch):
    db.add_all([MensagemConversa(contato=f"55119{i:08d}", role="user", conteudo="x", criado_em=_ha(20)) for i in range(1203)])
    db.commit()
    monkeypatch.setenv("RETENCAO_CONVERSAS_DIAS", "10")
    commits = []
    original = db.commit
    monkeypatch.setattr(db, "commit", lambda: commits.append(1) or original())

    contagens = retencao.aplicar_retencao(db)

    assert contagens == {"mensagens_conversas": 1203}
    assert len(commits) == 3  # 500 + 500 + 203
    assert db.query(MensagemConversa).count() == 0


def test_lotes_tambem_anulam_e_anonimizam_sem_repetir_linhas(db, monkeypatch):
    monkeypatch.setattr(retencao, "TAMANHO_DO_LOTE", 100)
    db.add_all([Lead(nome=f"n{i}", contato=f"55119{i:08d}", status="novo", ultimo_contato_em=_ha(20)) for i in range(250)])
    db.add_all([LogDecisao(modulo="m", entrada="e", acao_tomada="a", criado_em=_ha(20)) for _ in range(250)])
    db.commit()
    monkeypatch.setenv("RETENCAO_LEADS_DIAS", "10")
    monkeypatch.setenv("RETENCAO_LOGS_DECISAO_DIAS", "10")

    assert retencao.aplicar_retencao(db) == {"logs_decisao": 250, "leads": 250}
    assert retencao.aplicar_retencao(db) == {"logs_decisao": 0, "leads": 0}  # nada a refazer


# ---- Log só com contagens ----

def test_o_log_da_retencao_traz_so_contagens_nunca_conteudo(db, monkeypatch, caplog):
    db.add_all([
        Lead(nome="NOME-SECRETO-DO-LEAD", contato="5511987654321", status="novo", ultimo_contato_em=_ha(20)),
        MensagemConversa(contato="5511987654321", role="user", conteudo="TEXTO-SECRETO-DA-MENSAGEM", criado_em=_ha(20)),
        LogDecisao(modulo="m", entrada="ENTRADA-SECRETA", acao_tomada="ACAO-SECRETA", criado_em=_ha(20)),
        Atendimento(canal="whatsapp", pergunta="PERGUNTA-SECRETA", criado_em=_ha(20)),
    ])
    db.commit()
    for nome in VARIAVEIS:
        monkeypatch.setenv(nome, "10")

    with caplog.at_level(logging.DEBUG):
        retencao.aplicar_retencao(db)
        retencao.registrar_configuracao()

    for segredo in SEGREDOS:
        assert segredo not in caplog.text, segredo
    resumo = [r.getMessage() for r in caplog.records if "Retenção por prazo" in r.getMessage()]
    assert resumo == ["Retenção por prazo (contagens): mensagens_conversas=1, logs_decisao=1, atendimentos=1, leads=1, contatos=0."]


def test_falha_em_uma_tabela_nao_impede_as_outras_e_o_log_so_tem_o_tipo(db, monkeypatch, caplog):
    _popular(db)
    monkeypatch.setenv("RETENCAO_CONVERSAS_DIAS", "10")
    monkeypatch.setenv("RETENCAO_LEADS_DIAS", "10")

    original = retencao.em_lotes

    def quebra_so_nas_conversas(db_, modelo, *a, **k):
        if modelo is MensagemConversa:
            raise RuntimeError("TEXTO-SECRETO-DA-MENSAGEM")
        return original(db_, modelo, *a, **k)

    monkeypatch.setattr(retencao, "em_lotes", quebra_so_nas_conversas)
    with caplog.at_level(logging.INFO):
        contagens = retencao.aplicar_retencao(db)

    assert contagens == {"leads": 1}  # a falha das conversas não impediu a dos leads
    assert "TEXTO-SECRETO-DA-MENSAGEM" not in caplog.text
    assert "Retenção de mensagens_conversas falhou: RuntimeError" in caplog.text


# ---- Subida: um INFO por variável desligada ----

def test_subida_registra_um_info_por_variavel_desligada(caplog):
    with caplog.at_level(logging.INFO):
        retencao.registrar_configuracao()

    infos = [r.getMessage() for r in caplog.records if r.levelno == logging.INFO and "não configurada" in r.getMessage()]
    assert len(infos) == 5 and all(any(n in i for i in infos) for n in VARIAVEIS)


def test_subida_com_tudo_configurado_nao_registra_aviso_nem_info_de_desligada(monkeypatch, caplog):
    for nome in VARIAVEIS:
        monkeypatch.setenv(nome, "30")

    with caplog.at_level(logging.INFO):
        retencao.registrar_configuracao()

    assert not [r for r in caplog.records if "RETENCAO_" in r.getMessage()]


def test_a_app_chama_o_registro_da_configuracao_na_subida():
    codigo = (RAIZ / "src" / "api" / "main.py").read_text(encoding="utf-8")
    assert "retencao.registrar_configuracao()" in codigo


# ---- Trabalhador: no mesmo ciclo de 24 h da retenção existente ----

@pytest.fixture
def trabalhador_com_banco(monkeypatch, tmp_path):
    from src.db import connection

    engine = create_engine(f"sqlite:///{(tmp_path / 'w.db').as_posix()}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    fabrica = sessionmaker(bind=engine)
    monkeypatch.setattr(connection, "SessionLocal", fabrica)
    monkeypatch.setattr(trabalhador, "_ultima_limpeza", None)
    yield fabrica
    engine.dispose()


def test_o_trabalhador_chama_a_retencao_no_maximo_1_vez_a_cada_24h(trabalhador_com_banco, monkeypatch):
    chamadas = []
    monkeypatch.setattr(retencao, "aplicar_retencao", lambda db: chamadas.append(1) or {})
    relogio = {"t": 1000.0}
    monkeypatch.setattr(trabalhador, "monotonic", lambda: relogio["t"])

    trabalhador._limpar_se_devido()
    relogio["t"] += 3600
    trabalhador._limpar_se_devido()  # ainda dentro das 24 h
    relogio["t"] += 24 * 3600
    trabalhador._limpar_se_devido()  # passou 1 dia desde a primeira

    assert len(chamadas) == 2


def test_o_trabalhador_aplica_a_retencao_de_verdade_junto_da_da_caixa(trabalhador_com_banco, monkeypatch):
    db = trabalhador_com_banco()
    db.add(MensagemConversa(contato="5511900001111", role="user", conteudo="velha", criado_em=_ha(20)))
    db.add(WhatsAppEvento(wamid="w1", contato="5511900001111", tipo="text", status="concluido", recebido_em=_ha(30)))
    db.commit()
    db.close()
    monkeypatch.setenv("RETENCAO_CONVERSAS_DIAS", "10")

    trabalhador._limpar_se_devido()

    db = trabalhador_com_banco()
    assert db.query(MensagemConversa).count() == 0  # retenção por prazo
    assert db.query(WhatsAppEvento).count() == 0  # retenção da caixa, que já existia
    db.close()


# ---- Lead anonimizado nunca é reaproveitado, nem recebe follow-up ----

def _lead_anonimizado(db, monkeypatch, status="novo"):
    db.add(Lead(nome="Ana", contato="5511900001111", status=status, ultimo_contato_em=_ha(20), follow_ups_enviados=0))
    db.commit()
    monkeypatch.setenv("RETENCAO_LEADS_DIAS", "10")
    retencao.aplicar_retencao(db)
    assert db.query(Lead).one().contato == TEXTO_REMOVIDO


def test_registrar_lead_nao_casa_lead_com_contato_removido(db, monkeypatch):
    _lead_anonimizado(db, monkeypatch)

    novo = crm.registrar_lead(db, {"nome": "Carlos", "contato": TEXTO_REMOVIDO, "necessidade": "consulta"})

    assert novo["status"] == "registrado com sucesso" and db.query(Lead).count() == 2
    anonimizado = db.query(Lead).filter(Lead.id != novo["lead_id"]).one()
    assert (anonimizado.nome, anonimizado.contato) == (TEXTO_REMOVIDO, TEXTO_REMOVIDO)  # não foi atualizado


def test_registrar_lead_na_conversa_nao_casa_lead_com_contato_removido(db, monkeypatch):
    _lead_anonimizado(db, monkeypatch)

    r = crm.registrar_lead(db, {"nome": "Carlos", "contato": "x", "necessidade": "y"}, contato_conversa="5511987654321")

    assert r["status"] == "registrado com sucesso" and db.query(Lead).count() == 2


def test_a_busca_de_lead_em_aberto_ignora_o_contato_removido(db, monkeypatch):
    _lead_anonimizado(db, monkeypatch)

    assert crm._lead_em_aberto(db, [TEXTO_REMOVIDO]) is None
    assert crm._lead_em_aberto(db, [TEXTO_REMOVIDO, "5511900001111"]) is None  # o número antigo também não acha mais


def test_lead_anonimizado_nao_recebe_follow_up(db, monkeypatch):
    _lead_anonimizado(db, monkeypatch)

    assert identificar_leads_para_followup(db, dias_sem_contato=3) == []


# ---- A janela de 24 horas continua funcionando ----

def test_a_janela_de_24h_continua_funcionando_com_a_retencao_de_conversas(db, monkeypatch):
    db.add_all([
        MensagemConversa(contato="5511900001111", role="user", conteudo="oi", criado_em=_ha(20 / 24)),  # há 20 horas
        MensagemConversa(contato="5511900001111", role="assistant", conteudo="olá", criado_em=_ha(20 / 24)),
        MensagemConversa(contato="5511900002222", role="user", conteudo="antiga", criado_em=_ha(5)),
    ])
    db.commit()
    monkeypatch.setenv("RETENCAO_CONVERSAS_DIAS", "2")

    retencao.aplicar_retencao(db)

    agora = datetime.now(timezone.utc)
    recebida = ultima_mensagem_recebida_em(db, "5511900001111")
    assert recebida is not None and cloud.janela_aberta(recebida, agora) is True  # a de 20 h não foi apagada
    assert ultima_mensagem_recebida_em(db, "5511900002222") is None  # a de 5 dias foi, e a janela dela já estava fechada
    assert cloud.janela_aberta(None, agora) is False


def test_o_minimo_de_2_dias_protege_a_janela_de_24h(db, monkeypatch):
    db.add(MensagemConversa(contato="5511900001111", role="user", conteudo="oi", criado_em=_ha(1.5)))
    db.commit()
    monkeypatch.setenv("RETENCAO_CONVERSAS_DIAS", "1")  # vira 2: a mensagem de 36 h fica

    retencao.aplicar_retencao(db)

    assert db.query(MensagemConversa).count() == 1


# ---- conferir_cliente: AVISO por variável não configurada, sem mudar o código de saída ----

def test_conferir_cliente_avisa_cada_variavel_de_retencao_nao_configurada(cliente):
    avisos = " | ".join(cc.conferir(cliente)["avisos"])

    for nome in VARIAVEIS:
        assert f"{nome} não configurada" in avisos
    assert "contrato" in avisos


def test_conferir_cliente_nao_avisa_as_variaveis_configuradas_e_o_codigo_de_saida_nao_muda(cliente):
    _preencher(cliente, GEMINI_API_KEY="k" * 30, DASHBOARD_PASSWORD="senha-forte-123", OWNER_WHATSAPP_NUMBER="5591999990000",
               WHATSAPP_PHONE_NUMBER_ID="123456", WHATSAPP_ACCESS_TOKEN="t" * 40, WHATSAPP_APP_SECRET="s" * 32)
    (cliente / "data").mkdir(exist_ok=True)
    import shutil

    shutil.copy(RAIZ / "data" / "knowledge_base.exemplo.md", cliente / "data" / "knowledge_base.md")

    assert cc.main(["--pasta", str(cliente)]) == 0  # só avisos de retenção: continua 0
    _preencher(cliente, RETENCAO_CONVERSAS_DIAS="30", RETENCAO_LOGS_DECISAO_DIAS="30",
               RETENCAO_ATENDIMENTOS_DIAS="30", RETENCAO_LEADS_DIAS="30", RETENCAO_CONTATOS_DIAS="30")
    avisos = cc.conferir(cliente)["avisos"]

    assert not [a for a in avisos if "RETENCAO_" in a]
    assert cc.main(["--pasta", str(cliente)]) == 0


@pytest.mark.parametrize("valor", ["0", "", "abc", "-3"])
def test_conferir_cliente_trata_zero_vazio_e_invalido_como_nao_configurada(cliente, valor):
    _preencher(cliente, RETENCAO_LEADS_DIAS=valor)

    assert any("RETENCAO_LEADS_DIAS não configurada" in a for a in cc.conferir(cliente)["avisos"])


# ---- .env.example ----

@pytest.mark.parametrize("caminho", [RAIZ.parent / ".env.example", RAIZ / ".env.example", RAIZ / "clientes" / "_template" / ".env.example"],
                         ids=["raiz", "projeto", "template"])
def test_env_examples_documentam_as_variaveis_de_retencao_com_o_comentario_do_contrato(caminho):
    linhas = caminho.read_text(encoding="utf-8").splitlines()
    for nome in VARIAVEIS:
        assert f"{nome}=" in linhas  # vazia: desligada por padrão
    bloco = "\n".join(linhas)
    assert "definido em CONTRATO com o cliente" in bloco and "Receitas e despesas NUNCA" in bloco
    assert "BACKUP_INTERVAL_HORAS x 7 cópias" in bloco


# ---- Documentação ----

def test_readme_e_onboarding_descrevem_a_retencao():
    readme = (RAIZ / "README.md").read_text(encoding="utf-8")
    onboarding = (RAIZ / "ONBOARDING_CLIENTE.md").read_text(encoding="utf-8")
    for nome in VARIAVEIS:
        assert nome in readme and nome in onboarding
    assert "O que nunca é apagado" in readme and "receitas e despesas" in readme
    assert "BACKUP_INTERVAL_HORAS` x 7 cópias" in readme and "Encerramento de um cliente" in readme
    assert "scripts.dados_do_contato" in readme
    assert "backups mantêm o dado" in onboarding and "encerramento do cliente" in onboarding
