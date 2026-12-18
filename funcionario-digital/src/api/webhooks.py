"""
Webhook da WhatsApp Cloud API (Meta).

GET  /webhook/whatsapp: verificação (handshake) com WHATSAPP_VERIFY_TOKEN.
POST /webhook/whatsapp: valida a assinatura X-Hub-Signature-256 (WHATSAPP_APP_SECRET) sobre o corpo
bruto, grava cada mensagem na caixa de entrada (tabela whatsapp_eventos, wamid único), aciona o
trabalhador e responde 200 na hora. Nenhuma chamada de IA ou de envio acontece dentro da requisição.
"""

import json
import os
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from src.core.auth import comparar_seguro
from src.core.whatsapp_worker import acordar_trabalhador
from src.db.connection import get_db
from src.db.models import WhatsAppEvento, func_agora
from src.integrations.whatsapp_cloud_client import extrair_eventos, motivo_assinatura_invalida, validar_assinatura
from src.logs.logger import logger

router = APIRouter()

TAMANHO_MINIMO_VERIFY_TOKEN = 32


def _ler_verify_token() -> str:
    """Lê WHATSAPP_VERIFY_TOKEN; sem ele (ou curto demais) a aplicação não sobe."""
    token = os.getenv("WHATSAPP_VERIFY_TOKEN", "")
    if len(token) < TAMANHO_MINIMO_VERIFY_TOKEN:
        raise RuntimeError(
            f"WHATSAPP_VERIFY_TOKEN ausente ou com menos de {TAMANHO_MINIMO_VERIFY_TOKEN} caracteres. "
            "Defina um token forte e único por cliente no .env, por exemplo com: "
            'python -c "import secrets; print(secrets.token_urlsafe(48))"'
        )
    return token


def _ler_app_secret() -> str:
    """Lê WHATSAPP_APP_SECRET (App Secret do app da Meta); sem ele a aplicação não sobe."""
    segredo = os.getenv("WHATSAPP_APP_SECRET", "")
    if not segredo:
        raise RuntimeError(
            "WHATSAPP_APP_SECRET ausente. Defina o App Secret do app da Meta no .env "
            "(painel da Meta > Configurações do app > Básico)."
        )
    return segredo


# Segredos do .env (obrigatórios)
VERIFY_TOKEN = _ler_verify_token()
APP_SECRET = _ler_app_secret()


@router.get("/webhook/whatsapp")
def verificar_webhook(
    modo: str | None = Query(None, alias="hub.mode"),
    token: str | None = Query(None, alias="hub.verify_token"),
    desafio: str | None = Query(None, alias="hub.challenge"),
):
    """Handshake da Meta: devolve o hub.challenge cru se o modo e o token estiverem corretos."""
    if modo == "subscribe" and token and desafio is not None and comparar_seguro(token, VERIFY_TOKEN):
        return PlainTextResponse(desafio)
    raise HTTPException(status_code=403, detail="Verificação do webhook negada.")


def _enviado_em(timestamp: int | None) -> datetime:
    if timestamp is None:
        return func_agora()
    try:
        return datetime.fromtimestamp(timestamp, timezone.utc)
    except (OverflowError, OSError, ValueError):
        return func_agora()


@router.post("/webhook/whatsapp")
async def receber_whatsapp(request: Request, db: Session = Depends(get_db)):
    corpo = await request.body()  # bytes brutos, ANTES de qualquer parse: a assinatura é sobre eles
    cabecalho = request.headers.get("X-Hub-Signature-256")
    if not validar_assinatura(corpo, cabecalho, APP_SECRET):
        ip = request.client.host if request.client else "-"
        # só o motivo, o tamanho do corpo e se o segredo está definido: nunca corpo, cabeçalho, segredo nem hash
        logger.warning(
            f"Webhook com assinatura inválida recusado (motivo: {motivo_assinatura_invalida(corpo, cabecalho, APP_SECRET)}; "
            f"corpo de {len(corpo)} bytes; WHATSAPP_APP_SECRET definido: {'sim' if APP_SECRET else 'não'}; IP: {ip})."
        )
        raise HTTPException(status_code=401, detail="Assinatura inválida ou ausente.")

    try:
        payload = json.loads(corpo)
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(status_code=400, detail="JSON inválido.")

    mensagens, statuses = extrair_eventos(payload)

    for status in statuses:
        if status["status"] == "failed":  # só wamid, status e códigos de erro; os demais status são ignorados
            codigos = [e.get("code") for e in status["erros"]]
            logger.warning(f"Status do WhatsApp: wamid={status['wamid']} status=failed códigos de erro={codigos}")

    novos = 0
    sem_contato = []
    for mensagem in mensagens:
        if not mensagem["contato"]:  # sem remetente: não entra na caixa nem vai ao agente
            sem_contato.append(f"wamid={mensagem['wamid']} campos={mensagem['campos']}")
            continue
        try:
            db.add(WhatsAppEvento(
                wamid=mensagem["wamid"],
                contato=mensagem["contato"],
                tipo=mensagem["tipo"],
                texto=mensagem["texto"],
                enviado_em=_enviado_em(mensagem["timestamp"]),
            ))
            db.commit()
            novos += 1
        except IntegrityError:  # wamid já está na caixa: a Meta reenviou
            db.rollback()
            logger.info(f"Mensagem {mensagem['wamid']} já estava na caixa de entrada; ignorada.")

    if sem_contato:  # só wamid e NOMES dos campos (chaves), nunca valores
        logger.warning(f"{len(sem_contato)} mensagem(ns) sem contato descartada(s) nesta chamada: " + "; ".join(sem_contato))
    if novos:
        acordar_trabalhador()
    return {"status": "ok"}
