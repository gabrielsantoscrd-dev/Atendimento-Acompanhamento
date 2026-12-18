"""
Fuso do "dia" do teto diário (FUSO_HORARIO, padrão America/Sao_Paulo, via zoneinfo): o container roda em UTC e um dia em
UTC reiniciaria o teto às 21h em Brasília. Os horários no banco continuam em UTC; o fuso só entra no cálculo do início
e do fim do dia (e da marca de "primeira vez no dia"). Todos os testes usam relógio falso.
"""

import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.orm import sessionmaker

import scripts.conferir_cliente as cc
import src.core.limite_diario as limite
from src.config.business_config import (
    MENSAGEM_LIMITE_DIARIO, MENSAGEM_PEDIDO_DE_PESSOA, MOTIVO_LIMITE_DIARIO,
)
from src.db.models import Atendimento, MensagemConversa, WhatsAppEvento
from tests.test_conferir_cliente import _preencher, cliente  # noqa: F401  (fixture e helper)
from tests.test_deduplicacao_agendamento import CLIENTE, alertas, db  # noqa: F401  (fixtures e constantes)
from tests.test_limite_diario import (  # noqa: F401  (fixtures autouse e helpers)
    _com_limites, _deslocamento, _receber, ambiente, instancia, meta,
)
from tests.test_llm_resilience import gemini  # noqa: F401  (fixture: cliente Gemini falso)

SP = ZoneInfo("America/Sao_Paulo")
_n = [0]


def _utc(*args) -> datetime:
    return datetime(*args)  # naive, em UTC (como o banco guarda)


def _relogio(monkeypatch, instante_utc: datetime) -> None:
    """Relógio falso: o 'agora' do teto e o carimbo dos eventos criados daqui para a frente."""
    monkeypatch.setattr(limite, "_agora", lambda: instante_utc.replace(tzinfo=timezone.utc).astimezone(limite.fuso_do_dia()))
    _deslocamento[0] = instante_utc - datetime.now(timezone.utc).replace(tzinfo=None)


def _enviada_em(db, contato, quando_utc: datetime) -> None:
    _n[0] += 1
    db.add(WhatsAppEvento(wamid=f"wamid.F{_n[0]}", contato=contato, tipo="text", status="concluido", tentativas_envio=1,
                          recebido_em=quando_utc, enviado_em=quando_utc))
    db.commit()


# ---------------------------------------------------------------------------
# A variável FUSO_HORARIO
# ---------------------------------------------------------------------------

def test_o_padrao_e_america_sao_paulo():
    assert limite.FUSO_PADRAO == "America/Sao_Paulo" and limite.VARIAVEL_FUSO == "FUSO_HORARIO"
    assert limite.fuso_do_dia().key == "America/Sao_Paulo"


def test_um_fuso_valido_e_usado(monkeypatch):
    monkeypatch.setenv("FUSO_HORARIO", "America/New_York")

    assert limite.fuso_do_dia().key == "America/New_York"


@pytest.mark.parametrize("valor", ["Marte/Base_Alfa", "abc", "UTC+3", "../etc/passwd", "Brasil/Fantasma", "x" * 300])
def test_fuso_invalido_volta_ao_padrao_com_warning_so_com_o_nome(monkeypatch, caplog, valor):
    monkeypatch.setenv("FUSO_HORARIO", valor)
    caplog.set_level(logging.WARNING)

    assert limite.fuso_do_dia().key == "America/Sao_Paulo"
    assert limite.fuso_do_dia().key == "America/Sao_Paulo"

    avisos = [r.getMessage() for r in caplog.records if "FUSO_HORARIO" in r.getMessage()]
    assert len(avisos) == 1 and "inválida" in avisos[0]  # um único warning
    assert valor not in avisos[0]  # nunca o valor


def test_fuso_vazio_e_nao_configurado_sem_warning(monkeypatch, caplog):
    monkeypatch.setenv("FUSO_HORARIO", "  ")
    caplog.set_level(logging.WARNING)

    assert limite.fuso_do_dia().key == "America/Sao_Paulo" and "FUSO_HORARIO" not in caplog.text


