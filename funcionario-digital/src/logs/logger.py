import hashlib
import logging
import json
import os
import re
from datetime import datetime, timezone
from dotenv import load_dotenv
from src.db.models import LogDecisao

load_dotenv()

# Configuração básica do Logging do Python
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("funcionario-digital")

class JsonFormatter(logging.Formatter):
    """Formatador que transforma logs em JSON para facilitar análise."""
    def format(self, record):
        log_record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "message": record.getMessage(),
            "module": record.module,
        }
        if record.exc_info:
            log_record["exception"] = self.formatException(record.exc_info)
        return json.dumps(log_record)

# Aplicar o formatador JSON ao console
handler = logging.StreamHandler()
handler.setFormatter(JsonFormatter())
logger.handlers = [handler]

NIVEIS_VALIDOS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


def _aplicar_nivel_do_log() -> None:
    """Liga LOG_LEVEL (padrão INFO). Valor inválido volta a INFO, com um aviso (sem repetir o valor)."""
    bruto = os.getenv("LOG_LEVEL", "").strip()
    nivel = bruto.upper() if bruto else "INFO"
    invalido = nivel not in NIVEIS_VALIDOS
    if invalido:
        nivel = "INFO"
    logger.setLevel(getattr(logging, nivel))
    if invalido:
        logger.warning("LOG_LEVEL inválido: usando INFO. Valores aceitos: " + ", ".join(NIVEIS_VALIDOS) + ".")


_aplicar_nivel_do_log()

class OcultarTokenDeVerificacao(logging.Filter):
    """Tira o hub.verify_token da URL do handshake do webhook no log de acesso do uvicorn."""

    _PADRAO = re.compile(r"(hub\.verify_token=)[^&\s\"]*")

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(
                self._PADRAO.sub(r"\g<1>***", a) if isinstance(a, str) else a for a in record.args
            )
        return True


logging.getLogger("uvicorn.access").addFilter(OcultarTokenDeVerificacao())


def identificador_conversa(contato: str | None) -> str:
    """Identificador curto (8 primeiros caracteres do SHA-256) derivado do contato, para logs. Nunca o número."""
    if not contato:
        return "-"
    return hashlib.sha256(str(contato).encode("utf-8")).hexdigest()[:8]


def mascarar_telefone(numero: str | None) -> str:
    """Mantém só os 4 últimos dígitos (o restante vira asteriscos)."""
    if not numero:
        return "-"
    numero = str(numero)
    return "*" * max(len(numero) - 4, 0) + numero[-4:]


def mascarar_numeros_em_texto(texto: str) -> str:
    """Mascara sequências longas de dígitos (telefones) em textos de erro, mantendo os 4 últimos."""
    return re.sub(r"\d{8,}", lambda m: mascarar_telefone(m.group(0)), str(texto))


def registrar_decisao(db, modulo: str, entrada: str, acao_tomada: str, 
                      ferramentas_usadas: list = None, confianca: float = 1.0, 
                      escalado: bool = False, contato: str | None = None):
    """
    Registra a decisão no Banco de Dados (Auditoria) e também no Log JSON (Monitoramento).
    """
    # 1. Log Estruturado no Console/Arquivo
    log_data = {
        "modulo": modulo,
        "entrada_chars": len(entrada),
        "acao_chars": len(acao_tomada),
        "ferramentas": ferramentas_usadas,
        "confianca": confianca
    }
    logger.info(f"Decisao tomada: {json.dumps(log_data)}")

    # 2. Persistência no Banco para o Dashboard
    try:
        decisao = LogDecisao(
            modulo=modulo,
            entrada=entrada,
            acao_tomada=acao_tomada,
            ferramentas_usadas=json.dumps(ferramentas_usadas) if ferramentas_usadas else None,
            confianca=confianca,
            escalado=escalado,
            contato=(str(contato)[:200] if contato else None),  # o remetente (vem do código, nunca do modelo)
        )
        db.add(decisao)
        db.commit()
    except Exception as e:
        logger.error(f"Erro ao salvar log no banco: {type(e).__name__}")