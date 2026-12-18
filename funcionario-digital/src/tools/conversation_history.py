import os
import json
import redis
from datetime import datetime, timedelta, timezone # adicione timezone
from src.db.models import MensagemConversa
from src.logs.logger import logger

LIMITE_MENSAGENS_HISTORICO = 12


def _criar_cliente_redis():
    """Cria o cliente Redis só se REDIS_HOST estiver definida e não vazia; sem ela o histórico usa só o banco."""
    host = os.getenv("REDIS_HOST", "").strip()
    if not host:
        return None
    try:
        return redis.Redis(
            host=host,
            port=int(os.getenv("REDIS_PORT", 6379)),
            db=0,
            decode_responses=True,
            socket_timeout=1
        )
    except Exception as exc:
        logger.warning(f"Redis não pôde ser configurado ({type(exc).__name__}); usando só o banco.")
        return None


_redis_client = _criar_cliente_redis()

def carregar_historico(db, contato: str) -> list[dict]:
    """Retorna o histórico recente, tentando Redis primeiro e DB como fallback."""
    if not contato:
        return []

    # 1. Tentar Redis (Ordem cronológica: antigo -> novo)
    if _redis_client:
        try:
            cache = _redis_client.lrange(f"chat:{contato}", 0, -1)
            if cache:
                return [json.loads(m) for m in cache]
        except Exception as exc:
            logger.warning(f"Redis indisponível na leitura do histórico ({type(exc).__name__}); usando o banco.")

    # 2. Fallback para Banco de Dados
    if not db:
        return []

    try:
        registros = (
            db.query(MensagemConversa)
            .filter(MensagemConversa.contato == contato)
            .order_by(MensagemConversa.criado_em.desc(), MensagemConversa.id.desc())
            .limit(LIMITE_MENSAGENS_HISTORICO)
            .all()
        )
        registros.reverse() # DB traz desc, invertemos para cronológico
        return [{"role": r.role, "content": r.conteudo} for r in registros]
    except Exception:
        return []

def salvar_turno(db, contato: str, role: str, conteudo: str) -> None:
    """Salva no DB e atualiza o cache no Redis."""
    if not contato or not conteudo:
        return

    # 1. Salvar no Banco de Dados (Persistência)
    if db:
        try:
            turno = MensagemConversa(contato=contato, role=role, conteudo=conteudo)
            db.add(turno)
            db.commit()
        except Exception:
            db.rollback()

    # 2. Atualizar Redis (Cache rápido)
    if _redis_client:
        try:
            item = json.dumps({"role": role, "content": conteudo})
            _redis_client.rpush(f"chat:{contato}", item)
            # Mantém apenas as últimas N mensagens
            _redis_client.ltrim(f"chat:{contato}", -LIMITE_MENSAGENS_HISTORICO, -1)
            _redis_client.expire(f"chat:{contato}", 86400)
        except Exception as exc:
            logger.warning(f"Redis indisponível na gravação do histórico ({type(exc).__name__}).")

def ultima_mensagem_recebida_em(db, contato: str) -> datetime | None:
    """criado_em da última mensagem do USUÁRIO desse contato (None se não houver); base da janela de 24 h."""
    if not db or not contato:
        return None
    try:
        registro = (
            db.query(MensagemConversa.criado_em)
            .filter(MensagemConversa.contato == contato, MensagemConversa.role == "user")
            .order_by(MensagemConversa.criado_em.desc(), MensagemConversa.id.desc())
            .first()
        )
        return registro[0] if registro else None
    except Exception as exc:
        logger.warning(f"Não foi possível consultar a última mensagem recebida ({type(exc).__name__}).")
        return None


def contar_mensagens_recentes(db, contato: str, segundos: int = 60) -> int:
    """Conta mensagens do usuário para rate limit (tenta DB, depois Redis)."""
    if not contato:
        return 0
    
    # 1. Se tiver DB, usa a precisão do timestamp do banco
    if db:
        try:
            limite = datetime.now(timezone.utc) - timedelta(seconds=segundos)
            return db.query(MensagemConversa).filter(
                MensagemConversa.contato == contato,
                MensagemConversa.role == "user",
                MensagemConversa.criado_em >= limite,
            ).count()
        except Exception:
            pass

    # 2. Se não tiver DB (como nos testes), conta no Redis
    if _redis_client:
        try:
            cache = _redis_client.lrange(f"chat:{contato}", 0, -1)
            msgs = [json.loads(m) for m in cache]
            return sum(1 for m in msgs if m.get("role") == "user")
        except Exception as exc:
            logger.warning(f"Redis indisponível na contagem de mensagens ({type(exc).__name__}).")

    return 0