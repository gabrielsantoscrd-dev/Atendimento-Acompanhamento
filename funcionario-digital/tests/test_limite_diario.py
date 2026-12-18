"""
Teto DIÁRIO de respostas por contato e por instância (src/core/limite_diario.py). Os testes passam pelo trabalhador
do WhatsApp de verdade (_fase_processamento e _fase_envio) contra um banco em memória, com o modelo falso e um
relógio falso, para provar o que vai ou não vai para a Meta.
"""

import logging
from datetime import datetime, timedelta, timezone
from itertools import count

import pytest
from sqlalchemy.orm import sessionmaker

import scripts.conferir_cliente as cc
import src.core.agent as agent
import src.core.limite_diario as limite
import src.core.whatsapp_worker as trabalhador
from src.config.business_config import (
    MENSAGEM_APENAS_TEXTO, MENSAGEM_CRISE, MENSAGEM_EMERGENCIA, MENSAGEM_LIMITE_DIARIO, MENSAGEM_PEDIDO_DE_PESSOA,
    MOTIVO_LIMITE_DIARIO, MOTIVO_LIMITE_DIARIO_INSTANCIA,
)
from src.db.models import Atendimento, WhatsAppEvento
from tests.test_conferir_cliente import _preencher, cliente  # noqa: F401  (fixture e helper)
from tests.test_deduplicacao_agendamento import CLIENTE, DONO, OUTRO, alertas, db  # noqa: F401  (fixtures e constantes)
from tests.test_llm_resilience import gemini  # noqa: F401  (fixture: cliente Gemini falso)

TERCEIRO = "5531977776666"
_sequencia = count(1)


@pytest.fixture(autouse=True)
def ambiente(monkeypatch):
    for nome in (limite.VARIAVEL_POR_CONTATO, limite.VARIAVEL_INSTANCIA, limite.VARIAVEL_FUSO):
        monkeypatch.delenv(nome, raising=False)
    limite._ja_avisadas.clear()
    _deslocamento[0] = timedelta(0)
    monkeypatch.setattr(agent, "classificar", lambda m, *_: "atendimento")


@pytest.fixture
def meta(monkeypatch):
    """Dublê da Meta: registra o que seria ENVIADO e mantém a janela de 24 h aberta."""
    enviadas = []
    monkeypatch.setattr("src.integrations.whatsapp_cloud_client.enviar_texto", lambda para, texto: enviadas.append((para, texto)) or "wamid.R")
    return enviadas


@pytest.fixture
def instancia(monkeypatch):
    """Registra os alertas de limite da instância (o alerta real só roda com o dono configurado)."""
    chamadas = []
    monkeypatch.setattr(agent, "notificar_limite_da_instancia", lambda: chamadas.append("instancia"))
    return chamadas


_deslocamento = [timedelta(0)]  # relógio falso: o quanto o "agora" dos eventos semeados está adiantado


def _agora_utc():
    return datetime.now(timezone.utc).replace(tzinfo=None) + _deslocamento[0]


def _evento(db, contato, texto="oi", tipo="text", **campos):
    e = WhatsAppEvento(wamid=f"wamid.T{next(_sequencia)}", contato=contato, tipo=tipo, texto=texto, enviado_em=_agora_utc(),
                       status=campos.pop("status", "pendente"), recebido_em=_agora_utc(), **campos)
    db.add(e)
    db.commit()
    return e


def _receber(db, contato, texto="oi", tipo="text"):
    """Uma mensagem passando pelo trabalhador: processamento e (se houver resposta) envio."""
    e = _evento(db, contato, texto, tipo)
    trabalhador._fase_processamento(db, e)
    if e.status == "a_enviar":
        trabalhador._fase_envio(db, e)
    return e


def _ja_enviadas(db, contato, quantidade):
    """Semeia respostas JÁ enviadas hoje (eventos concluídos, como o trabalhador os deixa)."""
    for _ in range(quantidade):
        _evento(db, contato, texto=None, status="concluido", tentativas_envio=1)


