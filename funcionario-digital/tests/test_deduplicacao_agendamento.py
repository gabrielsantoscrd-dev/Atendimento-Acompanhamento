"""
Deduplicação por código em escalar_para_humano: um segundo pedido de agendamento (ou de venda confirmada) do MESMO
contato dentro de 24 horas atualiza o atendimento existente, sem criar outro e sem novo alerta. Também: orçamento na
retenção de leads e o texto do aviso do conferir_cliente.
"""

import shutil
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import scripts.conferir_cliente as cc
import scripts.dados_do_contato as script
import src.core.agent as agent
import src.core.retencao as retencao
from src.config.business_config import MOTIVO_AGENDAMENTO, MOTIVO_VENDA_CONFIRMADA, TEXTO_REMOVIDO
from src.db.models import Atendimento, Base, Contato, Lead
from src.modules.atendimento import handler as atendimento
from src.modules.vendas import qualification
from src.tools import escalate
from src.tools import ficha_contato as ficha
from tests.test_autorizacao_financeiro import _chamada
from tests.test_conferir_cliente import _preencher, cliente  # noqa: F401  (fixture e helper)
from tests.test_llm_resilience import gemini  # noqa: F401  (fixture: cliente Gemini falso)

CLIENTE = "5511987654321"
CLIENTE_SEM_NONO = "551187654321"
OUTRO = "5521955554444"
DONO = "5591999990000"
RAIZ = Path(__file__).resolve().parents[1]


def _ha(horas: float) -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=horas)


@pytest.fixture
def alertas(monkeypatch):
    """Registra TODOS os alertas ao dono (do escalonamento e do agente) e isola o Redis e o dono."""
    chamadas = []
    for nome in ("notificar_escalonamento", "notificar_emergencia", "notificar_crise"):
        monkeypatch.setattr(f"src.tools.escalate.{nome}", lambda *a, _n=nome, **k: chamadas.append(_n))
    monkeypatch.setattr(agent, "notificar_escalonamento", lambda *a, **k: chamadas.append("agente"))
    monkeypatch.setattr("src.tools.conversation_history._redis_client", None)
    monkeypatch.delenv("OWNER_WHATSAPP_NUMBER", raising=False)
    return chamadas


@pytest.fixture
def db(alertas):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    sessao = sessionmaker(bind=engine)()
    yield sessao
    sessao.close()


def _pedir(db, pergunta="consulta, de manhã", remetente=CLIENTE, motivo=MOTIVO_AGENDAMENTO, **extra):
    return escalate.escalar_para_humano_do_remetente(
        db, {"motivo": motivo, "pergunta_original": pergunta, **extra}, remetente)


def _envelhecer(db, horas):
    for a in db.query(Atendimento):
        a.criado_em = _ha(horas)
    db.commit()


# ---------------------------------------------------------------------------
# 1. Deduplicação
# ---------------------------------------------------------------------------

def test_a_janela_e_uma_constante_nomeada_de_24_horas_para_agendamento_e_venda():
    assert escalate.JANELA_DE_DEDUPLICACAO == timedelta(hours=24)
    assert escalate.JANELA_POR_MOTIVO[MOTIVO_AGENDAMENTO] == escalate.JANELA_POR_MOTIVO[MOTIVO_VENDA_CONFIRMADA] == timedelta(hours=24)
    assert escalate.MOTIVOS_DEDUPLICADOS[:2] == (MOTIVO_AGENDAMENTO, MOTIVO_VENDA_CONFIRMADA)  # os de pessoa estão em test_intencoes


def test_segundo_pedido_de_agendamento_atualiza_o_mesmo_atendimento_sem_criar_outro_nem_alertar(db, alertas):
    primeiro = _pedir(db, "consulta, de manhã")
    segundo = _pedir(db, "na verdade pode ser à tarde")

    assert primeiro["status"] == "escalado" and segundo["status"] == "atualizado"
    assert segundo["atendimento_id"] == primeiro["atendimento_id"]
    atendimento_unico = db.query(Atendimento).one()
    # a atualização ACRESCENTA ao fim: o início é preservado e o desejo mais recente fica por último
    assert atendimento_unico.pergunta == "consulta, de manhã | atualizado: na verdade pode ser à tarde"
    assert alertas == ["notificar_escalonamento"]  # UM alerta só: o do primeiro pedido


