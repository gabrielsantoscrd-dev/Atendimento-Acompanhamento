"""
Alertas ao dono (notifications.py): uma função interna única, texto fixo sem dados de cliente,
texto livre com a janela aberta e template com ela fechada, falhas só no log, e sem Evolution/requests.
"""

import ast
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import src.tools.escalate as escalar
import src.tools.notifications as notificacoes
from src.db.models import Atendimento, Base, MensagemConversa
from src.integrations.whatsapp_cloud_client import WhatsAppAPIError

RAIZ = Path(__file__).resolve().parents[1]
DONO_FORMATADO = "+55 (11) 90000-1111"
DONO = "5511900001111"
CLIENTE = "5511987654321"
DADOS_DE_CLIENTE = ["Maria", "123.456.789-09", CLIENTE, "11987654321", "preço da consulta", "dor no peito"]


class Cloud:
    """Dublê do whatsapp_cloud_client: registra os envios e falha conforme o roteiro."""

    def __init__(self):
        self.textos: list[tuple[str, str]] = []
        self.templates: list[tuple[str, str, str, list[str]]] = []
        self.falha: Exception | None = None

    def enviar_texto(self, para, texto):
        if self.falha:
            raise self.falha
        self.textos.append((para, texto))
        return "wamid.ALERTA"

    def enviar_template(self, para, nome, idioma, parametros_corpo=None):
        if self.falha:
            raise self.falha
        self.templates.append((para, nome, idioma, parametros_corpo))
        return "wamid.ALERTA"


@pytest.fixture
def cloud(monkeypatch):
    falso = Cloud()
    monkeypatch.setattr(notificacoes.cloud, "enviar_texto", falso.enviar_texto)
    monkeypatch.setattr(notificacoes.cloud, "enviar_template", falso.enviar_template)
    return falso


