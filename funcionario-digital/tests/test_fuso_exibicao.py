"""
FUSO_HORARIO nas exibições de data e hora e nos agrupamentos por dia (src/core/fuso.py): os horários no banco continuam em
UTC; a conversão acontece só ao mostrar e ao agrupar por dia. As janelas de N dias continuam rolantes. Relógio falso em
src.core.fuso.agora (a função única que dá o "agora" do fuso).
"""

import html
import importlib
import logging
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import src.core.fuso as fuso
import src.core.limite_diario as limite
import src.tools.finance as finance
from src.db.models import Atendimento, Base, Contato, Despesa, Receita
from src.tools.ficha_contato import bloco_da_ficha
from tests.test_auth import (
    APP_SECRET_TESTE, CHAVE_SESSAO_TESTE, NOME_COOKIE_SESSAO, TOKEN_VERIFICACAO_TESTE, _cookie_de_sessao,
)

SP = ZoneInfo("America/Sao_Paulo")
CLIENTE = "5511987654321"


def _utc(*args) -> datetime:
    return datetime(*args)  # naive, em UTC (como o banco devolve)


def _relogio(monkeypatch, instante_utc: datetime) -> None:
    """Relógio falso do fuso: o 'agora' do painel, do gráfico e do teto diário; e o 'agora' UTC das janelas rolantes."""
    aware = instante_utc.replace(tzinfo=timezone.utc)
    monkeypatch.setattr(fuso, "agora", lambda: aware.astimezone(fuso.fuso_do_dia()))
    monkeypatch.setattr(finance, "func_agora", lambda: aware)


@pytest.fixture(autouse=True)
def _ambiente(monkeypatch):
    monkeypatch.delenv(fuso.VARIAVEL_FUSO, raising=False)
    fuso._ja_avisadas.clear()


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    sessao = sessionmaker(bind=engine)()
    yield sessao
    sessao.close()


@pytest.fixture
def painel(monkeypatch, db):
    """abrir() -> o HTML do painel (com o banco de teste); o chamador semeia o banco antes."""
    monkeypatch.setenv("SESSION_SECRET_KEY", CHAVE_SESSAO_TESTE)
    monkeypatch.setenv("WHATSAPP_VERIFY_TOKEN", TOKEN_VERIFICACAO_TESTE)
    monkeypatch.setenv("WHATSAPP_APP_SECRET", APP_SECRET_TESTE)
    monkeypatch.setenv("LLM_MOCK", "true")
    import src.api.main as main_module
    from src.db.connection import get_db

    main_module = importlib.reload(main_module)

    def _get_db_teste():
        yield db

    main_module.app.dependency_overrides[get_db] = _get_db_teste
    try:
        with TestClient(main_module.app) as client:
            client.cookies.set(NOME_COOKIE_SESSAO, _cookie_de_sessao(CHAVE_SESSAO_TESTE, {"autenticado": True}))

            def abrir() -> str:
                resposta = client.get("/dashboard")
                assert resposta.status_code == 200
                return resposta.text

            abrir.client = client
            yield abrir
    finally:
        main_module.app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# A função única de conversão
# ---------------------------------------------------------------------------

def test_a_conversao_fica_em_um_so_lugar_e_o_teto_diario_a_reaproveita():
    assert limite.fuso_do_dia is fuso.fuso_do_dia and limite.FUSO_PADRAO == fuso.FUSO_PADRAO
    assert limite._ja_avisadas is fuso._ja_avisadas  # o mesmo controle de avisos


def test_utc_sem_fuso_e_com_fuso_viram_o_horario_de_brasilia():
    assert fuso.para_o_fuso(_utc(2026, 11, 19, 16, 0)).strftime("%H:%M") == "13:00"
    com_fuso = datetime(2026, 11, 19, 16, 0, tzinfo=timezone.utc)
    assert fuso.para_o_fuso(com_fuso).strftime("%H:%M") == "13:00"
    assert fuso.para_o_fuso(datetime(2026, 11, 19, 10, 0, tzinfo=timezone(timedelta(hours=-5)))).strftime("%H:%M") == "12:00"
    assert fuso.para_o_fuso(None) is None and fuso.formatar(None) == "—" and fuso.dia_local(None) is None