def test_o_dia_usa_zoneinfo_e_nao_um_deslocamento_fixo(monkeypatch):
    # em Nova York o dia 8/3/2026 (início do horário de verão) tem 23 horas: um deslocamento fixo erraria
    monkeypatch.setenv("FUSO_HORARIO", "America/New_York")
    monkeypatch.setattr(limite, "_agora", lambda: datetime(2026, 3, 8, 12, 0, tzinfo=ZoneInfo("America/New_York")))

    assert limite.fim_do_dia_utc() - limite.inicio_do_dia_utc() == timedelta(hours=23)
    assert "timezone(timedelta" not in Path(limite.__file__).read_text(encoding="utf-8")


def test_inicio_e_fim_do_dia_em_brasilia_sao_03h_utc(monkeypatch):
    monkeypatch.setattr(limite, "_agora", lambda: datetime(2026, 11, 19, 15, 30, tzinfo=SP))

    assert limite.inicio_do_dia_utc() == _utc(2026, 11, 19, 3, 0)
    assert limite.fim_do_dia_utc() == _utc(2026, 11, 20, 3, 0)


# ---------------------------------------------------------------------------
# O dia corrido em Brasília (relógio falso)
# ---------------------------------------------------------------------------

def test_23h30_em_brasilia_conta_no_mesmo_dia_mesmo_sendo_02h30_utc_do_dia_seguinte(db, monkeypatch):
    _relogio(monkeypatch, _utc(2026, 11, 20, 2, 30))  # 23:30 de 19/11 em Brasília
    _enviada_em(db, CLIENTE, _utc(2026, 11, 19, 12, 0))  # 09:00 em Brasília: mesmo dia
    _enviada_em(db, CLIENTE, _utc(2026, 11, 20, 2, 0))  # 23:00 em Brasília: mesmo dia (já é 20/11 em UTC)
    _enviada_em(db, CLIENTE, _utc(2026, 11, 19, 2, 0))  # 23:00 de 18/11 em Brasília: dia anterior

    assert limite.respostas_do_contato_hoje(db, CLIENTE) == 2
    # o dia em UTC contaria só 1 (a das 02:00 de 20/11) e reiniciaria às 21h de Brasília: é o erro que o fuso evita
    assert limite.inicio_do_dia_utc() == _utc(2026, 11, 19, 3, 0)


def test_00h10_em_brasilia_e_um_novo_dia_e_o_contador_volta_a_zero(db, monkeypatch):
    _enviada_em(db, CLIENTE, _utc(2026, 11, 20, 2, 59))  # 23:59 de 19/11 em Brasília
    _relogio(monkeypatch, _utc(2026, 11, 20, 2, 59))
    assert limite.respostas_do_contato_hoje(db, CLIENTE) == 1

    _relogio(monkeypatch, _utc(2026, 11, 20, 3, 10))  # 00:10 de 20/11 em Brasília

    assert limite.respostas_do_contato_hoje(db, CLIENTE) == 0
    _enviada_em(db, CLIENTE, _utc(2026, 11, 20, 3, 5))  # 00:05: já é do novo dia
    assert limite.respostas_do_contato_hoje(db, CLIENTE) == 1


def test_a_instancia_tambem_conta_no_dia_de_brasilia(db, monkeypatch):
    _enviada_em(db, "5511900000001", _utc(2026, 11, 20, 2, 0))
    _enviada_em(db, "5511900000002", _utc(2026, 11, 20, 4, 0))  # 01:00 de 20/11: novo dia
    _relogio(monkeypatch, _utc(2026, 11, 20, 2, 30))

    assert limite.respostas_da_instancia_hoje(db) == 1
    _relogio(monkeypatch, _utc(2026, 11, 20, 5, 0))
    assert limite.respostas_da_instancia_hoje(db) == 1  # só a das 04:00 UTC


