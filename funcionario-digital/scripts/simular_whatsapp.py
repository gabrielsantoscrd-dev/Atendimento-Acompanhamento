"""
Simula conversas de WhatsApp SEM a API da Meta: mensagens passam pelo webhook de verdade (com a
assinatura X-Hub-Signature-256 calculada), caixa de entrada e trabalhador; só o envio final é
interceptado e impresso na tela em vez de ir para o graph.facebook.com.

Segurança: usa SEMPRE um banco temporário (apagado ao final) e segredos fictícios. Nunca toca em
data/ nem nos .env reais (só lê a GEMINI_API_KEY do .env, e só com --llm-real; ela não é exibida).

Rodar (a partir de funcionario-digital/):
  python -m scripts.simular_whatsapp                     # conversa interativa, IA simulada (sem custo)
  python -m scripts.simular_whatsapp --llm-real          # conversa interativa com o modelo real
  python -m scripts.simular_whatsapp -m "Qual o horário?" -m "Quero agendar"   # mensagens prontas
  python -m scripts.simular_whatsapp --dono              # o número simulado passa a ser o do dono (financeiro)
  python -m scripts.simular_whatsapp -m "Qual o horário?" -m "dono: Como está o caixa?"
      # prefixo "dono:" manda a mensagem do número do dono; sem prefixo é o cliente (históricos separados)
  python -m scripts.simular_whatsapp --base data/knowledge_base.exemplo.md     # outra base de conhecimento
"""

import argparse
import hashlib
import hmac
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

PROJETO = Path(__file__).resolve().parents[1]
NUMERO_CLIENTE = "5511999990000"
NUMERO_DONO_FICTICIO = "5511988887777"
PHONE_NUMBER_ID = "SIMULADO-123"
APP_SECRET = "segredo-fake-da-simulacao"
VERIFY_TOKEN = "token-de-verificacao-fake-da-simulacao-0123456789"


def preparar_ambiente(llm_real: bool, dono: bool, pasta: str) -> None:
    """Define o ambiente ANTES de qualquer import de src.* (que lê as variáveis ao ser carregado)."""
    from dotenv import load_dotenv

    load_dotenv(PROJETO / ".env")  # só para a GEMINI_API_KEY; as variáveis abaixo sobrescrevem o resto
    os.environ["DATABASE_URL"] = f"sqlite:///{(Path(pasta) / 'simulacao.db').as_posix()}"
    os.environ["LLM_MOCK"] = "false" if llm_real else "true"
    os.environ["KNOWLEDGE_BASE_VALIDAR"] = "false"
    os.environ["WHATSAPP_APP_SECRET"] = APP_SECRET
    os.environ["WHATSAPP_VERIFY_TOKEN"] = VERIFY_TOKEN
    os.environ["WHATSAPP_ACCESS_TOKEN"] = "token-fake"
    os.environ["WHATSAPP_PHONE_NUMBER_ID"] = PHONE_NUMBER_ID
    os.environ["SESSION_SECRET_KEY"] = "x" * 40
    os.environ["OWNER_WHATSAPP_NUMBER"] = NUMERO_CLIENTE if dono else NUMERO_DONO_FICTICIO
    os.environ["REDIS_HOST"] = ""  # o histórico usa só o banco temporário: a simulação não precisa de Redis


def assinar(corpo: bytes) -> str:
    return "sha256=" + hmac.new(APP_SECRET.encode(), corpo, hashlib.sha256).hexdigest()


def payload_de_texto(texto: str, wamid: str, numero: str = NUMERO_CLIENTE) -> dict:
    return {
        "object": "whatsapp_business_account",
        "entry": [{
            "id": "WABA-SIMULADA",
            "changes": [{
                "field": "messages",
                "value": {
                    "messaging_product": "whatsapp",
                    "metadata": {"display_phone_number": "15550000000", "phone_number_id": PHONE_NUMBER_ID},
                    "contacts": [{"profile": {"name": "Contato Simulado"}, "wa_id": numero}],
                    "messages": [{
                        "from": numero,
                        "id": wamid,
                        "timestamp": str(int(time.time())),
                        "type": "text",
                        "text": {"body": texto},
                    }],
                },
            }],
        }],
    }


def enviar_pelo_webhook(cliente, texto: str, wamid: str, assinatura_valida: bool = True, numero: str = NUMERO_CLIENTE):
    corpo = json.dumps(payload_de_texto(texto, wamid, numero)).encode()
    cabecalho = assinar(corpo) if assinatura_valida else "sha256=" + "0" * 64
    return cliente.post(
        "/webhook/whatsapp",
        content=corpo,
        headers={"Content-Type": "application/json", "X-Hub-Signature-256": cabecalho},
    )


def processar_caixa() -> None:
    """Roda o trabalhador (o mesmo código da produção) até a caixa de entrada esvaziar."""
    from src.core import whatsapp_worker

    while whatsapp_worker._executar_passo():
        pass