def _com_limites(monkeypatch, contato=None, instancia=None):
    if contato is not None:
        monkeypatch.setenv(limite.VARIAVEL_POR_CONTATO, str(contato))
    if instancia is not None:
        monkeypatch.setenv(limite.VARIAVEL_INSTANCIA, str(instancia))


def _atendimentos(db, motivo):
    return db.query(Atendimento).filter(Atendimento.motivo == motivo).all()


# ---------------------------------------------------------------------------
# Variáveis
# ---------------------------------------------------------------------------

def test_os_padroes_sao_60_por_contato_e_600_por_instancia():
    assert (limite.limite_por_contato(), limite.limite_da_instancia()) == (60, 600)


@pytest.mark.parametrize("valor", ["0", "abc", "-5", "1.5", " ", ""])
def test_valor_zero_ou_invalido_volta_ao_padrao_com_warning(monkeypatch, caplog, valor):
    monkeypatch.setenv(limite.VARIAVEL_POR_CONTATO, valor)
    caplog.set_level(logging.WARNING)

    assert limite.limite_por_contato() == 60
    avisos = [r.getMessage() for r in caplog.records if "inválida" in r.getMessage()]
    assert (len(avisos) == 1) == (valor.strip() != "")  # vazio é "não configurada": sem aviso
    assert not avisos or (limite.VARIAVEL_POR_CONTATO in avisos[0] and "abc" not in avisos[0])


def test_o_warning_sai_uma_vez_por_variavel(monkeypatch, caplog):
    monkeypatch.setenv(limite.VARIAVEL_INSTANCIA, "0")
    caplog.set_level(logging.WARNING)

    limite.limite_da_instancia()
    limite.limite_da_instancia()

    assert len([r for r in caplog.records if limite.VARIAVEL_INSTANCIA in r.getMessage()]) == 1


def test_valor_valido_e_lido_a_cada_chamada(monkeypatch):
    _com_limites(monkeypatch, contato=5, instancia=7)

    assert (limite.limite_por_contato(), limite.limite_da_instancia()) == (5, 7)


# ---------------------------------------------------------------------------
# Contagem a partir do banco (sobrevive a reinício)
# ---------------------------------------------------------------------------

def test_a_contagem_sobrevive_a_reinicio(db, monkeypatch):
    _com_limites(monkeypatch, contato=3)
    _ja_enviadas(db, CLIENTE, 3)

    # "reinício": estado em memória zerado e uma sessão nova no mesmo banco
    limite._ja_avisadas.clear()
    nova = sessionmaker(bind=db.get_bind())()
    try:
        assert limite.respostas_do_contato_hoje(nova, CLIENTE) == 3
        assert limite.limite_excedido(nova, CLIENTE) == "contato"
    finally:
        nova.close()


def test_so_conta_resposta_enviada_hoje(db, monkeypatch):
    _evento(db, CLIENTE, status="concluido", tentativas_envio=1)  # conta
    _evento(db, CLIENTE, status="concluido", tentativas_envio=0)  # encerrado em silêncio: não conta
    _evento(db, CLIENTE, status="erro", tentativas_envio=3)  # não foi enviada
    _evento(db, CLIENTE, status="a_enviar", tentativas_envio=0)  # ainda não foi enviada
    ontem = _evento(db, CLIENTE, status="concluido", tentativas_envio=1)
    ontem.recebido_em = _agora_utc() - timedelta(days=2)
    db.commit()

    assert limite.respostas_do_contato_hoje(db, CLIENTE) == 1


def test_as_variantes_do_nono_digito_contam_como_o_mesmo_contato(db):
    _evento(db, "5511987654321", status="concluido", tentativas_envio=1)
    _evento(db, "551187654321", status="concluido", tentativas_envio=1)

    assert limite.respostas_do_contato_hoje(db, "5511987654321") == 2


def test_nao_ha_tabela_nova():
    from src.db.models import Base

    assert "limites_diarios" not in Base.metadata.tables
    assert sorted(t for t in Base.metadata.tables if "limite" in t) == []


# ---------------------------------------------------------------------------
# Ao passar do limite: uma única resposta fixa, depois nada
# ---------------------------------------------------------------------------