def test_a_mudanca_de_dia_vem_do_fuso_e_nao_do_utc():
    assert fuso.formatar(_utc(2026, 11, 20, 2, 30)) == "19/11 23:30"  # 02:30 UTC do dia 20 ainda é 19 em Brasília
    assert fuso.dia_local(_utc(2026, 11, 20, 2, 59)) == date(2026, 11, 19)
    assert fuso.dia_local(_utc(2026, 11, 20, 3, 0)) == date(2026, 11, 20)  # meia-noite de Brasília
    assert fuso.formatar(_utc(2026, 11, 19, 12, 5), "%d/%m/%Y") == "19/11/2026"


def test_a_meia_noite_utc_do_dia_local():
    assert fuso.meia_noite_utc(date(2026, 11, 20)) == _utc(2026, 11, 20, 3, 0)


def test_com_outro_fuso_configurado_a_conversao_muda(monkeypatch):
    monkeypatch.setenv("FUSO_HORARIO", "America/Manaus")

    assert fuso.formatar(_utc(2026, 11, 19, 16, 0)) == "19/11 12:00"


def test_fuso_invalido_volta_ao_padrao_com_warning_so_com_o_nome(monkeypatch, caplog):
    monkeypatch.setenv("FUSO_HORARIO", "Marte/Base_Alfa")
    caplog.set_level(logging.WARNING)

    assert fuso.formatar(_utc(2026, 11, 19, 16, 0)) == "19/11 13:00"  # voltou ao padrão
    assert fuso.rotulo_do_fuso() == "horário de Brasília"

    avisos = [r.getMessage() for r in caplog.records if "FUSO_HORARIO" in r.getMessage()]
    assert len(avisos) == 1 and "Marte" not in avisos[0]


@pytest.mark.parametrize("valor, rotulo", [("", "horário de Brasília"), ("America/Sao_Paulo", "horário de Brasília"),
                                           ("America/Manaus", "America/Manaus"), ("UTC", "UTC")])
def test_o_rotulo_e_legivel_para_brasilia_e_o_nome_do_fuso_nos_demais(monkeypatch, valor, rotulo):
    monkeypatch.setenv("FUSO_HORARIO", valor)

    assert fuso.rotulo_do_fuso() == rotulo


def test_o_codigo_usa_zoneinfo_e_nunca_um_deslocamento_fixo():
    codigo = "\n".join(p.read_text(encoding="utf-8") for p in (Path(fuso.__file__), Path(finance.__file__)))

    assert "timezone(timedelta" not in codigo and "ZoneInfo" in Path(fuso.__file__).read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Fluxo de caixa: agrupamento por dia local
# ---------------------------------------------------------------------------

def _receita(db, valor, quando_utc):
    db.add(Receita(descricao_original="venda", categoria="Outros", valor=valor, data_receita=quando_utc))
    db.commit()


def _despesa(db, valor, quando_utc):
    db.add(Despesa(descricao_original="conta", categoria="Outros", valor=valor, data_despesa=quando_utc))
    db.commit()


def _por_dia(fluxo):
    return {d["dia"]: (d["entrada"], d["saida"], d["saldo"]) for d in fluxo}


def test_um_lancamento_as_23h30_de_brasilia_aparece_no_dia_correto_no_grafico(db, monkeypatch):
    _relogio(monkeypatch, _utc(2026, 11, 20, 2, 50))  # 23:50 de 19/11 em Brasília (02:50 UTC de 20/11)
    _receita(db, 500.0, _utc(2026, 11, 20, 2, 30))  # 23:30 de 19/11 em Brasília
    _despesa(db, 120.0, _utc(2026, 11, 19, 15, 0))  # 12:00 de 19/11

    fluxo = finance.gerar_fluxo_caixa_diario(db, dias=3)

    assert [d["dia"] for d in fluxo] == ["17/11", "18/11", "19/11"]  # o último dia é "hoje" em Brasília
    assert _por_dia(fluxo)["19/11"] == (500.0, 120.0, 380.0)  # o das 23:30 é de 19/11 (em UTC cairia no dia 20)
    assert _por_dia(fluxo)["17/11"] == (0.0, 0.0, 0.0)