def test_o_resultado_ao_modelo_diz_que_o_pedido_ja_estava_registrado_e_foi_atualizado(db):
    _pedir(db)

    segundo = _pedir(db, "à tarde")

    assert "já estava registrado" in segundo["mensagem"] and "ATUALIZADO" in segundo["mensagem"]
    assert "NÃO foi criado um novo pedido" in segundo["mensagem"] and segundo["motivo"] == MOTIVO_AGENDAMENTO


def test_dentro_das_24_horas_atualiza_e_depois_das_24_horas_cria_um_novo(db, alertas):
    _pedir(db, "primeiro pedido")

    _envelhecer(db, 23.9)
    assert _pedir(db, "ainda dentro")["status"] == "atualizado"
    assert db.query(Atendimento).count() == 1

    _envelhecer(db, 24.1)
    novo = _pedir(db, "depois de 24 horas")
    assert novo["status"] == "escalado" and db.query(Atendimento).count() == 2
    assert alertas == ["notificar_escalonamento", "notificar_escalonamento"]  # o novo pedido avisa o dono de novo


def test_a_venda_confirmada_tambem_e_deduplicada(db, alertas):
    a = _pedir(db, MOTIVO_VENDA_CONFIRMADA, motivo=MOTIVO_VENDA_CONFIRMADA)
    b = _pedir(db, MOTIVO_VENDA_CONFIRMADA, motivo=MOTIVO_VENDA_CONFIRMADA)

    assert a["status"] == "escalado" and b["status"] == "atualizado" and db.query(Atendimento).count() == 1
    assert "venda confirmada" in b["mensagem"] and alertas == ["notificar_escalonamento"]


@pytest.mark.parametrize("motivo", ["reclamação", "pedido para falar com o dono", "pergunta médica", "fora do escopo"])
def test_outros_motivos_criam_um_registro_por_escalonamento(db, alertas, motivo):
    _pedir(db, "primeira", motivo=motivo)
    _pedir(db, "segunda", motivo=motivo)

    assert db.query(Atendimento).count() == 2 and alertas == ["notificar_escalonamento"] * 2


def test_motivos_diferentes_nao_se_deduplicam_entre_si(db):
    _pedir(db, "agendar", motivo=MOTIVO_AGENDAMENTO)
    _pedir(db, MOTIVO_VENDA_CONFIRMADA, motivo=MOTIVO_VENDA_CONFIRMADA)
    _pedir(db, "reclamação", motivo="reclamação")

    assert sorted(a.motivo for a in db.query(Atendimento)) == sorted([MOTIVO_AGENDAMENTO, MOTIVO_VENDA_CONFIRMADA, "reclamação"])


@pytest.mark.parametrize("tipo_alerta", ["emergencia", "crise"])
def test_emergencia_e_crise_nunca_sao_deduplicadas(db, alertas, tipo_alerta):
    # mesmo com o motivo de agendamento (adversarial), o tipo emergência/crise sempre cria um registro por ocorrência
    for _ in range(2):
        escalate.escalar_para_humano(db, {"motivo": MOTIVO_AGENDAMENTO, "pergunta_original": "x"}, remetente=CLIENTE, tipo_alerta=tipo_alerta)

    assert db.query(Atendimento).count() == 2


@pytest.mark.parametrize("mensagem", ["estou com dor no peito", "quero me matar", "meu cachorro engasgou com um osso"])
def test_pela_trava_cada_ocorrencia_gera_um_atendimento(db, mensagem):
    agent.processar_mensagem(db, mensagem, canal="whatsapp", contato=CLIENTE)
    agent.processar_mensagem(db, mensagem, canal="whatsapp", contato=CLIENTE)

    assert db.query(Atendimento).count() == 2


