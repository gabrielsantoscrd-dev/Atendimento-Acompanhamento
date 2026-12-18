"""
Popula o banco com dados fictícios de uma empresa de exemplo
(uma clínica de estética chamada "Clínica Vitalis"), para permitir
demonstração completa do sistema sem depender de dados reais.

Rode com: python -m src.db.seed_data
"""

from datetime import datetime, timedelta, timezone
import random

from src.db.connection import SessionLocal, init_db
from src.db.models import Lead, Atendimento, Despesa, Receita


def seed():
    init_db()
    db = SessionLocal()

    # evita duplicar dados se rodar mais de uma vez
    if db.query(Lead).count() > 0:
        print("Banco já populado. Nada a fazer.")
        db.close()
        return

    leads = [
        Lead(
            nome="Ana Beatriz",
            contato="ana.b@email.com",
            origem="whatsapp",
            necessidade="Quer agendar avaliação para limpeza de pele",
            orcamento_estimado="200-400",
            urgencia="media",
            status="qualificado",
            score_qualificacao=0.8,
            criado_em=datetime.now(timezone.utc) - timedelta(days=2),
        ),
        Lead(
            nome="Carlos Eduardo",
            contato="(11) 98888-1234",
            origem="site",
            necessidade="Dúvida sobre preço de pacote de sessões",
            orcamento_estimado=None,
            urgencia="baixa",
            status="novo",
            score_qualificacao=0.3,
            criado_em=datetime.now(timezone.utc) - timedelta(hours=5),
        ),
        Lead(
            nome="Fernanda Lima",
            contato="fernanda.lima@email.com",
            origem="indicação",
            necessidade="Quer saber sobre procedimento a laser, tem urgência",
            orcamento_estimado="1000+",
            urgencia="alta",
            status="qualificado",
            score_qualificacao=0.9,
            criado_em=datetime.now(timezone.utc) - timedelta(hours=1),
        ),
    ]
    db.add_all(leads)
    db.commit()

    atendimentos = [
        Atendimento(
            lead_id=leads[0].id,
            canal="whatsapp",
            pergunta="Qual o horário de funcionamento de vocês?",
            resposta="Funcionamos de segunda a sábado, das 9h às 19h.",
            resolvido_automaticamente=True,
            escalado_para_humano=False,
            confianca=0.95,
            criado_em=datetime.now(timezone.utc) - timedelta(days=2, hours=1),
        ),
        Atendimento(
            lead_id=leads[1].id,
            canal="site",
            pergunta="Vocês parcelam em quantas vezes?",
            resposta="Parcelamos em até 6x sem juros no cartão.",
            resolvido_automaticamente=True,
            escalado_para_humano=False,
            confianca=0.9,
            criado_em=datetime.now(timezone.utc) - timedelta(hours=4),
        ),
        Atendimento(
            lead_id=leads[2].id,
            canal="whatsapp",
            pergunta="Tenho uma condição de pele específica, é seguro fazer o procedimento?",
            resposta=None,
            resolvido_automaticamente=False,
            escalado_para_humano=True,
            confianca=0.35,
            criado_em=datetime.now(timezone.utc) - timedelta(minutes=40),
        ),
    ]
    db.add_all(atendimentos)

    # Adiciona receitas e despesas históricas distribuídas nos últimos 7 dias
    receitas = []
    despesas = []
    
    servicos = ["Limpeza de Pele", "Sessão de Massagem", "Pacote Botox", "Depilação a Laser", "Consulta Estética"]
    tipos_despesa = [("Insumos de Estética", "Insumos"), ("Conta de Luz", "Utilidades"), ("Anúncios Instagram", "Marketing"), ("Manutenção de Equipamento", "Manutenção")]

    agora = datetime.now(timezone.utc)

    for i in range(6, -1, -1):
        data_passada = agora - timedelta(days=i)
        
        # Gera de 1 a 4 receitas por dia
        for _ in range(random.randint(1, 4)):
            receitas.append(
                Receita(
                    descricao_original=f"Procedimento: {random.choice(servicos)}",
                    categoria="Estética",
                    valor=float(random.randint(180, 950)),
                    origem_lancamento=random.choice(["chat", "manual"]),
                    data_receita=data_passada - timedelta(hours=random.randint(1, 12))
                )
            )
        
        # Gera 0 ou 1 despesa por dia
        if random.random() > 0.3:
            desc, cat = random.choice(tipos_despesa)
            despesas.append(
                Despesa(
                    descricao_original=desc,
                    categoria=cat,
                    valor=float(random.randint(120, 700)),
                    data_despesa=data_passada,
                    confianca_categorizacao=0.95,
                )
            )

    db.add_all(receitas)
    db.add_all(despesas)
    db.commit()
    db.close()
    print(f"Banco populado com sucesso: {len(leads)} leads, {len(atendimentos)} atendimentos, {len(receitas)} receitas e {len(despesas)} despesas distribuídas nos últimos 7 dias.")


if __name__ == "__main__":
    seed()