def test_depois_da_meia_noite_de_brasilia_o_lancamento_e_do_novo_dia(db, monkeypatch):
    _receita(db, 500.0, _utc(2026, 11, 20, 2, 30))  # 23:30 de 19/11
    _receita(db, 70.0, _utc(2026, 11, 20, 3, 10))  # 00:10 de 20/11
    _relogio(monkeypatch, _utc(2026, 11, 20, 3, 20))  # 00:20 de 20/11: o dia mudou

    fluxo = finance.gerar_fluxo_caixa_diario(db, dias=2)

    assert [d["dia"] for d in fluxo] == ["19/11", "20/11"]
    assert _por_dia(fluxo) == {"19/11": (500.0, 0.0, 500.0), "20/11": (70.0, 0.0, 70.0)}


def test_o_lancamento_de_antes_do_primeiro_dia_local_fica_de_fora(db, monkeypatch):
    _relogio(monkeypatch, _utc(2026, 11, 19, 15, 0))
    _receita(db, 10.0, _utc(2026, 11, 19, 2, 59))  # 23:59 de 18/11: antes do primeiro dia de uma janela de 1 dia
    _receita(db, 20.0, _utc(2026, 11, 19, 3, 0))  # 00:00 de 19/11: dentro

    assert _por_dia(finance.gerar_fluxo_caixa_diario(db, dias=1)) == {"19/11": (20.0, 0.0, 20.0)}


def test_lancamento_de_amanha_ou_sem_data_nao_derruba_o_grafico(db, monkeypatch):
    _relogio(monkeypatch, _utc(2026, 11, 19, 15, 0))
    _receita(db, 5.0, _utc(2026, 11, 25, 12, 0))  # no futuro: sem dia no gráfico
    db.add(Receita(descricao_original="sem data", categoria="Outros", valor=9.0, data_receita=None))
    db.commit()

    assert all(d["entrada"] == 0.0 for d in finance.gerar_fluxo_caixa_diario(db, dias=2))


def test_o_relatorio_semanal_continua_rolante_e_inclui_o_lancamento_das_23h30(db, monkeypatch):
    _relogio(monkeypatch, _utc(2026, 11, 20, 2, 50))
    _receita(db, 500.0, _utc(2026, 11, 20, 2, 30))
    _receita(db, 40.0, _utc(2026, 11, 12, 2, 0))  # fora da janela rolante de 7 dias (8 dias antes)

    relatorio = finance.gerar_relatorio_semanal(db)

    assert relatorio["total_receitas"] == 500.0 and relatorio["periodo"] == "últimos 7 dias"


def test_a_janela_rolante_nao_depende_do_fuso(db, monkeypatch):
    _relogio(monkeypatch, _utc(2026, 11, 20, 2, 50))
    _receita(db, 1.0, _utc(2026, 11, 13, 2, 49))  # um minuto antes do início da janela rolante (7 dias antes de 02:50): fora
    _receita(db, 2.0, _utc(2026, 11, 13, 2, 51))  # um minuto depois do início da janela rolante: dentro
    antes = finance.gerar_relatorio_semanal(db)["total_receitas"]
    monkeypatch.setenv("FUSO_HORARIO", "Pacific/Kiritimati")  # UTC+14

    assert finance.gerar_relatorio_semanal(db)["total_receitas"] == antes == 2.0


# ---------------------------------------------------------------------------
# Painel: exibições, rótulos e escape
# ---------------------------------------------------------------------------