def test_outro_contato_nao_e_afetado(db):
    a = _pedir(db, "pedido do cliente", remetente=CLIENTE)
    b = _pedir(db, "pedido do outro", remetente=OUTRO)

    assert b["status"] == "escalado" and a["atendimento_id"] != b["atendimento_id"]
    assert {x.contato: x.pergunta for x in db.query(Atendimento)} == {CLIENTE: "pedido do cliente", OUTRO: "pedido do outro"}
    _pedir(db, "novo pedido do cliente", remetente=CLIENTE)
    assert {x.contato: x.pergunta for x in db.query(Atendimento)} == {
        CLIENTE: "pedido do cliente | atualizado: novo pedido do cliente", OUTRO: "pedido do outro"}


@pytest.mark.parametrize("gravado, recebido", [(CLIENTE_SEM_NONO, CLIENTE), (CLIENTE, CLIENTE_SEM_NONO)])
def test_variantes_do_nono_digito_deduplicam_o_mesmo_contato(db, gravado, recebido):
    _pedir(db, "primeiro", remetente=gravado)

    segundo = _pedir(db, "segundo", remetente=recebido)

    assert segundo["status"] == "atualizado" and db.query(Atendimento).one().pergunta == "primeiro | atualizado: segundo"


@pytest.mark.parametrize("processar", [atendimento.processar_pergunta, qualification.processar_mensagem], ids=["atendimento", "vendas"])
def test_o_modelo_falso_nao_consegue_escolher_o_contato(db, gemini, processar):
    # o atendimento do OUTRO existe e NÃO pode ser atualizado por uma conversa do CLIENTE, mesmo que o modelo tente
    _pedir(db, "pedido do outro", remetente=OUTRO)
    gemini(roteiro=[
        _chamada("escalar_para_humano", {"motivo": MOTIVO_AGENDAMENTO, "pergunta_original": "pedido do cliente", "contato": OUTRO,
                                         "remetente": OUTRO, "contato_conversa": OUTRO}),
        "Anotado.",
    ])

    processar(db, "quero marcar consulta", contato=CLIENTE)

    por_contato = {a.contato: a.pergunta for a in db.query(Atendimento)}
    assert por_contato == {OUTRO: "pedido do outro", CLIENTE: "pedido do cliente"}  # o do OUTRO ficou intacto


def test_sem_remetente_nao_ha_deduplicacao(db):
    _pedir(db, "a", remetente=None)
    _pedir(db, "b", remetente=None)

    assert db.query(Atendimento).count() == 2


def test_a_atualizacao_usa_texto_sanitizado(db):
    _pedir(db, "primeiro")

    _pedir(db, "<script>alert(1)</script> [tarde]\n{por favor}\t`ok`")

    pergunta = db.query(Atendimento).one().pergunta
    assert pergunta == "primeiro | atualizado: scriptalert(1)/script tarde por favor ok"
    assert not any(c in pergunta for c in "<>[]{}`\n\t")


def test_pergunta_vazia_ou_so_simbolos_nao_apaga_a_anterior(db):
    _pedir(db, "consulta, de manhã")

    _pedir(db, "  \n [] ")

    assert db.query(Atendimento).one().pergunta == "consulta, de manhã"


def test_a_pergunta_atualizada_e_truncada(db):
    _pedir(db, "primeiro")

    _pedir(db, "x" * 2000)

    assert len(db.query(Atendimento).one().pergunta) == escalate.TAMANHO_MAXIMO_DA_PERGUNTA_ATUALIZADA


def test_a_atualizacao_troca_o_detalhe_da_ficha(db):
    db.add(Contato(contato=CLIENTE, nome="Carlos", assunto="agendamento", situacao="agendamento_solicitado",
                   detalhe="consulta, de manhã", conversas=1, ultimo_contato_em=_ha(1)))
    db.commit()
    _pedir(db, "consulta, de manhã")

    _pedir(db, "consulta, [à tarde]")

    f = db.query(Contato).one()
    assert f.detalhe == "consulta, à tarde" and f.nome == "Carlos" and f.situacao == "agendamento_solicitado"


def test_a_atualizacao_nao_cria_ficha_nem_mexe_na_do_dono(db, monkeypatch):
    _pedir(db, "primeiro")
    _pedir(db, "segundo")
    assert db.query(Contato).count() == 0  # a ficha é criada pelo agente, não pelo escalonamento

    monkeypatch.setenv("OWNER_WHATSAPP_NUMBER", DONO)
    db.add(Contato(contato=DONO, detalhe="antigo", situacao="sem_pendencia", conversas=1, ultimo_contato_em=_ha(1)))
    db.commit()
    assert ficha.atualizar_detalhe_da_ficha(db, DONO, "novo") is None
    assert db.query(Contato).one().detalhe == "antigo"


