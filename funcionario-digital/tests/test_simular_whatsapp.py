"""O script scripts/simular_whatsapp.py roda a conversa pelo webhook real sem Meta, sem Redis e sem tocar em data/."""

import os
import subprocess
import sys
from pathlib import Path

PROJETO = Path(__file__).resolve().parents[1]


def _rodar(*args):
    ambiente = {**os.environ, "PYTHONIOENCODING": "utf-8", "DATABASE_URL": "", "REDIS_HOST": "10.255.255.1"}
    ambiente.pop("DATABASE_URL")
    return subprocess.run(
        [sys.executable, "-m", "scripts.simular_whatsapp", *args],
        cwd=PROJETO, env=ambiente, capture_output=True, text=True, encoding="utf-8", timeout=90,
    )


def test_simulacao_passa_pelo_webhook_e_imprime_a_resposta_sem_enviar_a_meta():
    banco_real = PROJETO / "data" / "funcionario_digital.db"
    antes = banco_real.stat().st_mtime if banco_real.exists() else None
    r = _rodar("-m", "Qual o horário de funcionamento?")
    assert r.returncode == 0, r.stderr[-500:]
    assert "HTTP 200, desafio devolvido: 'ok123'" in r.stdout  # handshake da Meta
    assert "assinatura inválida: HTTP 401" in r.stdout  # a validação da assinatura está ativa
    assert "cliente  > Qual o horário de funcionamento?" in r.stdout
    assert "atendente> " in r.stdout and "nenhuma resposta enviada" not in r.stdout
    assert (banco_real.stat().st_mtime if banco_real.exists() else None) == antes  # banco real intocado


def test_simulacao_nao_exibe_segredos_do_env_real():
    r = _rodar("-m", "oi")
    for variavel in ("GEMINI_API_KEY", "WHATSAPP_ACCESS_TOKEN"):
        valor = os.environ.get(variavel, "")
        if len(valor) > 8:
            assert valor not in r.stdout and valor not in r.stderr


def test_resumo_do_banco_lista_atendimento_escalado_e_lead():
    from scripts.simular_whatsapp import resumo_do_banco
    from src.db import connection
    from src.db.models import Atendimento, Lead

    connection.init_db()
    db = connection.SessionLocal()
    try:
        lead = Lead(nome="Carlos", status="convertido")
        db.add(lead)
        db.flush()
        db.add(Atendimento(lead_id=lead.id, canal="whatsapp", pergunta="agendar consulta", escalado_para_humano=True))
        db.commit()
        texto = resumo_do_banco()
        assert "escalado para humano" in texto and "convertido" in texto and "agendar consulta" in texto
        db.query(Atendimento).delete()
        db.query(Lead).delete()
        db.commit()
    finally:
        db.close()


def test_prefixo_dono_usa_outro_numero_e_o_historico_de_cada_um_e_separado():
    r = _rodar("-m", "Qual o horário?", "-m", "dono: Qual o horário?")
    assert r.returncode == 0, r.stderr[-500:]
    assert "cliente  > Qual o horário?" in r.stdout
    assert "dono     > Qual o horário?" in r.stdout
    assert r.stdout.count("atendente> ") == 2
