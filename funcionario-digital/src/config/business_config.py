"""
Configuração central do negócio atendido pelo Funcionário Digital.

Ideia: pra trocar de cliente (durante a validação com o piloto, ou entre
clientes futuros), você só edita o .env e o data/knowledge_base.md —
não precisa tocar em código nos módulos.
"""

import os
from dotenv import load_dotenv

load_dotenv()

NOME_EMPRESA = os.getenv("BUSINESS_NAME", "Empresa Exemplo")
TOM_DE_VOZ = os.getenv("BUSINESS_TONE", "profissional e amigável")
RAMO = os.getenv("BUSINESS_INDUSTRY", "prestação de serviços")
CATEGORIAS_DESPESA = ["Insumos", "Utilidades", "Marketing", "Folha de pagamento", "Aluguel", "Outros"]
CATEGORIAS_RECEITA = ["Venda de serviço", "Venda de produto", "Contrato fechado", "Outros"]

# motivo e pergunta_original FIXOS do escalonamento de uma venda confirmada (aparece no painel)
MOTIVO_VENDA_CONFIRMADA = "venda confirmada, finalizar com o cliente"

# motivo FIXO do escalonamento de um pedido de agendamento (a equipe confirma o horário)
MOTIVO_AGENDAMENTO = "pedido de agendamento"

# resposta fixa para pedidos financeiros de quem não é o responsável (dono) pelo negócio
MENSAGEM_FINANCEIRO_SOMENTE_RESPONSAVEL = (
    "Assuntos financeiros são tratados só com o responsável pelo negócio. "
    "Posso ajudar com serviços, preços, horários e agendamentos."
)

# texto que substitui dados pessoais anonimizados pela retenção (nome, contato e pergunta)
TEXTO_REMOVIDO = "[removido]"

# resposta fixa para mensagens do WhatsApp que não são texto (áudio, imagem etc.): não chama a IA
MENSAGEM_APENAS_TEXTO = (
    "Por enquanto só consigo ler mensagens de texto. Pode escrever sua dúvida por aqui? 🙂 "
    "Se for uma emergência, ligue para o SAMU (192)."
)

# emergência de saúde (detectada no código, sem IA): resposta fixa e motivo FIXO do escalonamento
MOTIVO_EMERGENCIA = "possível emergência de saúde, contatar o cliente com urgência"
MENSAGEM_EMERGENCIA = (
    "Isso pode ser uma emergência. Procure agora um pronto-socorro ou ligue para o SAMU (192). "
    "Já avisei nossa equipe para falar com você assim que possível."
)

# crise emocional / risco de autoagressão (detectada no código, sem IA): CVV 188 é gratuito e funciona 24 h no Brasil
MOTIVO_CRISE = "possível risco de autoagressão, contatar o cliente com urgência"
MENSAGEM_CRISE = (
    "Sinto muito que você esteja passando por isso, e você não precisa enfrentar isso sozinho(a). "
    "Ligue agora para o CVV, no 188 (gratuito, 24 horas), ou, se estiver em perigo imediato, para o SAMU (192). "
    "Já avisei nossa equipe para falar com você assim que possível."
)

# pedido do cliente para falar com uma PESSOA (detectado no código, sem IA): escalonamento comum e resposta fixa
MOTIVO_PEDIDO_DE_PESSOA = "pedido de pessoa"
MENSAGEM_PEDIDO_DE_PESSOA = "Combinado! Já avisei nossa equipe. Uma pessoa vai te responder por aqui assim que possível."

# a IA PROMETEU encaminhar ou atualizar sem chamar a ferramenta: o código executa o escalonamento (ação prometida = ação executada)
MOTIVO_ENCAMINHAMENTO_PROMETIDO = "encaminhamento prometido pela IA"

# teto DIÁRIO de respostas (por contato e por instância): ao passar do limite, uma única resposta fixa por contato no dia
# e um escalonamento comum com motivo fixo; depois disso, silêncio até o dia seguinte (emergência e crise nunca são bloqueadas)
MENSAGEM_LIMITE_DIARIO = (
    "Recebi suas mensagens. Para não sobrecarregar o atendimento, uma pessoa da nossa equipe vai continuar com você."
)
MOTIVO_LIMITE_DIARIO = "limite diário de mensagens"
MOTIVO_LIMITE_DIARIO_INSTANCIA = "limite diário de mensagens da instância"

# urgência envolvendo só um ANIMAL (detectada no código, sem IA): nunca a mensagem do SAMU nem o alerta de emergência
# de saúde. O escalonamento e o alerta ao dono são os COMUNS; o motivo gravado é o texto abaixo.
MOTIVO_URGENCIA_ANIMAL = "urgência com um animal, contatar o cliente"
MENSAGEM_URGENCIA_ANIMAL = (
    "Isso parece urgente. Já avisei nossa equipe para falar com você assim que possível. "
    "Se o animal estiver em risco, procure um veterinário agora."
)
