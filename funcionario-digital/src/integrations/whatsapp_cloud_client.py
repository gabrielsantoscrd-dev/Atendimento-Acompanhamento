"""
Cliente da WhatsApp Cloud API da Meta (Graph API): envio de texto e de template,
validação da assinatura do webhook (X-Hub-Signature-256), extração de mensagens e status
do payload do webhook e regra da janela de 24 horas.

Configuração (variáveis de ambiente lidas NO MOMENTO DO USO, nunca no import):
- WHATSAPP_ACCESS_TOKEN (obrigatória) e WHATSAPP_PHONE_NUMBER_ID (obrigatória);
- WHATSAPP_GRAPH_VERSION (padrão "v25.0") e WHATSAPP_TIMEOUT_SEGUNDOS (padrão 15).

Nenhum log nem mensagem de erro deste módulo contém texto de mensagem, token ou telefone
completo (telefones só mascarados e conversas só pelo identificador curto).
"""

import hashlib
import hmac
import os
import re
import time
from datetime import datetime, timedelta, timezone

import httpx

from src.logs.logger import identificador_conversa, logger, mascarar_telefone

VERSAO_PADRAO = "v25.0"
TIMEOUT_PADRAO_SEGUNDOS = 15.0
ESPERAS_ENTRE_TENTATIVAS = (1, 3)  # no máximo 2 repetições (esperas de 1 s e 3 s)
JANELA_DE_ATENDIMENTO = timedelta(hours=24)
PREFIXO_ASSINATURA = "sha256="


class WhatsAppAPIError(Exception):
    """
    Falha na chamada à Graph API. Carrega só o status HTTP (None se não houve resposta),
    o error.code e o error.type do Graph; nunca o texto da mensagem nem o número.
    """

    def __init__(self, status_http: int | None, codigo: int | None = None, tipo: str | None = None):
        self.status_http = status_http
        self.codigo = codigo
        self.tipo = tipo
        super().__init__(f"WhatsApp Cloud API falhou (status_http={status_http}, code={codigo}, type={tipo})")


# ---------------------------------------------------------------------------
# Configuração
# ---------------------------------------------------------------------------

def _env(nome: str) -> str:
    return os.getenv(nome, "").strip()


def _versao() -> str:
    return _env("WHATSAPP_GRAPH_VERSION") or VERSAO_PADRAO


def _timeout_segundos() -> float:
    try:
        segundos = float(_env("WHATSAPP_TIMEOUT_SEGUNDOS") or TIMEOUT_PADRAO_SEGUNDOS)
        return segundos if segundos > 0 else TIMEOUT_PADRAO_SEGUNDOS
    except ValueError:
        return TIMEOUT_PADRAO_SEGUNDOS


def validar_configuracao() -> None:
    """Para a inicialização: levanta RuntimeError citando só os NOMES das variáveis obrigatórias ausentes."""
    ausentes = [n for n in ("WHATSAPP_ACCESS_TOKEN", "WHATSAPP_PHONE_NUMBER_ID") if not _env(n)]
    if ausentes:
        raise RuntimeError(
            "Configuração da WhatsApp Cloud API incompleta: defina " + ", ".join(ausentes) + " no .env."
        )


# ---------------------------------------------------------------------------
# Envio
# ---------------------------------------------------------------------------

def _so_digitos(numero: str) -> str:
    return re.sub(r"\D", "", str(numero))


def _erro_do_graph(resposta: httpx.Response) -> WhatsAppAPIError:
    codigo = tipo = None
    try:
        erro = resposta.json().get("error", {})
        codigo, tipo = erro.get("code"), erro.get("type")
    except Exception:  # corpo que não é JSON: só o status HTTP
        pass
    return WhatsAppAPIError(resposta.status_code, codigo, tipo)