def test_a_venda_confirmada_nao_mexe_no_detalhe_da_ficha(db):
    db.add(Contato(contato=CLIENTE, detalhe="consulta, de manhã", situacao="agendamento_solicitado", conversas=1, ultimo_contato_em=_ha(1)))
    db.commit()
    _pedir(db, MOTIVO_VENDA_CONFIRMADA, motivo=MOTIVO_VENDA_CONFIRMADA)

    _pedir(db, MOTIVO_VENDA_CONFIRMADA, motivo=MOTIVO_VENDA_CONFIRMADA)

    assert db.query(Contato).one().detalhe == "consulta, de manhã"


# ---------------------------------------------------------------------------
# Pelo agente, de ponta a ponta (modelo falso)
# ---------------------------------------------------------------------------

def test_pelo_agente_o_segundo_pedido_atualiza_a_ficha_e_nao_alerta_de_novo(db, gemini, alertas, monkeypatch):
    monkeypatch.setattr(agent, "classificar", lambda m, *_: "atendimento")
    gemini(roteiro=[
        _chamada("escalar_para_humano", {"motivo": MOTIVO_AGENDAMENTO, "pergunta_original": "consulta, de manhã"}), "Anotei!",
        _chamada("escalar_para_humano", {"motivo": MOTIVO_AGENDAMENTO, "pergunta_original": "consulta, à tarde"}), "Anotei a mudança!",
    ])

    r1 = agent.processar_mensagem(db, "quero marcar consulta de manhã", canal="whatsapp", contato=CLIENTE)
    r2 = agent.processar_mensagem(db, "na verdade pode ser à tarde", canal="whatsapp", contato=CLIENTE)

    assert r1["escalado"] is True and r2["escalado"] is False  # o segundo NÃO é um escalonamento novo
    assert db.query(Atendimento).count() == 1
    assert db.query(Atendimento).one().pergunta == "consulta, de manhã | atualizado: consulta, à tarde"
    f = db.query(Contato).one()
    assert (f.assunto, f.situacao, f.detalhe) == ("agendamento", "agendamento_solicitado", "consulta, à tarde")
    assert alertas == ["notificar_escalonamento", "agente"]  # os dois alertas são do PRIMEIRO pedido; o segundo não alertou


def test_pelo_agente_a_venda_confirmada_repetida_gera_um_atendimento(db, gemini, alertas, monkeypatch):
    monkeypatch.setattr(agent, "classificar", lambda m, *_: "vendas")
    pedido = {"motivo": MOTIVO_VENDA_CONFIRMADA, "pergunta_original": MOTIVO_VENDA_CONFIRMADA}
    gemini(roteiro=[_chamada("escalar_para_humano", pedido), "Uma pessoa vai finalizar.",
                    _chamada("escalar_para_humano", pedido), "Uma pessoa vai finalizar."])

    agent.processar_mensagem(db, "pode fechar, confirmo", canal="whatsapp", contato=CLIENTE)
    agent.processar_mensagem(db, "pode fechar, confirmo mesmo", canal="whatsapp", contato=CLIENTE)

    assert db.query(Atendimento).count() == 1 and db.query(Contato).one().situacao == "venda_confirmada"


def test_o_escalonamento_comum_pelo_agente_continua_alertando_e_criando_um_por_vez(db, gemini, alertas, monkeypatch):
    monkeypatch.setattr(agent, "classificar", lambda m, *_: "atendimento")
    gemini(roteiro=[_chamada("escalar_para_humano", {"motivo": "reclamação", "pergunta_original": "a"}), "Ok.",
                    _chamada("escalar_para_humano", {"motivo": "reclamação", "pergunta_original": "b"}), "Ok."])

    r1 = agent.processar_mensagem(db, "reclamação 1", canal="whatsapp", contato=CLIENTE)
    r2 = agent.processar_mensagem(db, "reclamação 2", canal="whatsapp", contato=CLIENTE)

    assert r1["escalado"] is True and r2["escalado"] is True and db.query(Atendimento).count() == 2