def test_nao_conta_resposta_de_amanha_nem_de_ontem(db, monkeypatch):
    _relogio(monkeypatch, _utc(2026, 11, 19, 15, 0))
    _enviada_em(db, CLIENTE, _utc(2026, 11, 19, 2, 59))  # 23:59 de 18/11
    _enviada_em(db, CLIENTE, _utc(2026, 11, 20, 3, 0))  # 00:00 de 20/11 (limite superior exclusivo)
    _enviada_em(db, CLIENTE, _utc(2026, 11, 19, 3, 0))  # 00:00 de 19/11 (limite inferior inclusivo)

    assert limite.respostas_do_contato_hoje(db, CLIENTE) == 1


# ---------------------------------------------------------------------------
# A marca de "primeira vez no dia" respeita o mesmo fuso
# ---------------------------------------------------------------------------

def _atendimento_do_limite(db, quando_utc):
    db.add(Atendimento(motivo=MOTIVO_LIMITE_DIARIO, contato=CLIENTE, pergunta=MOTIVO_LIMITE_DIARIO, escalado_para_humano=True,
                       canal="whatsapp", criado_em=quando_utc))
    db.commit()


def test_a_primeira_resposta_fixa_do_dia_respeita_o_mesmo_fuso(db, monkeypatch):
    _atendimento_do_limite(db, _utc(2026, 11, 20, 2, 0))  # a fixa foi dada às 23:00 de 19/11 em Brasília

    _relogio(monkeypatch, _utc(2026, 11, 20, 2, 30))  # 23:30 de 19/11: ainda o mesmo dia
    assert limite.ja_avisou_o_contato_hoje(db, CLIENTE, MOTIVO_LIMITE_DIARIO) is True

    _relogio(monkeypatch, _utc(2026, 11, 20, 3, 10))  # 00:10 de 20/11: novo dia, vale a "primeira vez" de novo
    assert limite.ja_avisou_o_contato_hoje(db, CLIENTE, MOTIVO_LIMITE_DIARIO) is False


def test_o_alerta_da_instancia_e_a_marca_do_pedido_de_pessoa_seguem_o_fuso(db, monkeypatch):
    _atendimento_do_limite(db, _utc(2026, 11, 20, 2, 0))
    db.add(MensagemConversa(contato=CLIENTE, role="assistant", conteudo=MENSAGEM_PEDIDO_DE_PESSOA, criado_em=_utc(2026, 11, 20, 2, 0)))
    db.commit()

    _relogio(monkeypatch, _utc(2026, 11, 20, 2, 30))
    assert limite.ja_alertou_a_instancia_hoje(db, MOTIVO_LIMITE_DIARIO) is True
    assert limite.ja_respondeu_pedido_de_pessoa_hoje(db, CLIENTE, MENSAGEM_PEDIDO_DE_PESSOA) is True

    _relogio(monkeypatch, _utc(2026, 11, 20, 3, 10))
    assert limite.ja_alertou_a_instancia_hoje(db, MOTIVO_LIMITE_DIARIO) is False
    assert limite.ja_respondeu_pedido_de_pessoa_hoje(db, CLIENTE, MENSAGEM_PEDIDO_DE_PESSOA) is False


def test_pelo_trabalhador_uma_unica_fixa_ate_a_meia_noite_de_brasilia_e_normal_depois(db, gemini, meta, monkeypatch):
    _com_limites(monkeypatch, contato=2)
    _relogio(monkeypatch, _utc(2026, 11, 20, 2, 0))  # 23:00 de 19/11 em Brasília
    gemini(roteiro=["r1", "r2", "bom dia"])
    _receber(db, CLIENTE, "um")
    _receber(db, CLIENTE, "dois")

    _relogio(monkeypatch, _utc(2026, 11, 20, 2, 40))  # 23:40: ainda o mesmo dia de Brasília
    _receber(db, CLIENTE, "tres")  # passou do limite: a fixa
    for a in db.query(Atendimento):  # o relógio do banco é o real: carimba o atendimento no tempo do relógio falso
        a.criado_em = _utc(2026, 11, 20, 2, 40)
    db.commit()
    _receber(db, CLIENTE, "quatro")  # depois, nada
    assert [t for _, t in meta] == ["r1", "r2", MENSAGEM_LIMITE_DIARIO]

    _relogio(monkeypatch, _utc(2026, 11, 20, 3, 10))  # 00:10 de 20/11: novo dia, tudo volta ao normal
    _receber(db, CLIENTE, "bom dia")
    assert meta[-1] == (CLIENTE, "bom dia")