def _enviar(para: str, corpo: dict) -> str:
    """POST em /{versao}/{phone_number_id}/messages. Repete só em timeout, erro de conexão e HTTP 5xx."""
    validar_configuracao()
    url = f"https://graph.facebook.com/{_versao()}/{_env('WHATSAPP_PHONE_NUMBER_ID')}/messages"
    cabecalhos = {"Authorization": f"Bearer {_env('WHATSAPP_ACCESS_TOKEN')}", "Content-Type": "application/json"}
    conversa = identificador_conversa(para)

    tentativas = len(ESPERAS_ENTRE_TENTATIVAS) + 1
    for tentativa in range(tentativas):
        try:
            with httpx.Client(timeout=_timeout_segundos()) as cliente:
                resposta = cliente.post(url, headers=cabecalhos, json=corpo)
        except httpx.TransportError as exc:  # inclui timeout e erro de conexão
            erro, motivo = WhatsAppAPIError(None, None, type(exc).__name__), type(exc).__name__
        else:
            if resposta.status_code < 400:
                try:
                    return resposta.json()["messages"][0]["id"]
                except (ValueError, KeyError, IndexError, TypeError):
                    raise WhatsAppAPIError(resposta.status_code, None, "RespostaInesperada") from None
            erro, motivo = _erro_do_graph(resposta), f"HTTP {resposta.status_code}"
            if resposta.status_code < 500:  # 4xx é definitivo
                logger.error(
                    f"WhatsApp Cloud API recusou o envio (conversa {conversa}, {motivo}, code={erro.codigo}, type={erro.tipo})."
                )
                raise erro from None

        if tentativa < tentativas - 1:
            logger.warning(
                f"WhatsApp Cloud API: falha transitória no envio (conversa {conversa}, {motivo}); "
                f"nova tentativa em {ESPERAS_ENTRE_TENTATIVAS[tentativa]} s."
            )
            time.sleep(ESPERAS_ENTRE_TENTATIVAS[tentativa])
        else:
            logger.error(
                f"WhatsApp Cloud API: envio falhou após {tentativas} tentativas "
                f"(conversa {conversa}, destino {mascarar_telefone(_so_digitos(para))}, {motivo})."
            )
            raise erro from None


def enviar_texto(para: str, texto: str) -> str:
    """Envia texto livre (só dentro da janela de 24 horas). Devolve o wamid da mensagem enviada."""
    return _enviar(para, {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": _so_digitos(para),
        "type": "text",
        "text": {"preview_url": False, "body": texto},
    })


def enviar_template(para: str, nome: str, idioma: str, parametros_corpo: list[str] | None = None) -> str:
    """Envia uma mensagem de template aprovada (permitida fora da janela de 24 horas). Devolve o wamid."""
    template = {"name": nome, "language": {"code": idioma}}
    if parametros_corpo:
        template["components"] = [
            {"type": "body", "parameters": [{"type": "text", "text": texto} for texto in parametros_corpo]}
        ]
    return _enviar(para, {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": _so_digitos(para),
        "type": "template",
        "template": template,
    })


# ---------------------------------------------------------------------------
# Janela de 24 horas
# ---------------------------------------------------------------------------

def _como_utc(instante: datetime) -> datetime:
    """O projeto grava criado_em em UTC e o banco devolve datetimes sem fuso: naive conta como UTC."""
    if instante.tzinfo is None:
        return instante.replace(tzinfo=timezone.utc)
    return instante.astimezone(timezone.utc)


def janela_aberta(ultimo_inbound_em: datetime | None, agora: datetime) -> bool:
    """Texto livre só é permitido até 24 horas (exatas) após a última mensagem do cliente."""
    if ultimo_inbound_em is None:
        return False
    return _como_utc(agora) - _como_utc(ultimo_inbound_em) < JANELA_DE_ATENDIMENTO


# ---------------------------------------------------------------------------
# Webhook
# ---------------------------------------------------------------------------

