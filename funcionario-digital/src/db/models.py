"""
Modelos de banco de dados do Funcionário Digital.
"""
from sqlalchemy import (
    Column, Integer, String, Float, Text, DateTime, Boolean, ForeignKey
)
from sqlalchemy.orm import relationship, declarative_base
from datetime import datetime, timezone

def func_agora():
    """Garante data com fuso horário UTC."""
    return datetime.now(timezone.utc)

Base = declarative_base()

class Lead(Base):
    __tablename__ = "leads"
    id = Column(Integer, primary_key=True)
    nome = Column(String(200))
    contato = Column(String(200))
    origem = Column(String(100))
    campanha = Column(String(200), nullable=True)
    necessidade = Column(Text, nullable=True)
    orcamento_estimado = Column(String(100), nullable=True)
    urgencia = Column(String(50), nullable=True)
    status = Column(String(50), default="novo")
    score_qualificacao = Column(Float, nullable=True)
    criado_em = Column(DateTime, default=func_agora)
    ultimo_contato_em = Column(DateTime, default=func_agora)
    follow_ups_enviados = Column(Integer, default=0)

    atendimentos = relationship("Atendimento", back_populates="lead")
    receitas = relationship("Receita", back_populates="lead")

class Atendimento(Base):
    __tablename__ = "atendimentos"
    id = Column(Integer, primary_key=True)
    lead_id = Column(Integer, ForeignKey("leads.id"), nullable=True)
    canal = Column(String(50))
    pergunta = Column(Text)
    motivo = Column(String(100), nullable=True)  # motivo do escalonamento (truncado a 100 caracteres)
    contato = Column(String(200), nullable=True, index=True)  # REMETENTE (vem do código, nunca do modelo); nulo antes da migração 0004
    resposta = Column(Text, nullable=True)
    resolvido_automaticamente = Column(Boolean, default=False)
    escalado_para_humano = Column(Boolean, default=False)
    confianca = Column(Float, nullable=True)
    criado_em = Column(DateTime, default=func_agora)
    lead = relationship("Lead", back_populates="atendimentos")

class Despesa(Base):
    __tablename__ = "despesas"
    id = Column(Integer, primary_key=True)
    descricao_original = Column(Text)
    categoria = Column(String(100), nullable=True)
    valor = Column(Float, nullable=True)
    data_despesa = Column(DateTime, nullable=True)
    confianca_categorizacao = Column(Float, nullable=True)
    origem_lancamento = Column(String(20), default="chat")
    criado_em = Column(DateTime, default=func_agora)

class Receita(Base):
    __tablename__ = "receitas"
    id = Column(Integer, primary_key=True)
    lead_id = Column(Integer, ForeignKey("leads.id"), nullable=True)
    descricao_original = Column(Text)
    categoria = Column(String(100), nullable=True)
    valor = Column(Float, nullable=True)
    data_receita = Column(DateTime, nullable=True)
    confianca_categorizacao = Column(Float, nullable=True)
    origem_lancamento = Column(String(20), default="chat")
    status = Column(String(20), default="confirmado") # "confirmado" ou "pendente"
    criado_em = Column(DateTime, default=func_agora)
    lead = relationship("Lead", back_populates="receitas")

class LogDecisao(Base):
    __tablename__ = "logs_decisao"
    id = Column(Integer, primary_key=True)
    modulo = Column(String(50))
    entrada = Column(Text)
    acao_tomada = Column(Text)
    ferramentas_usadas = Column(Text, nullable=True)
    escalado = Column(Boolean, default=False)
    confianca = Column(Float, nullable=True)
    criado_em = Column(DateTime, default=func_agora)
    contato = Column(String(200), nullable=True, index=True)  # REMETENTE (vem do código, nunca do modelo); nulo antes da migração 0004

class WebhookProcessado(Base):
    __tablename__ = "webhooks_processados"
    id = Column(Integer, primary_key=True)
    mensagem_id = Column(String(200), unique=True, index=True)
    processado_em = Column(DateTime, default=func_agora)

class MensagemConversa(Base):
    __tablename__ = "mensagens_conversas"
    id = Column(Integer, primary_key=True)
    contato = Column(String(200), index=True)
    role = Column(String(50))
    conteudo = Column(Text)
    criado_em = Column(DateTime, default=func_agora)


class WhatsAppEvento(Base):
    """Caixa de entrada do webhook do WhatsApp: uma linha por mensagem recebida (wamid único)."""
    __tablename__ = "whatsapp_eventos"
    id = Column(Integer, primary_key=True)
    wamid = Column(String(200), unique=True, index=True, nullable=False)
    contato = Column(String(200), nullable=False)
    tipo = Column(String(50))
    texto = Column(Text, nullable=True)  # anulado quando o evento é concluído
    enviado_em = Column(DateTime)  # timestamp da Meta (UTC)
    recebido_em = Column(DateTime, default=func_agora)
    # 'pendente', 'processando', 'a_enviar', 'concluido' ou 'erro'
    status = Column(String(20), default="pendente", index=True)
    tentativas_processamento = Column(Integer, default=0)
    tentativas_envio = Column(Integer, default=0)
    resposta = Column(Text, nullable=True)  # anulada quando o evento é concluído
    erro_tipo = Column(String(100), nullable=True)  # só o NOME da exceção, nunca a mensagem


class Contato(Base):
    """Ficha curta do contato (mantida por código a cada mensagem processada; sem texto de mensagem)."""
    __tablename__ = "contatos"
    id = Column(Integer, primary_key=True)
    contato = Column(String(200), unique=True, index=True, nullable=False)  # como vem do webhook
    nome = Column(String(60), nullable=True)
    assunto = Column(String(20), nullable=True)  # horario, preco, pagamento, agendamento, venda, reclamacao, emergencia, crise, outro
    situacao = Column(String(30), default="sem_pendencia", nullable=False)  # sem_pendencia, agendamento_solicitado, venda_confirmada, aguardando_pessoa
    detalhe = Column(String(80), nullable=True)  # nunca preenchido para emergência e crise
    primeiro_contato_em = Column(DateTime, default=func_agora)
    ultimo_contato_em = Column(DateTime, default=func_agora)
    conversas = Column(Integer, default=1)
    atualizado_em = Column(DateTime, default=func_agora)