def test_uma_unica_resposta_fixa_ao_passar_do_limite_e_nenhuma_depois(db, gemini, meta, alertas, monkeypatch):
    _com_limites(monkeypatch, contato=2)
    cliente_ia = gemini(roteiro=["resposta 1", "resposta 2"])

    _receber(db, CLIENTE, "um")
    _receber(db, CLIENTE, "dois")
    assert [t for _, t in meta] == ["resposta 1", "resposta 2"] and len(cliente_ia.chamadas) == 2

    _receber(db, CLIENTE, "tres")  # passou do limite: a resposta fixa, sem chamar a IA
    assert meta[-1] == (CLIENTE, MENSAGEM_LIMITE_DIARIO) and len(meta) == 3 and len(cliente_ia.chamadas) == 2

    for texto in ("quatro", "cinco", "seis"):  # depois disso, nada
        e = _receber(db, CLIENTE, texto)
        assert (e.status, e.tentativas_envio, e.resposta, e.texto) == ("concluido", 0, None, None)
    assert len(meta) == 3 and len(cliente_ia.chamadas) == 2


def test_o_escalonamento_e_comum_e_com_motivo_fixo_uma_unica_vez(db, gemini, meta, alertas, monkeypatch):
    _com_limites(monkeypatch, contato=1)
    gemini(roteiro=["ok"])
    _receber(db, CLIENTE, "um")
    alertas.clear()

    _receber(db, CLIENTE, "dois")
    _receber(db, CLIENTE, "tres")

    a, = _atendimentos(db, MOTIVO_LIMITE_DIARIO)
    assert (a.contato, a.escalado_para_humano, a.pergunta) == (CLIENTE, True, MOTIVO_LIMITE_DIARIO)  # sem texto do cliente
    assert MOTIVO_LIMITE_DIARIO == "limite diário de mensagens"
    assert alertas == ["notificar_escalonamento"]  # escalonamento comum, avisado uma vez


def test_a_mensagem_fixa_e_a_do_pedido():
    assert MENSAGEM_LIMITE_DIARIO == ("Recebi suas mensagens. Para não sobrecarregar o atendimento, "
                                      "uma pessoa da nossa equipe vai continuar com você.")


def test_a_resposta_fixa_conta_como_enviada_e_o_silencio_nao(db, gemini, meta, monkeypatch):
    _com_limites(monkeypatch, contato=1)
    gemini(roteiro=["ok"])
    _receber(db, CLIENTE, "um")
    _receber(db, CLIENTE, "dois")  # fixa
    _receber(db, CLIENTE, "tres")  # silêncio

    assert limite.respostas_do_contato_hoje(db, CLIENTE) == 2


def test_mensagem_que_nao_e_texto_tambem_respeita_o_teto(db, gemini, meta, monkeypatch):
    _com_limites(monkeypatch, contato=1)
    _receber(db, CLIENTE, None, tipo="image")  # resposta fixa de "só texto": conta
    assert meta == [(CLIENTE, MENSAGEM_APENAS_TEXTO)]

    _receber(db, CLIENTE, None, tipo="audio")  # passou do limite: a fixa do teto
    _receber(db, CLIENTE, None, tipo="audio")  # depois, nada

    assert [t for _, t in meta] == [MENSAGEM_APENAS_TEXTO, MENSAGEM_LIMITE_DIARIO]


# ---------------------------------------------------------------------------
# Exceções
# ---------------------------------------------------------------------------

def test_emergencia_e_crise_nunca_sao_bloqueadas(db, gemini, meta, monkeypatch):
    _com_limites(monkeypatch, contato=1)
    gemini(roteiro=["ok"])
    _receber(db, CLIENTE, "um")
    _receber(db, CLIENTE, "dois")  # fixa do teto
    _receber(db, CLIENTE, "tres")  # silêncio
    antes = len(meta)

    _receber(db, CLIENTE, "estou com dor no peito e falta de ar")
    _receber(db, CLIENTE, "quero me matar")

    assert [t for _, t in meta[antes:]] == [MENSAGEM_EMERGENCIA, MENSAGEM_CRISE]


