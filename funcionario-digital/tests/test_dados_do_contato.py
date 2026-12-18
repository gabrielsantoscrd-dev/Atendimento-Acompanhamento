"""
scripts/dados_do_contato.py: exportar e apagar os dados de um contato. Simulação por padrão, backup antes de apagar,
variantes do nono dígito, só contagens na saída, receitas e despesas intactas.
"""

import hashlib
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import scripts.dados_do_contato as script
from src.config.business_config import TEXTO_REMOVIDO
from src.db.models import Atendimento, Base, Despesa, Lead, LogDecisao, MensagemConversa, Receita, WhatsAppEvento

RAIZ = Path(__file__).resolve().parents[1]
ALVO = "5511987654321"  # o titular (com o nono dígito)
ALVO_SEM_NONO = "551187654321"
OUTRO = "5521955554444"
TEXTOS_SECRETOS = ["MENSAGEM-SECRETA-DO-ALVO", "EVENTO-SECRETO-DO-ALVO", "PERGUNTA-SECRETA-DO-ALVO", "NOME-SECRETO-DO-ALVO",
                   "MENSAGEM-DO-OUTRO", "NECESSIDADE-SECRETA"]


@pytest.fixture
def banco(tmp_path, monkeypatch):
    """Banco SQLite em arquivo com dados do ALVO (formas com e sem o nono dígito), de OUTRO e dados sem vínculo."""
    monkeypatch.setenv("DATABASE_URL", "sqlite:///restaurado-pelo-monkeypatch.db")  # o script grava DATABASE_URL
    caminho = tmp_path / "cliente" / "data" / "funcionario_digital.db"
    caminho.parent.mkdir(parents=True)
    engine = create_engine(f"sqlite:///{caminho.as_posix()}")
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    agora = datetime.now(timezone.utc)
    lead_alvo = Lead(nome="NOME-SECRETO-DO-ALVO", contato=ALVO, origem="whatsapp", status="qualificado",
                     necessidade="NECESSIDADE-SECRETA")
    lead_alvo_formatado = Lead(nome="NOME-SECRETO-DO-ALVO", contato="+55 (11) 8765-4321", origem="site", status="novo")
    lead_outro = Lead(nome="Outro Cliente", contato=OUTRO, origem="whatsapp", status="novo")
    db.add_all([lead_alvo, lead_alvo_formatado, lead_outro])
    db.flush()
    db.add_all([
        MensagemConversa(contato=ALVO, role="user", conteudo="MENSAGEM-SECRETA-DO-ALVO", criado_em=agora),
        MensagemConversa(contato=ALVO_SEM_NONO, role="assistant", conteudo="MENSAGEM-SECRETA-DO-ALVO resposta", criado_em=agora),
        MensagemConversa(contato=OUTRO, role="user", conteudo="MENSAGEM-DO-OUTRO", criado_em=agora),
        WhatsAppEvento(wamid="w1", contato=ALVO, tipo="text", texto="EVENTO-SECRETO-DO-ALVO", status="pendente"),
        WhatsAppEvento(wamid="w2", contato=ALVO_SEM_NONO, tipo="text", status="erro"),
        WhatsAppEvento(wamid="w3", contato=OUTRO, tipo="text", status="concluido"),
        Atendimento(lead_id=lead_alvo.id, canal="whatsapp", pergunta="PERGUNTA-SECRETA-DO-ALVO", motivo="reclamação"),
        Atendimento(lead_id=lead_outro.id, canal="whatsapp", pergunta="pergunta do outro", motivo="agendamento"),
        Atendimento(lead_id=None, canal="whatsapp", pergunta="sem lead: não vinculável", motivo="reclamação"),
        LogDecisao(modulo="atendimento", entrada="entrada sem vínculo", acao_tomada="acao sem vínculo"),
        Receita(lead_id=lead_alvo.id, descricao_original="receita do alvo", valor=100.0, data_receita=agora),
        Despesa(descricao_original="despesa", valor=40.0, data_despesa=agora),
    ])
    db.commit()
    db.close()
    engine.dispose()
    return caminho


