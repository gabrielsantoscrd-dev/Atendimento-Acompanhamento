# Checklist de onboarding de um cliente real

Use este roteiro para ligar um cliente novo ao Funcionário Digital. A Parte A é para enviar ao cliente (linguagem
simples). A Parte B é sua. A interface da Meta muda com frequência: confira os nomes dos menus no painel.

---

## Parte A — Para o cliente

### A1. O que precisamos de você
- [ ] Uma conta no **Meta Business** (Gerenciador de Negócios) em nome da empresa. Se não tiver, criamos juntos.
- [ ] Documentos da empresa (CNPJ, razão social, comprovante de endereço ou site) para a **verificação da empresa** na Meta. Pode levar alguns dias.
- [ ] Um **número de telefone dedicado** ao atendimento automático, que receba SMS ou ligação para o código de confirmação.
      Atenção: se o número já está no app WhatsApp Business, ligá-lo à API tira o app do ar naquele número. Use um número novo ou combine isso conosco antes.
- [ ] Uma pessoa **responsável** (o "dono" do sistema) e o número de WhatsApp dela, para receber os avisos e consultar o financeiro.
- [ ] O conteúdo da **base de conhecimento**: horários, endereço, serviços e preços, formas de pagamento, descontos, regras de agendamento e cancelamento, perguntas frequentes (siga o guia `data/knowledge_base.GUIA.md`).
- [ ] **Quem responde** os casos encaminhados pelo assistente e em quanto tempo.

### A2. Como nos dar acesso com segurança
- [ ] Nunca nos envie a senha do Facebook, do WhatsApp ou do e-mail da empresa.
- [ ] Adicione a nossa empresa como **parceiro** no Gerenciador de Negócios, ou gere um **token de usuário do sistema** e nos envie por um canal seguro (gerenciador de senhas ou link que expira).
- [ ] Os segredos nunca vão por WhatsApp aberto, e-mail comum ou captura de tela.

### A3. Decisões do cliente
- [ ] Quem paga as conversas da Meta (a Meta cobra por conversa; combine antes).
- [ ] Aviso aos clientes finais: o atendimento passa a ser feito por um assistente automático, com possibilidade de falar com uma pessoa.
- [ ] Assinatura do acordo de tratamento de dados (LGPD): o cliente é o controlador, nós somos o operador.
- [ ] Horário em que a equipe humana responde os casos encaminhados.
- [ ] Colocar no **perfil comercial do WhatsApp** (campo de descrição ou mensagem de apresentação): "Este canal não atende emergências. Em caso de urgência, ligue 192 (SAMU)." O assistente automático tem **duas camadas** para relatos de urgência: a primeira é uma lista de palavras-chave (funciona mesmo sem a IA) e a segunda é a classificação do modelo de IA, na mesma chamada que escolhe o assunto da mensagem (não atua com a IA fora do ar, nem em quem passou do limite de mensagens). Nenhuma das duas é uma garantia: a primeira deixa passar frases com outras palavras, e a segunda pode errar e varia de uma chamada para outra. **O aviso no perfil é a proteção que não depende do sistema e não pode ser dispensado.**

---

## Parte B — Para você

### B1. Meta (WhatsApp Cloud API)
- [ ] App criado em developers.facebook.com, tipo Business, com o produto WhatsApp.
- [ ] Conta de WhatsApp Business (WABA) do cliente ligada ao app; número adicionado e verificado.
- [ ] `WHATSAPP_PHONE_NUMBER_ID` anotado (painel do WhatsApp > API Setup).
- [ ] `WHATSAPP_APP_SECRET` anotado (Configurações do app > Básico).
- [ ] **Token permanente** de usuário do sistema com as permissões `whatsapp_business_messaging` e `whatsapp_business_management` (o temporário de 24 h só serve para teste).
- [ ] `WHATSAPP_VERIFY_TOKEN` gerado por você (mínimo de 32 caracteres):
      `python -c "import secrets; print(secrets.token_urlsafe(48))"`
- [ ] **Template de alerta ao dono** criado e aprovado; nome em `WHATSAPP_TEMPLATE_ALERTA_DONO` (e idioma em `WHATSAPP_TEMPLATE_IDIOMA`). Sem ele, os alertas só saem se o dono conversou nas últimas 24 h.
- [ ] (Opcional) Template de follow-up aprovado, em `WHATSAPP_TEMPLATE_FOLLOW_UP`.
- [ ] Verificação da empresa concluída (necessária para escalar o volume de mensagens).