def test_um_atendimento_criado_as_13h_de_brasilia_e_mostrado_como_13h(db, painel, monkeypatch):
    agora_utc = datetime.now(timezone.utc).replace(tzinfo=None)
    criado = agora_utc.replace(hour=16, minute=0, second=0, microsecond=0)  # 16:00 UTC = 13:00 em Brasília
    db.add(Atendimento(canal="whatsapp", pergunta="duvida", motivo="reclamação", escalado_para_humano=True, criado_em=criado))
    db.commit()

    pagina = painel()

    assert f"{criado.strftime('%d/%m')} 13:00" in pagina  # não 16:00
    assert f"{criado.strftime('%d/%m')} 16:00" not in pagina


def test_a_data_do_atendimento_muda_de_dia_pelo_fuso(db, painel):
    criado = datetime.now(timezone.utc).replace(tzinfo=None).replace(hour=2, minute=30, second=0, microsecond=0)
    db.add(Atendimento(canal="whatsapp", pergunta="duvida", motivo="reclamação", escalado_para_humano=True, criado_em=criado))
    db.commit()

    pagina = painel()

    esperado = (criado - timedelta(hours=3)).strftime("%d/%m 23:30")  # 02:30 UTC é 23:30 do dia anterior em Brasília
    assert esperado in pagina


def test_o_ultimo_contato_da_ficha_aparece_no_fuso(db, painel):
    agora = datetime.now(timezone.utc).replace(tzinfo=None)
    contato = agora.replace(hour=16, minute=5, second=0, microsecond=0)
    db.add(Contato(contato=CLIENTE, nome="Carlos", assunto="horario", situacao="sem_pendencia", conversas=1,
                   primeiro_contato_em=contato, ultimo_contato_em=contato))
    db.commit()

    assert f"{contato.strftime('%d/%m')} 13:05" in painel()


def _sem_token(pagina: str) -> str:
    """A página sem o valor do token CSRF (aleatório: pode conter 'UTC' ou outro texto por acaso)."""
    import re

    return re.sub(r'(name="csrf_token" value=")[^"]*', r"\1", pagina)


def test_o_painel_deixa_de_dizer_utc_e_indica_o_fuso(db, painel, monkeypatch):
    _relogio(monkeypatch, _utc(2026, 11, 19, 16, 30))

    pagina = _sem_token(painel())

    assert "19/11/2026 às 13:30 (horário de Brasília)" in pagina
    assert "UTC" not in pagina
    assert "Data/Hora (horário de Brasília)" in pagina


def test_em_outro_fuso_o_painel_mostra_o_nome_do_fuso(db, painel, monkeypatch):
    monkeypatch.setenv("FUSO_HORARIO", "America/Manaus")
    _relogio(monkeypatch, _utc(2026, 11, 19, 16, 30))

    pagina = _sem_token(painel())

    assert "19/11/2026 às 12:30 (America/Manaus)" in pagina and "Brasília" not in pagina and "UTC" not in pagina


def test_fuso_invalido_no_painel_volta_ao_padrao(db, painel, monkeypatch):
    monkeypatch.setenv("FUSO_HORARIO", "Marte/Base_Alfa")
    _relogio(monkeypatch, _utc(2026, 11, 19, 16, 30))

    pagina = painel()

    assert "19/11/2026 às 13:30 (horário de Brasília)" in pagina and "Marte" not in pagina


def test_o_rotulo_do_fuso_e_escapado_no_html(db, painel, monkeypatch):
    monkeypatch.setattr(fuso, "rotulo_do_fuso", lambda: "<script>alert(1)</script>")

    pagina = painel()

    assert html.escape("<script>alert(1)</script>") in pagina and "<script>alert(1)" not in pagina


def test_o_grafico_do_painel_usa_os_dias_de_brasilia(db, painel, monkeypatch):
    _relogio(monkeypatch, _utc(2026, 11, 20, 2, 50))  # 23:50 de 19/11 em Brasília
    _receita(db, 500.0, _utc(2026, 11, 20, 2, 30))

    pagina = painel()

    assert "19/11 - Lucro: R$ 500.00" in pagina  # o ponto do gráfico é do dia 19, não do 20
    assert "20/11 - Lucro" not in pagina