def test_emergencia_responde_tambem_com_o_teto_da_instancia_estourado(db, meta, monkeypatch):
    _com_limites(monkeypatch, instancia=1)
    _ja_enviadas(db, OUTRO, 5)

    _receber(db, CLIENTE, "meu pai desmaiou agora")

    assert [t for _, t in meta] == [MENSAGEM_EMERGENCIA]


def test_o_dono_nunca_e_limitado_nem_conta(db, gemini, meta, monkeypatch):
    monkeypatch.setenv("OWNER_WHATSAPP_NUMBER", DONO)
    _com_limites(monkeypatch, contato=1, instancia=1)
    _ja_enviadas(db, DONO, 10)
    gemini(roteiro=["r1", "r2", "r3"])

    assert limite.limite_excedido(db, DONO) is None
    assert limite.respostas_da_instancia_hoje(db) == 0  # as respostas do dono não contam na instância
    for texto in ("a", "b", "c"):
        _receber(db, DONO, texto)

    assert [t for _, t in meta] == ["r1", "r2", "r3"]
    assert _atendimentos(db, MOTIVO_LIMITE_DIARIO) == [] and _atendimentos(db, MOTIVO_LIMITE_DIARIO_INSTANCIA) == []


def test_contatos_diferentes_nao_se_afetam(db, gemini, meta, monkeypatch):
    _com_limites(monkeypatch, contato=2)
    _ja_enviadas(db, CLIENTE, 2)
    gemini(roteiro=["para o outro"])

    _receber(db, CLIENTE, "oi")  # CLIENTE passou: fixa
    _receber(db, OUTRO, "oi")  # OUTRO não

    assert meta == [(CLIENTE, MENSAGEM_LIMITE_DIARIO), (OUTRO, "para o outro")]


def test_o_pedido_de_pessoa_mantem_a_primeira_resposta_fixa_do_dia_mesmo_acima_do_limite(db, gemini, meta, monkeypatch):
    _com_limites(monkeypatch, contato=2)
    _ja_enviadas(db, CLIENTE, 2)

    _receber(db, CLIENTE, "quero falar com uma pessoa")  # a primeira fixa de pedido de pessoa do dia: enviada
    _receber(db, CLIENTE, "tem alguém aí?")  # as seguintes entram no teto: a fixa do teto, uma vez
    _receber(db, CLIENTE, "quero falar com um atendente")  # e depois, nada
    _receber(db, CLIENTE, "oi")

    assert [t for _, t in meta] == [MENSAGEM_PEDIDO_DE_PESSOA, MENSAGEM_LIMITE_DIARIO]


def test_o_pedido_de_pessoa_e_a_guarda_de_saida_contam_no_teto(db, gemini, meta, monkeypatch):
    _com_limites(monkeypatch, contato=3)
    gemini(roteiro=["Vou te passar para um atendente agora mesmo."])

    _receber(db, CLIENTE, "quero falar com uma pessoa")  # 1 (pedido de pessoa)
    _receber(db, CLIENTE, "estou insatisfeito")  # 2 (a IA promete; a guarda escala)
    _receber(db, CLIENTE, "oi")  # 3 (a IA já não tem roteiro: cai no fallback; também é uma resposta enviada)

    assert limite.respostas_do_contato_hoje(db, CLIENTE) == 3
    assert limite.limite_excedido(db, CLIENTE) == "contato"


# ---------------------------------------------------------------------------
# Instância
# ---------------------------------------------------------------------------

def test_teto_da_instancia_mesma_regra_e_um_unico_alerta_ao_dono_por_dia(db, gemini, meta, instancia, alertas, monkeypatch):
    _com_limites(monkeypatch, instancia=3)
    _ja_enviadas(db, OUTRO, 3)

    _receber(db, CLIENTE, "oi")  # primeiro contato acima do teto: a fixa
    _receber(db, TERCEIRO, "oi")  # outro contato: também a fixa, mas SEM novo alerta ao dono
    _receber(db, CLIENTE, "oi de novo")  # depois, nada
    _receber(db, TERCEIRO, "oi de novo")

    assert [(p, t) for p, t in meta] == [(CLIENTE, MENSAGEM_LIMITE_DIARIO), (TERCEIRO, MENSAGEM_LIMITE_DIARIO)]
    assert instancia == ["instancia"]  # um único alerta
    assert len(_atendimentos(db, MOTIVO_LIMITE_DIARIO_INSTANCIA)) == 2  # um registro por contato...
    assert alertas == []  # ...sem o alerta comum de escalonamento por contato
    assert MOTIVO_LIMITE_DIARIO_INSTANCIA == "limite diário de mensagens da instância"