# ---------------------------------------------------------------------------
# 2. Regra curta no prompt, ao lado das da ficha
# ---------------------------------------------------------------------------

def test_a_regra_do_pedido_repetido_esta_ao_lado_das_regras_da_ficha_e_vai_aos_dois_modulos(db, monkeypatch):
    regra = " ".join(ficha.REGRAS_DA_FICHA.split())

    assert "se o cliente pedir de novo ou mudar a preferência" in regra
    assert "diga que o pedido está com a equipe, repita o que foi anotado e pergunte se ele quer mudar algo, sem prometer horário" in regra
    assert "NÃO crie um novo pedido duplicado" in regra  # a regra anterior continua
    db.add(Contato(contato=CLIENTE, nome="Carlos", assunto="agendamento", situacao="agendamento_solicitado",
                   detalhe="consulta, de manhã", conversas=1, ultimo_contato_em=_ha(24 * 6)))
    db.commit()
    capturado = {}

    def espiao(modulo):
        def falso(sistema, mensagens, tools=None, max_tokens=1024):
            capturado[modulo] = sistema
            return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text="ok")])
        return falso

    monkeypatch.setattr(atendimento, "call_claude", espiao("atendimento"))
    monkeypatch.setattr(qualification, "call_claude", espiao("vendas"))
    atendimento.processar_pergunta(db, "oi", contato=CLIENTE)
    qualification.processar_mensagem(db, "oi", contato=CLIENTE)

    for modulo in ("atendimento", "vendas"):
        assert "mudar a preferência" in capturado[modulo]


def test_os_prompts_dos_modulos_nao_foram_reescritos():
    from src.modules.atendimento.prompts import SYSTEM_PROMPT as atendimento_prompt
    from src.modules.vendas.prompts import SYSTEM_PROMPT as vendas_prompt

    assert "ficha" not in atendimento_prompt.lower() and "ficha" not in vendas_prompt.lower()


# ---------------------------------------------------------------------------
# 3a. RETENCAO_LEADS_DIAS também troca o orçamento (nenhum relatório ou painel o usa)
# ---------------------------------------------------------------------------

def test_nenhum_relatorio_nem_painel_depende_do_orcamento_estimado():
    usam = sorted(
        str(p.relative_to(RAIZ)).replace("\\", "/")
        for p in (RAIZ / "src").rglob("*.py") if "orcamento_estimado" in p.read_text(encoding="utf-8")
    )
    assert usam == ["src/core/retencao.py", "src/db/models.py", "src/db/seed_data.py", "src/tools/crm.py"]  # sem api/ nem relatórios


@pytest.fixture(autouse=True)
def _sem_variaveis_de_retencao(monkeypatch):
    for nome in retencao.VARIAVEIS_DE_RETENCAO:
        monkeypatch.delenv(nome, raising=False)


def test_a_retencao_troca_o_orcamento_e_mantem_nulo_o_que_e_nulo(db, monkeypatch):
    db.add_all([
        Lead(nome="A", contato="5511900000001", orcamento_estimado="até 500 reais", status="novo", ultimo_contato_em=_ha(24 * 20)),
        Lead(nome="B", contato="5511900000002", orcamento_estimado=None, necessidade=None, status="novo", ultimo_contato_em=_ha(24 * 20)),
        Lead(nome="C", contato="5511900000003", orcamento_estimado="recente", status="novo", ultimo_contato_em=_ha(24)),
    ])
    db.commit()
    monkeypatch.setenv("RETENCAO_LEADS_DIAS", "10")

    assert retencao.aplicar_retencao(db) == {"leads": 2}

    a, b, c = db.query(Lead).order_by(Lead.id).all()
    assert a.orcamento_estimado == TEXTO_REMOVIDO and b.orcamento_estimado is None and c.orcamento_estimado == "recente"
    assert retencao.aplicar_retencao(db) == {"leads": 0}  # nada a refazer