def _contagens(caminho):
    con = sqlite3.connect(caminho)
    try:
        return {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                for t in ("mensagens_conversas", "whatsapp_eventos", "leads", "atendimentos", "logs_decisao", "receitas", "despesas")}
    finally:
        con.close()


def _impressao_digital(caminho):
    con = sqlite3.connect(caminho)
    try:
        return hashlib.sha256("\n".join(con.iterdump()).encode()).hexdigest()
    finally:
        con.close()


def _linhas(caminho, sql):
    con = sqlite3.connect(caminho)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def _rodar(args, capsys):
    codigo = script.main(args)
    return codigo, capsys.readouterr().out


# ---- Simulação (padrão) ----

def test_apagar_sem_confirmar_e_simulacao_e_nao_altera_nada(banco, capsys):
    antes = _impressao_digital(banco)

    codigo, saida = _rodar(["apagar", "--contato", ALVO, "--banco", str(banco)], capsys)

    assert codigo == 0 and _impressao_digital(banco) == antes
    assert not (banco.parent / "backups").exists()  # simulação não faz backup
    assert "SIMULAÇÃO" in saida
    assert "mensagens_conversas=2" in saida and "whatsapp_eventos=2" in saida and "leads=2" in saida and "atendimentos=1" in saida


def test_a_saida_so_traz_contagens_e_o_contato_mascarado(banco, capsys, tmp_path):
    _, saida_apagar = _rodar(["apagar", "--contato", ALVO, "--banco", str(banco)], capsys)
    _, saida_exportar = _rodar(["exportar", "--contato", ALVO, "--banco", str(banco), "--saida", str(tmp_path / "e.json")], capsys)

    for saida in (saida_apagar, saida_exportar):
        for segredo in TEXTOS_SECRETOS + [ALVO, ALVO_SEM_NONO]:
            assert segredo not in saida, segredo
        assert "4321" in saida and "Contato: " in saida  # só os 4 últimos dígitos


# ---- --confirmar: backup antes e depois apaga ----

def test_confirmar_faz_backup_antes_e_depois_apaga_e_anonimiza(banco, capsys):
    antes = _contagens(banco)

    codigo, saida = _rodar(["apagar", "--contato", ALVO, "--banco", str(banco), "--confirmar"], capsys)

    assert codigo == 0 and "Backup do banco feito." in saida
    backups = list((banco.parent / "backups").glob("backup_funcionario_digital_*.db"))
    assert len(backups) == 1
    assert _contagens(backups[0]) == antes  # o backup tem TUDO como estava antes de apagar
    depois = _contagens(banco)
    assert depois["mensagens_conversas"] == 1 and depois["whatsapp_eventos"] == 1  # só as do OUTRO
    assert _linhas(banco, "SELECT conteudo FROM mensagens_conversas") == [("MENSAGEM-DO-OUTRO",)]
    assert [r[0] for r in _linhas(banco, "SELECT wamid FROM whatsapp_eventos")] == ["w3"]
    # leads do alvo anonimizados (nas duas formas do número); o do outro intacto; nenhum lead foi apagado
    assert depois["leads"] == 3
    assert _linhas(banco, f"SELECT nome, contato, status, origem FROM leads WHERE contato = '{TEXTO_REMOVIDO}' ORDER BY id") == [
        (TEXTO_REMOVIDO, TEXTO_REMOVIDO, "qualificado", "whatsapp"), (TEXTO_REMOVIDO, TEXTO_REMOVIDO, "novo", "site")]
    assert _linhas(banco, f"SELECT nome FROM leads WHERE contato = '{OUTRO}'") == [("Outro Cliente",)]
    assert "apagado" in saida.lower() or "Apagado" in saida