def test_reinicio_no_meio_do_dia_nao_zera_a_contagem(db, monkeypatch):
    _relogio(monkeypatch, _utc(2026, 11, 19, 18, 0))  # 15:00 em Brasília
    _com_limites(monkeypatch, contato=3)
    for hora in (11, 13, 17):  # 08:00, 10:00 e 14:00 em Brasília
        _enviada_em(db, CLIENTE, _utc(2026, 11, 19, hora, 0))

    limite._ja_avisadas.clear()  # "reinício": memória zerada e sessão nova no mesmo banco
    nova = sessionmaker(bind=db.get_bind())()
    try:
        assert limite.respostas_do_contato_hoje(nova, CLIENTE) == 3
        assert limite.limite_excedido(nova, CLIENTE) == "contato"
    finally:
        nova.close()


def test_com_outro_fuso_configurado_o_dia_muda(db, monkeypatch):
    monkeypatch.setenv("FUSO_HORARIO", "UTC")
    _relogio(monkeypatch, _utc(2026, 11, 20, 2, 30))
    _enviada_em(db, CLIENTE, _utc(2026, 11, 19, 12, 0))  # em UTC é o dia anterior
    _enviada_em(db, CLIENTE, _utc(2026, 11, 20, 2, 0))

    assert limite.respostas_do_contato_hoje(db, CLIENTE) == 1


# ---------------------------------------------------------------------------
# conferir_cliente, exemplos, requirements e README
# ---------------------------------------------------------------------------

def _avisos(pasta):
    return [a for a in cc.conferir(pasta)["avisos"] if a.startswith("FUSO_HORARIO")]


def test_conferir_cliente_avisa_fuso_invalido_sem_mostrar_o_valor(cliente):
    _preencher(cliente, FUSO_HORARIO="Marte/Base_Alfa")

    avisos = _avisos(cliente)

    assert len(avisos) == 1 and "inválida" in avisos[0] and "America/Sao_Paulo" in avisos[0] and "Marte" not in avisos[0]


@pytest.mark.parametrize("valor", ["America/Sao_Paulo", "UTC", "America/Manaus"])
def test_conferir_cliente_nao_avisa_com_fuso_valido(cliente, valor):
    _preencher(cliente, FUSO_HORARIO=valor)

    assert _avisos(cliente) == []


def test_conferir_cliente_nao_avisa_sem_a_variavel(cliente):
    assert _avisos(cliente) == []


def test_os_tres_env_example_trazem_o_fuso_com_o_padrao():
    from tests.test_env_examples import ARQUIVO_RAIZ, COMPLETO, TEMPLATE, _linhas

    for arquivo in (ARQUIVO_RAIZ, COMPLETO, TEMPLATE):
        assert _linhas(arquivo).count("FUSO_HORARIO=America/Sao_Paulo") == 1


def test_o_requirements_declara_o_tzdata_na_versao_da_venv():
    import tzdata

    raiz = Path(__file__).resolve().parents[1]
    linhas = (raiz / "requirements.txt").read_text(encoding="utf-8").splitlines()

    assert f"tzdata=={tzdata.__version__}" in linhas
    assert ZoneInfo("America/Sao_Paulo")  # a base de fusos funciona


def test_o_readme_documenta_o_fuso_do_dia():
    raiz = Path(__file__).resolve().parents[1]
    readme = " ".join((raiz / "README.md").read_text(encoding="utf-8").split())

    for trecho in ("`FUSO_HORARIO`", "`America/Sao_Paulo`", "21h em Brasília", "`zoneinfo`", "nunca um deslocamento fixo",
                   "continuam em UTC", "`tzdata`", "marca de \"primeira vez no dia\""):
        assert trecho in readme, trecho