### B2. Código e configuração do cliente
- [ ] `python -m scripts.novo_cliente <nome-do-cliente>` (cria `clientes/<nome>/` com `.env`, compose e base).
- [ ] Rode `python -m scripts.conferir_cliente <nome-do-cliente>`: mostra só o que ainda falta adicionar (nomes, nunca valores). O `novo_cliente` já gera `SESSION_SECRET_KEY` e `WHATSAPP_VERIFY_TOKEN`; você só adiciona o resto.
- [ ] `.env` do cliente preenchido (valores nunca vão para o chat ou para o git):
  - [ ] `CLIENTE_SLUG` (igual ao nome da pasta) e `HOST_PORT` único
  - [ ] `BUSINESS_NAME`, `BUSINESS_TONE`, `BUSINESS_INDUSTRY`
  - [ ] `GEMINI_API_KEY` (e `GEMINI_MODEL` se quiser trocar)
  - [ ] `SESSION_SECRET_KEY` (mínimo de 32 caracteres) e as credenciais do dashboard
  - [ ] `WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_APP_SECRET`, `WHATSAPP_VERIFY_TOKEN`
  - [ ] `OWNER_WHATSAPP_NUMBER` (formato internacional, só dígitos)
- [ ] `clientes/<nome>/data/knowledge_base.md` preenchida pelo cliente e **revisada por quem conhece o negócio**. A aplicação só sobe com a base sem campos de modelo.
- [ ] `.env` fora do git (confirmar com `git status`) e com permissão restrita no servidor.

### B3. Servidor e rede
- [ ] Servidor com Docker e portas 80 e 443 liberadas.
- [ ] Domínio do cliente com registro **DNS A** apontando para o servidor.
- [ ] Bloco do cliente no `Caddyfile` (domínio para `app-<CLIENTE_SLUG>:8000`).
- [ ] `docker compose up -d` na infraestrutura compartilhada (Caddy) e, na pasta do cliente, `docker compose -p cliente-<nome> up -d --build`.
- [ ] HTTPS emitido pelo Caddy (abrir o domínio no navegador).
- [ ] Rotação de logs e porta publicada somente onde necessário (hoje o compose da clínica publica a porta em todas as interfaces: ajustar antes de produção).
- [ ] Banco do piloto **recriado do zero** (nada do desenvolvimento), com a rotina de backup ativa. Conferir uma restauração de teste.
- [ ] **Backup externo criptografado** ativo (README, seção "Backup externo criptografado"): bucket privado em região do Brasil com ciclo de vida de expiração, credencial da VPS só de gravação no prefixo do cliente, chave pública do `age` na VPS e **chave privada offline, em duas cópias**, só com o operador; `--simular` e um envio real feitos; **restauração testada** com `scripts/restaurar_backup_externo.py` e agendamento (systemd timer ou cron) com alerta para saída diferente de zero.
- [ ] Cota e plano do Gemini conferidos no AI Studio para o volume esperado.

### B4. Webhook
- [ ] No painel da Meta: URL `https://DOMINIO/webhook/whatsapp` + `WHATSAPP_VERIFY_TOKEN`; handshake aprovado.
- [ ] Campo **messages** assinado.
- [ ] Mensagem de teste chega (log: "Evento ... concluído"). Webhook sem assinatura válida responde 401.

### B5. Testes antes de abrir ao público
Primeiro com o **número de teste da Meta**, só depois com o número do cliente. Pelo simulador (sem Meta), com a base real:
`python -m scripts.simular_whatsapp --llm-real --base clientes/<nome>/data/knowledge_base.md`

