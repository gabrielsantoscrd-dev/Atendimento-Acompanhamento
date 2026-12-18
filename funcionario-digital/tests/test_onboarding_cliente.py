"""O checklist de onboarding existe, cobre as partes críticas e só cita variáveis que o projeto realmente usa."""

import re
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
CHECKLIST = (RAIZ / "ONBOARDING_CLIENTE.md").read_text(encoding="utf-8")
ENV_EXEMPLO = (RAIZ / "clientes" / "_template" / ".env.example").read_text(encoding="utf-8")


def test_checklist_tem_as_duas_partes_e_os_blocos_criticos():
    for trecho in ("## Parte A — Para o cliente", "## Parte B — Para você", "Meta (WhatsApp Cloud API)",
                   "Servidor e rede", "Webhook", "Testes antes de abrir ao público", "Privacidade e contrato",
                   "Emergência", "token permanente", "LGPD"):
        assert trecho.lower() in CHECKLIST.lower(), trecho


def test_checklist_nunca_pede_senha_nem_segredo_por_canal_aberto():
    assert "Nunca nos envie a senha" in CHECKLIST and "canal seguro" in CHECKLIST


def test_variaveis_citadas_existem_no_env_do_template():
    citadas = set(re.findall(r"`((?:WHATSAPP|OWNER|SESSION|CLIENTE|BUSINESS|GEMINI|HOST)_[A-Z_]+)`", CHECKLIST))
    assert citadas, "o checklist deveria citar variáveis"
    ausentes = sorted(v for v in citadas if v not in ENV_EXEMPLO)
    assert ausentes == [], f"variáveis do checklist que não existem no .env do template: {ausentes}"


def test_readme_aponta_para_o_checklist():
    assert "ONBOARDING_CLIENTE.md" in (RAIZ / "README.md").read_text(encoding="utf-8")