def resumo_do_banco() -> str:
    from src.db import connection
    from src.db.models import Atendimento, Despesa, Lead, Receita

    db = connection.SessionLocal()
    try:
        linhas = []
        for lead in db.query(Lead).all():
            linhas.append(f"  lead #{lead.id}: status={lead.status}")
        for a in db.query(Atendimento).all():
            situacao = "escalado para humano" if a.escalado_para_humano else "resolvido pela IA"
            linhas.append(f"  atendimento #{a.id}: {situacao}, lead={a.lead_id}, pergunta={str(a.pergunta)[:70]!r}")
        linhas.append(f"  receitas={db.query(Receita).count()} despesas={db.query(Despesa).count()}")
        return "\n".join(linhas)
    finally:
        db.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Simula conversas de WhatsApp sem a API da Meta.")
    ap.add_argument("-m", "--mensagem", action="append", help="mensagem do cliente (repita para várias)")
    ap.add_argument("--llm-real", action="store_true", help="usa o modelo real (GEMINI_API_KEY do .env) em vez da IA simulada")
    ap.add_argument("--dono", action="store_true", help="o número simulado é o do dono (libera o financeiro)")
    ap.add_argument("--base", help="base de conhecimento a usar no lugar de data/knowledge_base.md")
    args = ap.parse_args(argv)

    pasta = tempfile.mkdtemp(prefix="simulacao-whatsapp-")
    try:
        preparar_ambiente(args.llm_real, args.dono, pasta)
        sys.path.insert(0, str(PROJETO))

        from fastapi.testclient import TestClient

        from src.api.main import app
        from src.db.connection import init_db
        from src.integrations import whatsapp_cloud_client as cloud
        from src.tools import knowledge_base

        if args.base:
            knowledge_base.KB_PATH = Path(args.base).resolve()
            knowledge_base._cache = None

        respostas = []

        def envio_falso(para: str, texto: str) -> str:
            respostas.append((para, texto))
            return f"wamid.SIMULADO{len(respostas)}"

        cloud.enviar_texto = envio_falso  # o trabalhador chama cloud.enviar_texto: nada sai para a Meta
        init_db()
        cliente = TestClient(app)  # sem "with": o lifespan (migrações, backup, trabalhador) não roda

        print("Simulação do WhatsApp — banco temporário, nada é enviado à Meta. Digite 'sair' para encerrar.")
        print(f"IA: {'modelo real' if args.llm_real else 'simulada (LLM_MOCK)'} | número do cliente é "
              f"{'o do dono' if args.dono else 'um cliente comum'}\n")

        # a Meta exige este handshake ao cadastrar o webhook: aqui é conferido uma vez
        r = cliente.get("/webhook/whatsapp", params={
            "hub.mode": "subscribe", "hub.verify_token": VERIFY_TOKEN, "hub.challenge": "ok123"})
        print(f"[handshake de verificação: HTTP {r.status_code}, desafio devolvido: {r.text!r}]")
        r = enviar_pelo_webhook(cliente, "teste", "wamid.RECUSADO", assinatura_valida=False)
        print(f"[assinatura inválida: HTTP {r.status_code} — recusada, como deve ser]\n")

        contador = 0

        def uma_mensagem(texto: str) -> None:
            nonlocal contador
            contador += 1
            antes = len(respostas)
            quem, numero = "cliente", NUMERO_CLIENTE
            if texto.lower().startswith("dono:"):  # mensagem vinda do número do dono (sem --dono, é outro número)
                quem, texto = "dono", texto[5:].strip()
                numero = NUMERO_CLIENTE if args.dono else NUMERO_DONO_FICTICIO
            r = enviar_pelo_webhook(cliente, texto, f"wamid.SIM{contador:04d}", numero=numero)
            if r.status_code != 200:
                print(f"  webhook recusou a mensagem: HTTP {r.status_code}")
                return
            processar_caixa()
            print(f"{quem:<8} > {texto}")
            for para, resposta in respostas[antes:]:
                if "".join(c for c in para if c.isdigit()) == numero:
                    print(f"atendente> {resposta}")
                else:  # ex.: alerta de escalonamento que vai ao dono quando o cliente pede um humano
                    print(f"[enviado a outro número ({'dono' if para == NUMERO_DONO_FICTICIO else 'cliente'})] {resposta}")
            if len(respostas) == antes:
                print("atendente> (nenhuma resposta enviada — veja o log acima)")
            print()

        if args.mensagem:
            for texto in args.mensagem:
                uma_mensagem(texto)
        else:
            while True:
                try:
                    texto = input("você > ").strip()
                except (EOFError, KeyboardInterrupt):
                    break
                if texto.lower() in ("sair", "exit", "quit"):
                    break
                if texto:
                    uma_mensagem(texto)

        print("Resumo do que ficou registrado no banco temporário:")
        print(resumo_do_banco())
        return 0
    finally:
        shutil.rmtree(pasta, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