@pytest.fixture
def banco(monkeypatch, tmp_path):
    from src.db import connection

    engine = create_engine(f"sqlite:///{(tmp_path / 'alertas.db').as_posix()}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    fabrica = sessionmaker(bind=engine, autoflush=False)
    monkeypatch.setattr(connection, "SessionLocal", fabrica)
    monkeypatch.setattr("src.tools.conversation_history._redis_client", None)
    yield fabrica
    engine.dispose()


@pytest.fixture
def dono(monkeypatch):
    monkeypatch.setenv("OWNER_WHATSAPP_NUMBER", DONO_FORMATADO)
    monkeypatch.setenv("WHATSAPP_TEMPLATE_ALERTA_DONO", "alerta_dono")
    monkeypatch.delenv("WHATSAPP_TEMPLATE_IDIOMA", raising=False)


def _dono_escreveu(banco, quando: datetime):
    db = banco()
    db.add(MensagemConversa(contato=DONO, role="user", conteudo="oi", criado_em=quando))
    db.commit()
    db.close()


def _alerta(motivo: str) -> str:
    return f"Alerta do Funcionário Digital: {motivo}. Abra o painel para ver os detalhes."


ALERTAS = [
    (lambda: notificacoes.notificar_escalonamento("Meu CPF 123.456.789-09, sou a Maria", CLIENTE),
     "um atendimento aguarda uma pessoa"),
    (lambda: notificacoes.notificar_falha_sistema("erro com Maria 5511987654321"),
     "houve uma falha no atendimento automático"),
    (lambda: notificacoes.notificar_mensagens_com_erro(), "há mensagens que não foram respondidas"),
]


# ---- Janela aberta: texto livre; fechada: template ----

@pytest.mark.parametrize("disparar, motivo", ALERTAS, ids=["escalonamento", "falha", "mensagens_com_erro"])
def test_janela_aberta_envia_texto_livre_com_o_texto_padrao(banco, cloud, dono, disparar, motivo):
    _dono_escreveu(banco, datetime.now(timezone.utc) - timedelta(hours=2))

    disparar()

    assert cloud.textos == [(DONO, _alerta(motivo))]  # só dígitos no número
    assert cloud.templates == []


@pytest.mark.parametrize("disparar, motivo", ALERTAS, ids=["escalonamento", "falha", "mensagens_com_erro"])
def test_janela_fechada_envia_template_com_o_motivo_como_unico_parametro(banco, cloud, dono, disparar, motivo):
    _dono_escreveu(banco, datetime.now(timezone.utc) - timedelta(hours=25))

    disparar()

    assert cloud.templates == [(DONO, "alerta_dono", "pt_BR", [motivo])]
    assert cloud.textos == []


def test_sem_mensagem_do_dono_a_janela_esta_fechada_e_o_idioma_e_configuravel(banco, cloud, dono, monkeypatch):
    monkeypatch.setenv("WHATSAPP_TEMPLATE_IDIOMA", "en_US")

    notificacoes.notificar_escalonamento()

    assert cloud.templates == [(DONO, "alerta_dono", "en_US", ["um atendimento aguarda uma pessoa"])]


def test_o_conteudo_enviado_nunca_traz_dados_de_cliente(banco, cloud, dono):
    notificacoes.notificar_escalonamento("Meu CPF 123.456.789-09, sou a Maria, dor no peito", CLIENTE)
    notificacoes.notificar_falha_sistema("Traceback com Maria e 5511987654321 e preço da consulta")
    _dono_escreveu(banco, datetime.now(timezone.utc))
    notificacoes._ultimo_envio_por_motivo.clear()  # o mesmo motivo repetido em 10 min seria descartado
    notificacoes.notificar_escalonamento("Maria 123.456.789-09", CLIENTE)

    enviados = [t for _, t in cloud.textos] + [str(p) for *_, p in cloud.templates]
    assert len(enviados) == 3
    for conteudo in enviados:
        for dado in DADOS_DE_CLIENTE:
            assert dado not in conteudo, f"{dado!r} apareceu no alerta"
    assert all(t.startswith("Alerta do Funcionário Digital: ") for _, t in cloud.textos)


# ---- Variáveis ausentes: ERROR só com os nomes, sem exceção ----

def test_sem_owner_whatsapp_number_registra_error_com_o_nome_e_nao_envia(banco, cloud, monkeypatch, caplog):
    monkeypatch.delenv("OWNER_WHATSAPP_NUMBER", raising=False)

    with caplog.at_level(logging.DEBUG):
        notificacoes.notificar_escalonamento("texto", CLIENTE)  # não levanta

    erros = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert len(erros) == 1 and "OWNER_WHATSAPP_NUMBER" in erros[0]
    assert cloud.textos == [] and cloud.templates == []
    assert CLIENTE not in caplog.text and "texto" not in erros[0].replace("variável", "")


def test_janela_fechada_sem_template_registra_error_com_o_nome_e_nao_envia(banco, cloud, dono, monkeypatch, caplog):
    monkeypatch.delenv("WHATSAPP_TEMPLATE_ALERTA_DONO")

    with caplog.at_level(logging.DEBUG):
        notificacoes.notificar_falha_sistema()  # não levanta

    erros = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert len(erros) == 1 and "WHATSAPP_TEMPLATE_ALERTA_DONO" in erros[0]
    assert DONO not in caplog.text and cloud.textos == [] and cloud.templates == []


def test_janela_aberta_funciona_mesmo_sem_template(banco, cloud, dono, monkeypatch):
    monkeypatch.delenv("WHATSAPP_TEMPLATE_ALERTA_DONO")
    _dono_escreveu(banco, datetime.now(timezone.utc))

    notificacoes.notificar_mensagens_com_erro()

    assert len(cloud.textos) == 1


# ---- Falha de envio nunca propaga ----

@pytest.mark.parametrize("janela_aberta", [True, False], ids=["texto", "template"])
def test_falha_de_envio_registra_so_tipo_e_codigo_e_nao_propaga(banco, cloud, dono, caplog, janela_aberta):
    if janela_aberta:
        _dono_escreveu(banco, datetime.now(timezone.utc))
    cloud.falha = WhatsAppAPIError(400, 131030, "OAuthException")

    with caplog.at_level(logging.DEBUG):
        resultado = notificacoes.notificar_escalonamento("Maria 123.456.789-09", CLIENTE)

    assert resultado is None
    erro = " ".join(r.getMessage() for r in caplog.records if r.levelno == logging.ERROR)
    assert "WhatsAppAPIError" in erro and "131030" in erro
    for proibido in (DONO, DONO_FORMATADO, "Maria", "123.456.789-09", CLIENTE, "Alerta do Funcionário"):
        assert proibido not in caplog.text


def test_excecao_qualquer_nunca_propaga_e_o_log_nao_traz_a_mensagem(banco, cloud, dono, caplog):
    cloud.falha = RuntimeError(f"falha ao enviar para {DONO} com a Maria")

    with caplog.at_level(logging.DEBUG):
        notificacoes.notificar_falha_sistema()

    assert "RuntimeError" in caplog.text
    assert DONO not in caplog.text and "Maria" not in caplog.text and "código do Graph" not in caplog.text


# ---- escalate.py ----

def test_escalar_para_humano_registra_o_atendimento_e_dispara_o_alerta_unificado(monkeypatch):
    chamadas = []
    monkeypatch.setattr(escalar, "notificar_escalonamento", lambda *a, **k: chamadas.append((a, k)))
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()

    resultado = escalar.escalar_para_humano(db, {"motivo": "reclamação", "pergunta_original": "Pergunta da Maria"})

    assert resultado["status"] == "escalado" and resultado["atendimento_id"]
    atendimento = db.query(Atendimento).one()
    assert atendimento.escalado_para_humano is True and atendimento.pergunta == "Pergunta da Maria"  # registro inalterado
    assert chamadas == [((), {"contato": None})]  # o alerta só recebe o contato (chave da deduplicação), nunca texto
    db.close()


def test_escalate_nao_usa_mais_requests_nem_whatsapp_gestor():
    codigo = (RAIZ / "src" / "tools" / "escalate.py").read_text(encoding="utf-8")
    assert "requests" not in codigo and "WHATSAPP_GESTOR" not in codigo and "print(" not in codigo
    assert not hasattr(escalar, "_notificar_gestor")


@pytest.mark.parametrize("caminho", [
    RAIZ.parent / ".env.example", RAIZ / ".env.example", RAIZ / "clientes" / "_template" / ".env.example",
])
def test_whatsapp_gestor_saiu_dos_env_examples(caminho):
    assert "WHATSAPP_GESTOR" not in caminho.read_text(encoding="utf-8")


# ---- Nada em src/ importa evolution_client nem requests ----

def test_evolution_client_foi_removido():
    assert not (RAIZ / "src" / "integrations" / "evolution_client.py").exists()


def test_nenhum_modulo_de_src_importa_evolution_client_nem_requests():
    proibidos = {"evolution_client", "requests"}
    encontrados = []
    for arquivo in (RAIZ / "src").rglob("*.py"):
        for no in ast.walk(ast.parse(arquivo.read_text(encoding="utf-8"))):
            nomes = []
            if isinstance(no, ast.Import):
                nomes = [a.name for a in no.names]
            elif isinstance(no, ast.ImportFrom):
                nomes = [no.module or ""] + [a.name for a in no.names]
            for nome in nomes:
                if any(parte in proibidos for parte in nome.split(".")):
                    encontrados.append(f"{arquivo.relative_to(RAIZ)}: {nome}")
    assert encontrados == []


# ---- .env.example e novo_cliente.py ----

NOVAS_VARIAVEIS = {
    "WHATSAPP_TEMPLATE_ALERTA_DONO=": "",
    "WHATSAPP_TEMPLATE_IDIOMA=pt_BR": "",
    "WHATSAPP_TEMPLATE_FOLLOW_UP=": "",
    "FOLLOW_UP_ATIVO=false": "",
    "WHATSAPP_RETENCAO_ERRO_DIAS=7": "",
    "WHATSAPP_RETENCAO_CONCLUIDOS_DIAS=14": "",
}


@pytest.mark.parametrize("caminho", [
    RAIZ.parent / ".env.example", RAIZ / ".env.example", RAIZ / "clientes" / "_template" / ".env.example",
])
def test_env_examples_documentam_as_variaveis_novas_com_comentario(caminho):
    linhas = caminho.read_text(encoding="utf-8").splitlines()

    for variavel in NOVAS_VARIAVEIS:
        assert linhas.count(variavel) == 1, variavel
        assert linhas[linhas.index(variavel) - 1].startswith("#"), f"{variavel} sem comentário"
    retencao = " ".join(linhas[linhas.index("WHATSAPP_RETENCAO_CONCLUIDOS_DIAS=14") - 2:linhas.index("WHATSAPP_RETENCAO_CONCLUIDOS_DIAS=14")])
    assert "Mínimo 8" in retencao and "7 dias" in retencao


def test_novo_cliente_copia_as_variaveis_novas_sem_duplicar(monkeypatch, tmp_path):
    from tests.test_env_examples import _criar_cliente

    conteudo = _criar_cliente(monkeypatch, tmp_path, "Cliente Alertas")

    for variavel in NOVAS_VARIAVEIS:
        assert conteudo.splitlines().count(variavel) == 1, variavel


# ---- Janela do dono: as duas variantes do número (com e sem o nono dígito) ----

@pytest.mark.parametrize("configurado, gravado", [
    ("5511987654321", "551187654321"),   # configurado COM o nono dígito, mensagem recebida SEM
    ("551187654321", "5511987654321"),   # configurado SEM, mensagem recebida COM
    ("+55 (11) 98765-4321", "5511987654321"),
])
def test_janela_do_dono_acha_mensagens_das_duas_variantes_do_numero(banco, cloud, monkeypatch, configurado, gravado):
    monkeypatch.setenv("OWNER_WHATSAPP_NUMBER", configurado)
    monkeypatch.setenv("WHATSAPP_TEMPLATE_ALERTA_DONO", "alerta_dono")
    db = banco()
    db.add(MensagemConversa(contato=gravado, role="user", conteudo="oi", criado_em=datetime.now(timezone.utc)))
    db.commit()
    db.close()

    notificacoes.notificar_escalonamento()

    assert len(cloud.textos) == 1 and cloud.templates == []  # janela aberta: texto livre


def test_janela_do_dono_nao_confunde_com_outro_numero(banco, cloud, monkeypatch):
    monkeypatch.setenv("OWNER_WHATSAPP_NUMBER", "5511987654321")
    monkeypatch.setenv("WHATSAPP_TEMPLATE_ALERTA_DONO", "alerta_dono")
    db = banco()
    db.add(MensagemConversa(contato="5511987654322", role="user", conteudo="oi", criado_em=datetime.now(timezone.utc)))
    db.commit()
    db.close()

    notificacoes.notificar_escalonamento()

    assert cloud.textos == [] and len(cloud.templates) == 1  # outra pessoa não abre a janela do dono


# ---- Alertas idênticos em 10 minutos ----

def test_dois_alertas_iguais_em_10_minutos_geram_um_envio(banco, cloud, dono, monkeypatch, caplog):
    relogio = {"agora": 100.0}
    monkeypatch.setattr(notificacoes, "monotonic", lambda: relogio["agora"])

    with caplog.at_level(logging.INFO):
        notificacoes.notificar_escalonamento()
        relogio["agora"] += 9 * 60 + 59
        notificacoes.notificar_escalonamento()  # descartado
        relogio["agora"] += 2
        notificacoes.notificar_escalonamento()  # passaram mais de 10 minutos desde o primeiro

    assert len(cloud.templates) == 2
    descartes = [r.getMessage() for r in caplog.records if "Alerta idêntico descartado" in r.getMessage()]
    assert len(descartes) == 1 and "um atendimento aguarda uma pessoa" in descartes[0]
    assert notificacoes.INTERVALO_ENTRE_ALERTAS_IGUAIS_SEGUNDOS == 600


def test_motivos_diferentes_nao_se_descartam(banco, cloud, dono):
    notificacoes.notificar_escalonamento()
    notificacoes.notificar_falha_sistema()
    notificacoes.notificar_mensagens_com_erro()

    assert len(cloud.templates) == 3


def test_alerta_sem_dono_configurado_tambem_e_descartado_quando_repetido(banco, cloud, monkeypatch, caplog):
    monkeypatch.delenv("OWNER_WHATSAPP_NUMBER", raising=False)

    with caplog.at_level(logging.DEBUG):
        notificacoes.notificar_escalonamento()
        notificacoes.notificar_escalonamento()

    erros = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(erros) == 1  # o segundo foi descartado antes de repetir o ERROR