def motivo_assinatura_invalida(corpo_bruto: bytes, cabecalho: str | None, app_secret: str) -> str | None:
    """
    Por que a assinatura X-Hub-Signature-256 não vale, em UMA palavra ("ausente", "malformado" ou
    "divergente"), ou None se vale. Nunca devolve nem registra o corpo, o cabeçalho, o segredo ou o hash.
    """
    if not isinstance(cabecalho, str) or not cabecalho:
        return "ausente"
    if not cabecalho.startswith(PREFIXO_ASSINATURA):
        return "malformado"
    recebida = cabecalho[len(PREFIXO_ASSINATURA):]
    if not re.fullmatch(r"[0-9a-fA-F]{64}", recebida):
        return "malformado"
    if not isinstance(corpo_bruto, (bytes, bytearray)) or not app_secret:
        return "divergente"
    esperada = hmac.new(app_secret.encode("utf-8"), bytes(corpo_bruto), hashlib.sha256).hexdigest()
    return None if hmac.compare_digest(esperada, recebida.lower()) else "divergente"


def validar_assinatura(corpo_bruto: bytes, cabecalho: str | None, app_secret: str) -> bool:
    """
    Valida o cabeçalho X-Hub-Signature-256 ("sha256=<hex>"): HMAC-SHA256 do corpo BRUTO
    (bytes, sem parse) com o App Secret, comparado com hmac.compare_digest. Qualquer problema
    no cabeçalho devolve False, nunca exceção.
    """
    return motivo_assinatura_invalida(corpo_bruto, cabecalho, app_secret) is None


def _lista(valor) -> list:
    return valor if isinstance(valor, list) else []


def _inteiro(valor) -> int | None:
    try:
        return int(valor)
    except (TypeError, ValueError):
        return None


def extrair_eventos(payload: dict) -> tuple[list[dict], list[dict]]:
    """
    Percorre entry[].changes[] (field "messages") e devolve (mensagens, statuses).
    Mensagens e statuses de outro phone_number_id que não o configurado são descartados; payload
    fora do formato devolve listas vazias.
    """
    mensagens: list[dict] = []
    statuses: list[dict] = []
    if not isinstance(payload, dict):
        return mensagens, statuses
    configurado = _env("WHATSAPP_PHONE_NUMBER_ID")

    for entrada in _lista(payload.get("entry")):
        if not isinstance(entrada, dict):
            continue
        for mudanca in _lista(entrada.get("changes")):
            if not isinstance(mudanca, dict) or mudanca.get("field") != "messages":
                continue
            valor = mudanca.get("value")
            if not isinstance(valor, dict):
                continue
            metadados = valor.get("metadata")
            phone_number_id = metadados.get("phone_number_id") if isinstance(metadados, dict) else None

            for msg in _lista(valor.get("messages")):
                if not isinstance(msg, dict) or not msg.get("id"):
                    continue
                if not configurado or phone_number_id != configurado:
                    continue
                tipo = msg.get("type")
                corpo_texto = msg.get("text")
                texto = corpo_texto.get("body") if tipo == "text" and isinstance(corpo_texto, dict) else None
                mensagens.append({
                    "wamid": msg["id"],
                    "contato": msg.get("from"),  # exatamente como vem (sem normalizar o nono dígito)
                    "tipo": tipo,
                    "texto": texto,
                    "timestamp": _inteiro(msg.get("timestamp")),
                    "phone_number_id": phone_number_id,
                    "campos": sorted(str(chave) for chave in msg),  # só os NOMES dos campos recebidos
                })

            for st in _lista(valor.get("statuses")):
                if not isinstance(st, dict) or not st.get("id"):
                    continue
                if not configurado or phone_number_id != configurado:
                    continue  # status de outro número da conta: descartado, como as mensagens
                statuses.append({
                    "wamid": st["id"],
                    "status": st.get("status"),
                    "destinatario": st.get("recipient_id"),
                    "erros": [
                        {"code": e.get("code"), "title": e.get("title")}
                        for e in _lista(st.get("errors")) if isinstance(e, dict)
                    ],
                    "timestamp": _inteiro(st.get("timestamp")),
                    "phone_number_id": phone_number_id,
                })
    return mensagens, statuses