def test_lead_ja_anonimizado_antes_ainda_perde_o_orcamento_na_proxima_rodada(db, monkeypatch):
    db.add(Lead(nome=TEXTO_REMOVIDO, contato=TEXTO_REMOVIDO, necessidade=TEXTO_REMOVIDO, orcamento_estimado="até 500 reais",
                status="novo", ultimo_contato_em=_ha(24 * 20)))
    db.commit()
    monkeypatch.setenv("RETENCAO_LEADS_DIAS", "10")

    assert retencao.aplicar_retencao(db) == {"leads": 1}
    assert db.query(Lead).one().orcamento_estimado == TEXTO_REMOVIDO


def test_apagar_por_contato_tambem_troca_o_orcamento_do_lead(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", "sqlite:///restaurado-pelo-monkeypatch.db")
    caminho = tmp_path / "data" / "app.db"
    caminho.parent.mkdir()
    engine = create_engine(f"sqlite:///{caminho.as_posix()}")
    Base.metadata.create_all(engine)
    sessao = sessionmaker(bind=engine)()
    sessao.add(Lead(nome="Carlos", contato=CLIENTE, necessidade="n", orcamento_estimado="até 500 reais", status="novo"))
    sessao.commit()
    sessao.close()
    engine.dispose()

    codigo = script.main(["apagar", "--contato", CLIENTE, "--banco", str(caminho), "--confirmar"])
    capsys.readouterr()

    con = sqlite3.connect(caminho)
    try:
        assert codigo == 0
        assert con.execute("SELECT nome, contato, necessidade, orcamento_estimado FROM leads").fetchall() == [
            (TEXTO_REMOVIDO, TEXTO_REMOVIDO, TEXTO_REMOVIDO, TEXTO_REMOVIDO)]
    finally:
        con.close()


def test_readme_e_env_examples_dizem_que_o_orcamento_tambem_e_trocado():
    readme = " ".join((RAIZ / "README.md").read_text(encoding="utf-8").split())
    assert "`orcamento_estimado` dos leads sem atividade" in readme
    assert "Nenhum relatório nem painel usa o `orcamento_estimado`" in readme
    for caminho in (RAIZ.parent / ".env.example", RAIZ / ".env.example", RAIZ / "clientes" / "_template" / ".env.example"):
        assert "necessidade e orçamento dos leads" in caminho.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 3b. conferir_cliente: valor inválido ou negativo diz que a retenção ficou desligada
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("valor", ["abc", "-3", "0", "", "1.5"])
def test_conferir_cliente_diz_que_a_retencao_da_variavel_ficou_desligada(cliente, valor):
    _preencher(cliente, RETENCAO_LEADS_DIAS=valor)

    avisos = [a for a in cc.conferir(cliente)["avisos"] if a.startswith("RETENCAO_LEADS_DIAS")]

    assert len(avisos) == 1
    assert "não configurada" in avisos[0] and "a retenção desta variável ficou desligada" in avisos[0]
    assert "inválida ou negativa" in avisos[0]


def test_o_aviso_e_o_mesmo_para_todas_as_variaveis_e_o_codigo_de_saida_nao_muda(cliente):
    _preencher(cliente, GEMINI_API_KEY="k" * 30, DASHBOARD_PASSWORD="senha-forte-123", OWNER_WHATSAPP_NUMBER="5591999990000",
               WHATSAPP_PHONE_NUMBER_ID="123456", WHATSAPP_ACCESS_TOKEN="t" * 40, WHATSAPP_APP_SECRET="s" * 32,
               RETENCAO_CONVERSAS_DIAS="abc", RETENCAO_LOGS_DECISAO_DIAS="-5")
    (cliente / "data").mkdir(exist_ok=True)
    shutil.copy(RAIZ / "data" / "knowledge_base.exemplo.md", cliente / "data" / "knowledge_base.md")

    avisos = " | ".join(cc.conferir(cliente)["avisos"])

    assert "RETENCAO_CONVERSAS_DIAS não configurada" in avisos and "RETENCAO_LOGS_DECISAO_DIAS não configurada" in avisos
    assert avisos.count("a retenção desta variável ficou desligada") == 5  # as 5 variáveis desligadas
    assert cc.main(["--pasta", str(cliente)]) == 0  # só avisos: o código de saída não muda