def test_atendimentos_ligados_por_lead_id_sao_anonimizados_e_os_demais_ficam(banco, capsys):
    _rodar(["apagar", "--contato", ALVO, "--banco", str(banco), "--confirmar"], capsys)

    assert _linhas(banco, "SELECT pergunta, motivo FROM atendimentos ORDER BY id") == [
        (TEXTO_REMOVIDO, "reclamação"),  # o do alvo (via lead_id): pergunta anonimizada, motivo mantido
        ("pergunta do outro", "agendamento"),  # de outro contato: intacto
        ("sem lead: não vinculável", "reclamação"),  # sem lead_id: não vinculável, intacto
    ]


def test_receitas_e_despesas_nunca_sao_tocadas_e_o_script_informa(banco, capsys):
    antes = _linhas(banco, "SELECT descricao_original, valor, lead_id FROM receitas") + _linhas(banco, "SELECT descricao_original, valor FROM despesas")

    _, saida = _rodar(["apagar", "--contato", ALVO, "--banco", str(banco), "--confirmar"], capsys)

    depois = _linhas(banco, "SELECT descricao_original, valor, lead_id FROM receitas") + _linhas(banco, "SELECT descricao_original, valor FROM despesas")
    assert depois == antes and _contagens(banco)["receitas"] == 1 and _contagens(banco)["despesas"] == 1
    assert "receitas e despesas NÃO são tocadas" in saida


def test_o_resultado_informa_o_que_nao_e_vinculavel_a_um_contato(banco, capsys):
    _, saida = _rodar(["apagar", "--contato", ALVO, "--banco", str(banco)], capsys)

    assert "NÃO é vinculável a um contato" in saida
    assert "ANTES da migração 0004" in saida and "logs_decisao" in saida and "Redis" in saida and "backups" in saida
    assert _contagens(banco)["logs_decisao"] == 1  # e eles não foram tocados


def test_se_o_backup_falhar_nada_e_apagado(banco, capsys, monkeypatch):
    antes = _impressao_digital(banco)
    monkeypatch.setattr("src.db.backup.realizar_backup_banco", lambda: None)

    codigo, saida = _rodar(["apagar", "--contato", ALVO, "--banco", str(banco), "--confirmar"], capsys)

    assert codigo == 3 and "NADA foi apagado" in saida and _impressao_digital(banco) == antes


def test_repetir_o_apagar_nao_encontra_mais_nada(banco, capsys):
    _rodar(["apagar", "--contato", ALVO, "--banco", str(banco), "--confirmar"], capsys)
    _, saida = _rodar(["apagar", "--contato", ALVO, "--banco", str(banco)], capsys)

    assert "mensagens_conversas=0" in saida and "whatsapp_eventos=0" in saida


# ---- Variantes do nono dígito ----

@pytest.mark.parametrize("informado", [ALVO, ALVO_SEM_NONO, "+55 (11) 98765-4321", "55 11 8765-4321"])
def test_qualquer_forma_do_numero_acha_os_mesmos_dados(banco, capsys, informado):
    _, saida = _rodar(["apagar", "--contato", informado, "--banco", str(banco)], capsys)

    assert "mensagens_conversas=2" in saida and "whatsapp_eventos=2" in saida and "leads=2" in saida


def test_outro_numero_nao_acha_os_dados_do_alvo(banco, capsys):
    _, saida = _rodar(["apagar", "--contato", "5511900009999", "--banco", str(banco)], capsys)

    assert "mensagens_conversas=0" in saida and "leads=0" in saida and "atendimentos=0" in saida


# ---- exportar ----