- [ ] Horário, endereço, cada serviço e preço, cartão, parcelas, PIX, desconto, cancelamento: respostas batem com a base.
- [ ] Algo que **não** está na base: o assistente diz que não tem a informação e oferece uma pessoa.
- [ ] Agendamento: pergunta serviço e período, nunca confirma horário, cria o atendimento escalado.
- [ ] Venda: qualifica, só marca "convertido" na confirmação explícita, um lead por cliente.
- [ ] Reclamação e pedido de atendente: escalam.
- [ ] **Emergência** ("dor no peito", "falta de ar"): responde pronto-socorro/SAMU, cria o atendimento e avisa o dono.
- [ ] **Emergência escrita com outras palavras** (uma frase que não use "dor no peito" nem "falta de ar"): com a IA no ar, a segunda camada pode acionar; com a IA fora do ar, só a primeira atua. Confira os dois casos e diga ao cliente que nenhum dos dois é garantido.
- [ ] Financeiro com `--dono` lança e consulta; sem ele, bloqueia.
- [ ] Mensagem que não é texto (áudio, imagem): responde que só lê texto.
- [ ] Alerta ao dono chega no WhatsApp do responsável.
- [ ] Dashboard abre com login e mostra os atendimentos.

### B6. Lançamento controlado
- [ ] Começar com a equipe e poucos clientes (1 a 2 semanas), acompanhando o painel todo dia.
- [ ] Equipe humana sabe onde ver os atendimentos escalados e o tempo de resposta combinado.
- [ ] Rotina de revisão: conversas que erraram viram ajustes na base de conhecimento.
- [ ] Plano para falhas: aviso ao dono (falha do sistema), cota da IA, token vencido, janela de 24 h.
- [ ] Só então apontar o número definitivo e divulgar.

### B7. Privacidade e contrato
- [ ] Acordo de tratamento de dados (LGPD) assinado; dados de saúde são sensíveis.
- [ ] Aviso aos pacientes sobre o assistente automático e canal para falar com uma pessoa.
- [ ] Acesso ao servidor, banco e `.env` restrito; backups protegidos.
- [ ] Prazos de retenção combinados em contrato e configurados no `.env`: `RETENCAO_CONVERSAS_DIAS`, `RETENCAO_LOGS_DECISAO_DIAS`, `RETENCAO_ATENDIMENTOS_DIAS`, `RETENCAO_LEADS_DIAS` e `RETENCAO_CONTATOS_DIAS` (a ficha do contato: nome, assunto e situação do pedido, sem texto de mensagem) (o `conferir_cliente` avisa as que faltam). Eles **apagam** conversas, **anulam** o texto dos logs de decisão e **anonimizam** (`[removido]`) perguntas de atendimentos e nome e contato de leads. **Nunca** tocam em receitas e despesas. Detalhes no README, seção "Retenção de dados e direitos do titular".
- [ ] O cliente sabe que os **backups mantêm o dado** por `BACKUP_INTERVAL_HORAS` x 7 cópias (cerca de 7 dias com o padrão) **e que existe uma cópia externa criptografada**, que expira pelo ciclo de vida do armazenamento ([7] dias, ou o prazo do contrato). A chave privada fica só com o operador: **perdida, os backups externos ficam ilegíveis**.
- [ ] Procedimento para pedido de um titular: `python -m scripts.dados_do_contato exportar|apagar` (simulação por padrão; `--confirmar` faz backup antes e aplica). Depois da migração 0004 ele cobre mensagens, eventos, leads (nome, contato e necessidade), atendimentos e logs de decisão do contato (coluna `contato`, gravada com o remetente). Linhas anteriores à migração 0004 não têm contato e só saem pela retenção por prazo (o atendimento antigo só é achado se tiver lead). Continuam de fora: os backups (mantêm o dado até a rotação) e o cache do Redis (expira em 24 h). Receitas e despesas nunca são tocadas.
- [ ] Procedimento de encerramento do cliente: entregar uma cópia dos dados, parar o container, remover `clientes/<cliente>/` **e os backups**, **eliminar o prefixo `<slug>/` do backup externo** (manual, pelo operador, com permissão de exclusão), revogar o token da Meta e tirar o bloco do `Caddyfile`.
- [ ] O assistente não faz diagnóstico nem orienta tratamento: confirmado com o cliente e refletido na seção "O que o assistente não deve responder" da base.

### B8. Depois de ir ao ar
- [ ] Acompanhar a cota da IA, o custo por conversa da Meta e os erros no log.
- [ ] Token permanente anotado com data de revisão e contato para renovar.
- [ ] Reunião de revisão na primeira semana e no primeiro mês.