def test_o_painel_nao_escreve_texto_de_cliente_no_log(db, painel, caplog):
    caplog.set_level(logging.DEBUG)
    db.add(Atendimento(canal="whatsapp", pergunta="Texto Reservado do cliente", motivo="reclamação", escalado_para_humano=True))
    db.add(Receita(descricao_original="Descricao Reservada", categoria="Outros", valor=1.0, data_receita=datetime.now(timezone.utc)))
    db.commit()

    painel()

    assert "Reservad" not in caplog.text


# ---------------------------------------------------------------------------
# Lançamento manual e ficha
# ---------------------------------------------------------------------------

def test_o_lancamento_manual_nao_aceita_data_e_grava_o_instante_em_utc(db, painel):
    pagina = painel()
    assert 'name="data' not in pagina and 'type="date"' not in pagina  # o formulário não tem campo de data
    token = painel.client.get("/dashboard").text.split('name="csrf_token" value="')[1].split('"')[0]
    antes = datetime.now(timezone.utc).replace(tzinfo=None)

    resposta = painel.client.post("/financeiro/lancamento-manual", follow_redirects=False,
                                  data={"csrf_token": token, "tipo": "entrada", "valor": "50", "categoria": "Outros", "descricao": "balcão"})

    assert resposta.status_code == 303
    gravado = db.query(Receita).one().data_receita
    assert abs((gravado - antes).total_seconds()) < 60  # UTC "agora", como sempre: o fuso não entra na gravação


def test_a_data_da_ficha_no_prompt_do_modelo_segue_o_fuso(db):
    db.add(Contato(contato=CLIENTE, nome="Carlos", assunto="horario", situacao="sem_pendencia", conversas=1,
                   primeiro_contato_em=_utc(2026, 11, 20, 2, 30), ultimo_contato_em=_utc(2026, 11, 20, 2, 30)))
    db.commit()

    bloco = bloco_da_ficha(db, CLIENTE)

    assert "ultimo_contato: 19/11/2026" in bloco  # 02:30 UTC de 20/11 é 19/11 em Brasília


def test_um_token_csrf_com_utc_dentro_nao_quebra_a_conferencia_do_rotulo(db, painel, monkeypatch):
    # o token CSRF é aleatório e vai na página: este teste prova o risco (o texto "UTC" aparece só pelo token) e a defesa
    monkeypatch.setattr("src.api.dashboard.secrets.token_urlsafe", lambda n: "aaUTCbbBrasília")
    _relogio(monkeypatch, _utc(2026, 11, 19, 16, 30))

    pagina = painel()

    assert "UTC" in pagina and "Brasília" in pagina  # só pelo token: a conferência ingênua da página inteira falharia
    limpa = _sem_token(pagina)
    assert "UTC" not in limpa and "19/11/2026 às 13:30 (horário de Brasília)" in limpa


def test_a_data_da_ficha_segue_o_fuso_configurado_mesmo_quando_o_dia_em_utc_e_outro(db, monkeypatch):
    # com um fuso à frente do UTC o dia local de "6 dias atrás" difere do dia em UTC: a ficha escreve o dia LOCAL
    monkeypatch.setenv("FUSO_HORARIO", "Pacific/Kiritimati")  # UTC+14
    ultimo = datetime(2026, 11, 20, 16, 0)  # 16:00 UTC de 20/11 = 06:00 de 21/11 em Kiritimati
    db.add(Contato(contato=CLIENTE, nome="Carlos", assunto="horario", situacao="sem_pendencia", conversas=1,
                   primeiro_contato_em=ultimo, ultimo_contato_em=ultimo))
    db.commit()

    assert "ultimo_contato: 21/11/2026" in bloco_da_ficha(db, CLIENTE)