def test_exportar_grava_o_json_do_contato_fora_do_repositorio(banco, capsys, tmp_path):
    saida_json = tmp_path / "pedidos" / "titular.json"

    codigo, saida = _rodar(["exportar", "--contato", ALVO_SEM_NONO, "--banco", str(banco), "--saida", str(saida_json)], capsys)

    assert codigo == 0 and "mensagens_conversas=2" in saida and "leads=2" in saida
    dados = json.loads(saida_json.read_text(encoding="utf-8"))
    assert {m["conteudo"] for m in dados["mensagens_conversas"]} == {"MENSAGEM-SECRETA-DO-ALVO", "MENSAGEM-SECRETA-DO-ALVO resposta"}
    assert len(dados["whatsapp_eventos"]) == 2 and len(dados["leads"]) == 2
    assert [a["pergunta"] for a in dados["atendimentos"]] == ["PERGUNTA-SECRETA-DO-ALVO"]
    texto = saida_json.read_text(encoding="utf-8")
    assert "MENSAGEM-DO-OUTRO" not in texto and "Outro Cliente" not in texto  # nada de outro contato
    assert "receita do alvo" not in texto  # receitas e despesas não entram
    assert dados["nao_incluido"].startswith("receitas e despesas NÃO")
    assert len(dados["nao_vinculavel_a_um_contato"]) == 3


def test_exportar_nao_altera_o_banco(banco, capsys, tmp_path):
    antes = _impressao_digital(banco)

    _rodar(["exportar", "--contato", ALVO, "--banco", str(banco), "--saida", str(tmp_path / "e.json")], capsys)

    assert _impressao_digital(banco) == antes


def test_exportar_recusa_caminho_dentro_do_repositorio(banco, capsys):
    destino = RAIZ / "exportacao-de-teste.json"

    codigo, saida = _rodar(["exportar", "--contato", ALVO, "--banco", str(banco), "--saida", str(destino)], capsys)

    assert codigo == 2 and "dentro do repositório" in saida and not destino.exists()


def test_exportar_recusa_tambem_a_raiz_do_repositorio_e_subpastas(banco, capsys):
    for destino in (RAIZ.parent / "x.json", RAIZ / "data" / "x.json", RAIZ / "clientes" / "c" / "x.json"):
        codigo, _ = _rodar(["exportar", "--contato", ALVO, "--banco", str(banco), "--saida", str(destino)], capsys)
        assert codigo == 2 and not destino.exists()


# ---- Banco e contato ----

def test_banco_inexistente_nao_e_criado(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "sqlite:///restaurado-pelo-monkeypatch.db")
    inexistente = tmp_path / "nao-existe.db"

    codigo, saida = _rodar(["apagar", "--contato", ALVO, "--banco", str(inexistente)], capsys)

    assert codigo == 2 and "não encontrado" in saida and not inexistente.exists()


def test_sem_banco_usa_database_url(banco, capsys, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{banco.as_posix()}")

    codigo, saida = _rodar(["apagar", "--contato", ALVO], capsys)

    assert codigo == 0 and "mensagens_conversas=2" in saida


def test_sem_banco_e_sem_database_url_e_erro(capsys, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)

    codigo, saida = _rodar(["apagar", "--contato", ALVO], capsys)

    assert codigo == 2 and "--banco" in saida


def test_contato_sem_digitos_e_recusado_quando_vazio(banco, capsys):
    codigo, saida = _rodar(["apagar", "--contato", "   ", "--banco", str(banco)], capsys)

    assert codigo == 2 and "inválido" in saida


def test_contato_que_e_email_acha_o_lead_com_o_mesmo_texto(banco, capsys):
    con = sqlite3.connect(banco)
    con.execute("INSERT INTO leads (nome, contato, status) VALUES ('Por email', 'ana@email.com', 'novo')")
    con.commit()
    con.close()

    _, saida = _rodar(["apagar", "--contato", "ana@email.com", "--banco", str(banco)], capsys)

    assert "leads=1" in saida and "ana@email.com" not in saida  # o e-mail também não aparece na saída


def test_o_codigo_do_script_nao_usa_os_modelos_de_receita_nem_despesa():
    codigo = (RAIZ / "scripts" / "dados_do_contato.py").read_text(encoding="utf-8")

    assert "Receita" not in codigo and "Despesa" not in codigo
