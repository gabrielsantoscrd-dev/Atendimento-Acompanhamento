# Guia para preencher a base de conhecimento

O assistente só afirma o que está escrito em `knowledge_base.md`. Se um assunto não estiver lá, ele diz que
não tem a informação e oferece chamar a equipe. Por isso, quanto mais completa a base, menos clientes são
encaminhados desnecessariamente.

## Regras de ouro
1. **Escreva só fatos verdadeiros e atuais.** O assistente repete o que está aqui como se fosse a palavra da empresa.
2. **Diga também o que NÃO existe.** "Não temos desconto à vista" e "Não aceitamos cheque" evitam que o cliente
   receba um "acho que sim". Sem a linha, o assistente responde "não tenho essa informação".
3. **Uma informação por linha**, com números exatos (preço, horário, prazo, parcelas).
4. **Não coloque dado sigiloso**: senha, dado de cliente, margem de lucro. Tudo aqui pode ser dito a um cliente.
5. **Agenda e vagas não entram aqui**: o assistente nunca confirma horário; ele anota o pedido e a equipe confirma.

## Checklist antes de usar
- [ ] Nome da empresa no título
- [ ] Horários (inclusive feriados) e endereço
- [ ] Todos os serviços com preço ou faixa
- [ ] Formas de pagamento: o que aceita e o que não aceita
- [ ] Descontos e pacotes (ou a frase de que não há)
- [ ] Como funciona o agendamento
- [ ] Política de cancelamento
- [ ] Pelo menos 5 perguntas frequentes reais
- [ ] Situações que devem chamar uma pessoa
- [ ] Todas as linhas que começam com `[` e a nota do topo foram removidas

## Como testar
Com a base salva, converse pelo simulador (sem a Meta):

    python -m scripts.simular_whatsapp --llm-real --base clientes/<cliente>/data/knowledge_base.md

Pergunte o horário, o preço de cada serviço, "aceita cartão?", "tem desconto?", "quero agendar" e algo que NÃO
está na base (a resposta correta é dizer que não tem a informação). Corrija a base onde o assistente errar ou
encaminhar à toa. A aplicação só sobe com a base preenchida (sem campos entre colchetes).