def test_o_alerta_da_instancia_so_sai_uma_vez_mesmo_depois_de_reiniciar(db, meta, instancia, monkeypatch):
    _com_limites(monkeypatch, instancia=1)
    _ja_enviadas(db, OUTRO, 1)

    _receber(db, CLIENTE, "oi")
    limite._ja_avisadas.clear()  # "reinício"
    _receber(db, TERCEIRO, "oi")

    assert instancia == ["instancia"]  # a marca está no banco, não na memória


def test_o_teto_do_contato_vale_primeiro_e_nao_gera_alerta_da_instancia(db, gemini, meta, instancia, monkeypatch):
    _com_limites(monkeypatch, contato=1, instancia=1000)
    _ja_enviadas(db, CLIENTE, 1)

    _receber(db, CLIENTE, "oi")

    assert instancia == [] and len(_atendimentos(db, MOTIVO_LIMITE_DIARIO)) == 1


# ---------------------------------------------------------------------------
# Dia seguinte (relógio falso)
# ---------------------------------------------------------------------------

def test_no_dia_seguinte_volta_ao_normal_e_o_alerta_da_instancia_sai_de_novo(db, gemini, meta, instancia, monkeypatch):
    _com_limites(monkeypatch, contato=1, instancia=1)
    _ja_enviadas(db, OUTRO, 1)
    _receber(db, CLIENTE, "oi")  # fixa; alerta da instância
    _receber(db, CLIENTE, "oi")  # silêncio
    assert [t for _, t in meta] == [MENSAGEM_LIMITE_DIARIO] and instancia == ["instancia"]

    amanha = datetime.now().astimezone() + timedelta(days=1)
    monkeypatch.setattr(limite, "_agora", lambda: amanha)
    _deslocamento[0] = timedelta(days=1)  # os eventos recebidos a partir de agora são "de amanhã"
    assert limite.limite_excedido(db, CLIENTE) is None  # o dia virou: contagem zerada

    gemini(roteiro=["bom dia"])
    _receber(db, CLIENTE, "bom dia")
    assert meta[-1] == (CLIENTE, "bom dia")

    _com_limites(monkeypatch, contato=1, instancia=1)  # no dia seguinte o teto vale de novo, com outro aviso e outro alerta
    _receber(db, TERCEIRO, "oi")
    assert meta[-1] == (TERCEIRO, MENSAGEM_LIMITE_DIARIO) and instancia == ["instancia", "instancia"]


def test_o_dia_e_corrido_no_fuso_padrao_mesmo_com_relogio_em_outro_fuso(monkeypatch):
    monkeypatch.setattr(limite, "_agora", lambda: datetime(2026, 11, 19, 15, 30, tzinfo=timezone(timedelta(hours=-3))))

    # meia-noite de 19/11 em UTC-3 = 03:00 UTC
    assert limite.inicio_do_dia_utc() == datetime(2026, 11, 19, 3, 0)


# ---------------------------------------------------------------------------
# Falhas e logs
# ---------------------------------------------------------------------------

def test_se_o_banco_falhar_na_contagem_nao_bloqueia(db, monkeypatch, caplog):
    monkeypatch.setattr(limite, "respostas_do_contato_hoje", lambda *a: (_ for _ in ()).throw(RuntimeError("banco fora")))

    assert limite.limite_excedido(db, CLIENTE) is None
    assert "Não foi possível consultar o teto diário" in caplog.text


def test_sem_contato_nao_ha_limite(db):
    assert limite.limite_excedido(db, None) is None


def test_nenhum_log_traz_texto_de_cliente_nem_o_numero(db, gemini, meta, instancia, monkeypatch, caplog):
    _com_limites(monkeypatch, contato=1, instancia=1000)
    caplog.set_level(logging.DEBUG)
    gemini(roteiro=["resposta"])
    _receber(db, CLIENTE, "Texto Reservado 1")
    _receber(db, CLIENTE, "Texto Reservado 2")  # fixa
    _receber(db, CLIENTE, "Texto Reservado 3")  # silêncio

    log = caplog.text
    assert "teto diário" in log.lower()
    assert "Reservado" not in log and CLIENTE not in log


def test_o_historico_nao_guarda_o_texto_das_mensagens_em_silencio(db, gemini, meta, monkeypatch):
    from src.db.models import MensagemConversa

    _com_limites(monkeypatch, contato=1)
    _ja_enviadas(db, CLIENTE, 1)
    _receber(db, CLIENTE, "mensagem 1")  # fixa
    _receber(db, CLIENTE, "mensagem em silencio")

    conteudos = [m.conteudo for m in db.query(MensagemConversa)]
    assert "mensagem em silencio" not in conteudos and MENSAGEM_LIMITE_DIARIO in conteudos


# ---------------------------------------------------------------------------
# conferir_cliente, .env.example e README
# ---------------------------------------------------------------------------

def _avisos(cliente_dir):
    return [a for a in cc.conferir(cliente_dir)["avisos"] if a.startswith("LIMITE_RESPOSTAS_DIA")]


def test_conferir_cliente_nao_avisa_com_os_padroes_ou_sem_as_variaveis(cliente):
    assert _avisos(cliente) == []
    _preencher(cliente, LIMITE_RESPOSTAS_DIA_POR_CONTATO="60", LIMITE_RESPOSTAS_DIA_INSTANCIA="600")
    assert _avisos(cliente) == []
    _preencher(cliente, LIMITE_RESPOSTAS_DIA_POR_CONTATO="1000", LIMITE_RESPOSTAS_DIA_INSTANCIA="20000")  # no limite da faixa
    assert _avisos(cliente) == []


@pytest.mark.parametrize("nome, valor", [("LIMITE_RESPOSTAS_DIA_POR_CONTATO", "1001"), ("LIMITE_RESPOSTAS_DIA_INSTANCIA", "20001"),
                                         ("LIMITE_RESPOSTAS_DIA_POR_CONTATO", "999999")])
def test_conferir_cliente_avisa_acima_da_faixa_razoavel_sem_mostrar_o_valor(cliente, nome, valor):
    _preencher(cliente, **{nome: valor})

    avisos = _avisos(cliente)

    assert len(avisos) == 1 and avisos[0].startswith(nome) and "acima de" in avisos[0] and valor not in avisos[0]


@pytest.mark.parametrize("valor", ["0", "abc", "-1"])
def test_conferir_cliente_avisa_valor_invalido(cliente, valor):
    _preencher(cliente, LIMITE_RESPOSTAS_DIA_POR_CONTATO=valor)

    avisos = _avisos(cliente)

    assert len(avisos) == 1 and "valor padrão" in avisos[0]


def test_os_tres_env_example_trazem_as_variaveis_com_os_padroes():
    from tests.test_env_examples import ARQUIVO_RAIZ, COMPLETO, TEMPLATE, _linhas

    for arquivo in (ARQUIVO_RAIZ, COMPLETO, TEMPLATE):
        linhas = _linhas(arquivo)
        assert linhas.count("LIMITE_RESPOSTAS_DIA_POR_CONTATO=60") == 1 and linhas.count("LIMITE_RESPOSTAS_DIA_INSTANCIA=600") == 1


def test_o_readme_documenta_os_limites_os_motivos_e_o_que_nao_e():
    from pathlib import Path

    readme = " ".join((Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8").split())
    for trecho in ("LIMITE_RESPOSTAS_DIA_POR_CONTATO", "LIMITE_RESPOSTAS_DIA_INSTANCIA", "`limite diário de mensagens`",
                   "`limite diário de mensagens da instância`", "sobrevive a reinício", "não há tabela nova",
                   "emergência e crise continuam respondendo **sempre**", "um único alerta por dia",
                   "não é proteção contra todas as formas de abuso", "o dono nunca é limitado"):
        assert trecho in readme, trecho
