# Funcionário Digital

Assistente digital que automatiza tarefas de **atendimento**, **vendas** e
**financeiro** para uma pequena empresa, usando o Google Gemini com
function calling (tool use) para agir sobre um banco de dados real.

Projeto de portfólio — construído com uma empresa fictícia de exemplo
("Clínica Vitalis") para demonstrar o funcionamento de ponta a ponta.

## Como funciona

1. Uma mensagem chega (via API, ou simulando um canal como WhatsApp)
2. O **router** (`src/core/router.py`) classifica a mensagem: atendimento, vendas ou financeiro
3. O **agente** (`src/core/agent.py`) despacha para o módulo certo
4. O módulo chama o modelo (Gemini) com as ferramentas disponíveis (consultar base de
   conhecimento, registrar lead, categorizar despesa, escalar para humano)
5. Toda decisão é registrada em log (`LogDecisao`) para auditoria e métricas

```
Mensagem → Router (classifica) → Módulo (atendimento/vendas/financeiro)
              → O modelo decide se responde direto ou chama uma tool
              → Tool executa ação no banco (SQLite)
              → Resposta final + log da decisão
```

## Como rodar

### 1. Instalar dependências

```bash
pip install -r requirements.txt
```

### 2. Configurar variáveis de ambiente

```bash
cp .env.example .env
# edite .env e coloque sua GEMINI_API_KEY (criada no Google AI Studio);
# para testar sem chave e sem custo, use LLM_MOCK=true
```

### 3. Conectar o WhatsApp (Cloud API da Meta)

O projeto usa a [WhatsApp Cloud API](https://developers.facebook.com/docs/whatsapp/cloud-api) oficial da Meta:
as mensagens chegam por webhook e as respostas saem pela Graph API.

1. No painel da Meta (app com o produto WhatsApp), copie o **Phone number ID** e gere um token de
   **usuário do sistema** (o token de teste do painel expira). Copie também a **Chave secreta do app**
   (Configurações do app > Básico).
2. No `.env`, preencha `WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_APP_SECRET` e
   `WHATSAPP_VERIFY_TOKEN` (um texto que você escolhe, com no mínimo 32 caracteres), além de
   `OWNER_WHATSAPP_NUMBER` (o número do dono, que recebe os alertas e é o único que usa o financeiro).
   Os valores reais nunca são versionados.
3. Exponha a API com HTTPS público (em produção, o Caddy; localmente, [ngrok](https://ngrok.com) ou similar).
4. No painel da Meta, em WhatsApp > Configuração, cadastre o webhook:
   - URL de callback: `https://SEU_DOMINIO/webhook/whatsapp`
   - Verify token: o mesmo valor de `WHATSAPP_VERIFY_TOKEN`
   - Assine o campo **messages**.
5. Para alertas ao dono fora da janela de 24 h e para o follow-up, crie e aprove os templates na Meta e informe
   os nomes em `WHATSAPP_TEMPLATE_ALERTA_DONO` e `WHATSAPP_TEMPLATE_FOLLOW_UP` (veja o `.env.example`).

Pronto: as mensagens recebidas passam pelo Funcionário Digital e a resposta é enviada de volta
automaticamente. Webhooks sem assinatura válida são recusados (HTTP 401).

**Sem credenciais da Meta?** Dá para conversar com o Funcionário Digital pelo mesmo caminho do WhatsApp
(webhook com assinatura, caixa de entrada e trabalhador), com banco temporário e o envio impresso na tela:

```bash
python -m scripts.simular_whatsapp               # conversa interativa, IA simulada (sem custo)
python -m scripts.simular_whatsapp --llm-real    # com o modelo real (usa a GEMINI_API_KEY do .env)
python -m scripts.simular_whatsapp --dono        # o número simulado é o do dono (libera o financeiro)
```

### 4. Rodar a API

```bash
uvicorn src.api.main:app --reload
```

A documentação interativa (`/docs`, `/redoc` e `/openapi.json`) fica **desativada
por padrão**. Para usá-la localmente, defina `ENABLE_DOCS=true` no `.env` e acesse
`http://localhost:8000/docs`.

### 5. Rodar os testes

```bash
pip install -r requirements-dev.txt   # inclui as dependências do projeto + pytest
pytest tests/ -v
```

### Dados de demonstração (seed)

O script `python -m src.db.seed_data` popula o banco com dados fictícios (Clínica Vitalis).
**Somente demonstração local, nunca em banco de cliente.** Ele não faz parte da instalação e
nunca roda automaticamente.

## Exemplos de uso

**Envio de mensagens por HTTP:** não disponível nesta versão. As mensagens chegam pelo
webhook do WhatsApp.

**Relatório semanal** (use o usuário e a senha do dashboard):
```bash
curl -u "USUARIO:SENHA" http://localhost:8000/relatorio/semanal
```

## Módulo de Marketing

Rastreia de onde vêm os leads (canal e campanha) e gera relatório de conversão por canal.

**Relatório por canal:**
```bash
curl -u "USUARIO:SENHA" http://localhost:8000/marketing/relatorio/canal
```

**Relatório por campanha** e **follow-up automático** (reengajamento de leads): não
disponíveis nesta versão.

## Checklist para validar com o primeiro cliente

> Roteiro completo para ligar um cliente real (acessos, Meta, servidor, testes, LGPD): `ONBOARDING_CLIENTE.md`.
> Para ver o que ainda falta adicionar no `.env` e na base de um cliente: `python -m scripts.conferir_cliente <nome-do-cliente>`.

Quando você definir o cliente piloto, siga esta ordem:

1. **Configurar o negócio** — edite no `.env`: `BUSINESS_NAME`, `BUSINESS_TONE`,
   `BUSINESS_INDUSTRY`
2. **Preencher a base de conhecimento** — copie `data/knowledge_base.TEMPLATE.md`
   para `data/knowledge_base.md` e preencha com os dados reais (horários,
   serviços, preços, políticas). Use `data/knowledge_base.exemplo.md` como
   referência de formato e siga `data/knowledge_base.GUIA.md` (regras, checklist
   e como testar a base pelo simulador, sem a Meta).
3. **Rodar o teste de fluxo completo** para validar as respostas antes de ir
   pro ar:
   ```bash
   python -m scripts.testar_fluxo_completo
   ```
   Ajuste os prompts em `src/modules/*/prompts.py` se as respostas não
   ficarem no tom certo.
4. **Conectar o WhatsApp** — siga a seção 3 acima (Cloud API da Meta)
5. **Acompanhar pelo dashboard** — `http://localhost:8000/dashboard` mostra
   métricas da semana, atendimentos escalados e leads gerados, sem precisar
   mexer no banco ou no Swagger

## Dashboard

Depois de rodar a API, acesse `http://localhost:8000/dashboard` para ver
um resumo visual: atendimentos, taxa de resolução automática, leads
recentes e despesas por categoria. Útil pra mostrar resultado pro cliente
sem expor nada técnico.

**Acesso protegido:** o dashboard tem sua própria tela de login (com a
identidade visual do produto, não o popup genérico do navegador). Configure
no `.env`:
```
DASHBOARD_USER=admin
DASHBOARD_PASSWORD=uma-senha-forte-e-unica-por-cliente
SESSION_SECRET_KEY=chave-gerada-com-o-comando-abaixo
```
Gere a `SESSION_SECRET_KEY` com:
```bash
python -c "import secrets; print(secrets.token_hex(32))"
```
Sem `DASHBOARD_USER`/`DASHBOARD_PASSWORD` definidos, o dashboard fica
**bloqueado por padrão** (erro claro em vez de ficar aberto por engano). Use
uma senha diferente para cada cliente/instalação — nunca reutilize a mesma
senha entre clientes. A sessão dura até o cliente sair (`/logout`) ou o
cookie expirar.

**Bloqueio por tentativas:** após 5 senhas incorretas (no login por formulário ou no
Basic Auth) o IP fica bloqueado por 15 minutos. O contador é **em memória**: zera
quando o servidor reinicia e não é compartilhado entre instâncias. O IP vem apenas de
`client.host`; o cabeçalho `X-Forwarded-For` enviado pelo cliente é ignorado. Atrás de
proxy reverso (Caddy), defina `FORWARDED_ALLOW_IPS` com o endereço do proxy para que o
uvicorn use o IP real do visitante; sem a variável, nenhum proxy é confiável e todos
os acessos via proxy compartilham o mesmo contador.

Os endpoints usados por script (`/relatorio/semanal`, `/marketing/relatorio/canal`)
continuam com HTTP Basic Auth — mais simples de chamar via `curl`:
```bash
curl -u "USUARIO:SENHA" http://localhost:8000/relatorio/semanal
```

## Notificações ao dono do negócio

Configure `OWNER_WHATSAPP_NUMBER` no `.env` (formato internacional, ex:
`5511999999999`) para receber um aviso automático via WhatsApp quando:
- Um atendimento é escalado para humano (reclamação, questão sensível, etc.)
- O sistema encontra uma falha inesperada ao processar uma mensagem

**Trava de emergência** (`src/core/emergencia.py`): detecta, no código e sem IA, três tipos de mensagem. O atendimento
é registrado como escalado, o dono é avisado e o cliente recebe uma mensagem fixa. Funciona mesmo com a IA fora do ar
ou com o limite de mensagens atingido.

- **Urgência de saúde** (mensagem do pronto-socorro/SAMU 192). Há dois grupos de gatilhos:
  - *Específicos, acionam sozinhos:* dor ou aperto no peito, falta de ar, "não consigo respirar", desmaio,
    desacordado/a, inconsciente, sangramento intenso, convulsão, overdose, envenenamento, engasgo, "ficou roxo/azul",
    "passando mal" junto de sinal de gravidade (suando frio, pálido, roxo), uma pessoa que "não respira" / "não está
    respirando", dor no braço esquerdo, na mandíbula ou no queixo junto de "suando frio", "falta de ar" ou "enjoo"
    (suspeita de infarto, `S26`), e infarto, AVC e derrame.
  - *Ambíguos, só com pessoa e sinal de gravidade na mesma frase:* "caiu", "não responde" e "não acorda" (pessoa =
    mãe, pai, filho, avó, marido, bebê, ele, ela etc., até 4 palavras antes; "não responde" inclui "não me responde"
    e "não está respondendo"). Sinais de gravidade: desmaiou, desacordado/a, inconsciente, "não respira", "não se
    mexe", "no chão", "sem reação", sangrando, "bateu a cabeça", roxo, pálido/a, "está azul/azulado/a", gelado/a,
    "sem resposta", "chamo e", "chamei e", "chamando e", "sacudi", "balancei". "no chão" NÃO conta quando a frase
    fala de riso ("de tanto rir", risada, gargalhada). "caiu" também aciona junto de "não responde" ou "não acorda";
    "não responde" e "não acorda" também acionam com um marcador de tempo: "acabou de", "agora mesmo", "neste
    momento", "há alguns minutos" ou "faz uns minutos". **"agora" sozinho NÃO basta** ("meu filho não responde
    agora no chat"). Assim "a ligação caiu", "meu filho não responde minhas mensagens" e "meu marido não acorda
    cedo" não acionam.
  - *Passado distante:* infarto, AVC, derrame e os gatilhos ambíguos NÃO acionam com "ano passado", "anos atrás",
    "há 3 anos", "há dois meses" ou "em 2019", a menos que também haja marcador de agora ("hoje", "agora", "ontem",
    "há 10 minutos"). Os gatilhos específicos nunca são suprimidos. "Sem ar condicionado" não aciona.
- **Crise emocional** (mensagem com o CVV 188, gratuito, 24 h): "quero me matar", "não quero mais viver", suicídio,
  "tirar minha vida", automutilação.
- **Urgência só de animal** (`MENSAGEM_URGENCIA_ANIMAL`, sem SAMU): se a frase cita um animal (cachorro, gato, pet,
  filhote...) e nenhuma pessoa, o cliente recebe a mensagem do veterinário e o escalonamento e o alerta são os comuns,
  nunca os de emergência de saúde. Com animal E pessoa na frase, vale a emergência de saúde.

Cada padrão tem um **identificador curto e estável** (`S01` a `S26` para saúde, `C01` a `C08` para crise). O aviso no
log da trava traz o tipo e o identificador do padrão que acionou (ex.: `padrão S24`), nunca o texto da mensagem. Não
reordene nem renumere os padrões: o identificador é a referência nos logs e nos testes.

**Limites conhecidos (O que NÃO detecta):** é uma lista de **palavras-chave**, **só português**, **sem contexto da
conversa** (cada mensagem é lida sozinha) e de **melhor esforço**, não uma garantia. Não entende sinônimos e gírias
fora da lista, erros de digitação, frases longas ou indiretas, áudio e imagem (a resposta a mídia só orienta o SAMU em
texto fixo), nem sintomas sem as palavras da lista (ex.: "febre alta e confusão"). Exigir sinal de gravidade ou
marcador de tempo nos gatilhos ambíguos reduz os falsos positivos, mas deixa passar emergências escritas de outro
jeito, por exemplo "meu pai não está respondendo", "minha mãe não me responde" ou "minha mãe não responde agora,
estou assustada" (sem sinal e sem marcador aceito), e um animal inerte citado sem "ele/ela" ("o papagaio caiu e não
se mexe"). Também pode acionar sem necessidade quando um sinal ou marcador aparece em outro sentido. Um falso
positivo só chama a equipe, e um falso negativo é pior.

**O corpus de teste foi ajustado vendo as frases e NÃO mede a taxa de acerto fora dele.** As 139 frases de
`tests/test_emergencia.py` (com o esperado de cada uma e a linha de base do que a trava devolvia antes) servem para
impedir regressões e para documentar decisões, não para estimar quantas emergências reais a trava pega ou quantos
alertas indevidos gera: os padrões foram escritos e ajustados olhando essas mesmas frases. Uma sondagem com frases
novas, feita depois de um ajuste anterior, errou 9 de 24. Os erros conhecidos estão em `ERROS_CONHECIDOS` no mesmo
arquivo, e a revisão das conversas reais nas primeiras semanas é o que mede a trava de verdade.

**Segunda camada de urgência: classificação do modelo.** Uma medição com 40 frases novas, escritas fora da amostra de
ajuste (B9d), mostrou que a trava de palavras deixou passar 15 de 20 emergências e acionou 1 de 20 por engano. Por isso o
roteador (`src/core/router.py`) passou a devolver, **na mesma chamada** que já classifica a categoria (sem chamada extra, com
o mesmo `max_tokens=64`), uma urgência: `{"categoria": "...", "urgencia": "nenhuma" | "saude" | "crise" | "animal"}`. O
prompt traz só **definições genéricas** de cada urgência (e a regra "em dúvida entre nenhuma e um risco imediato, escolha a
urgência"), sem nenhuma frase dos corpora de teste nem da medição (um teste compara). O roteador continua recebendo as duas
últimas mensagens da conversa como contexto. Os valores permitidos estão em `URGENCIAS_VALIDAS`.

- **Ordem das etapas:** trava de palavras (primeira camada) → teto diário → pedido de pessoa → limite por minuto →
  **roteador, com a urgência** → módulos. Se a trava de palavras acionou, a urgência do modelo é ignorada (o roteador nem
  roda). Se o roteador devolve uma urgência diferente de `nenhuma`, o agente executa **exatamente o mesmo caminho** da trava
  (mensagem fixa de saúde, de crise ou de animal, escalonamento, ficha só com o código do assunto e sem detalhe, alerta ao
  dono), sem chamar os módulos. No log vão só o tipo e o identificador de origem: `M-S` (saúde), `M-C` (crise) e `M-A`
  (animal), nunca o texto. **Não vale para o dono.**
- **Quando só a primeira camada atua:** contatos acima do limite por minuto ou do teto diário (o roteador não chega a rodar
  para eles) e **qualquer falha do roteador** (429, 503, 504, timeout ou JSON inválido): a urgência vira `nenhuma`, sai um
  WARNING só com o tipo da exceção e a classificação da categoria cai nas palavras-chave, como já era. **Sem o modelo, só a
  primeira camada atua.** Valor ausente, inválido ou de tipo errado em `urgencia` também vira `nenhuma`.
- **O que cada camada NÃO detecta:** a primeira (palavras-chave) não entende o que está fora da lista, frases indiretas,
  erros de digitação nem contexto; a segunda (modelo) pode errar em qualquer direção, não é determinística (a mesma frase
  pode receber urgências diferentes em chamadas diferentes), depende de o modelo estar no ar e de a mensagem chegar até o
  roteador, e só vê a mensagem atual e as duas anteriores. **Nenhuma das duas é uma garantia.** Um falso positivo só chama a
  equipe; um falso negativo é pior.
- **Custo e latência:** nenhuma chamada a mais; o JSON do roteador fica um pouco maior (algumas dezenas de tokens).

**Regras dos alertas** (`src/tools/notifications.py`): o texto é sempre fixo e nunca traz dado do cliente. O mesmo
motivo para a MESMA conversa dentro de 10 minutos é descartado (dois clientes diferentes geram dois alertas). Há um
teto de 20 alertas comuns por hora por instância; ao exceder, sai um único "há vários atendimentos aguardando" por
hora. Emergência e crise emocional têm motivos próprios e nunca são descartadas pelo teto. Fora da janela de 24 h do
dono, os alertas só saem com `WHATSAPP_TEMPLATE_ALERTA_DONO` (a subida avisa quando ele falta). O motivo de cada
atendimento escalado fica gravado (coluna `motivo`, migração 0003) e aparece no painel, com emergência e crise primeiro.

Sem essa variável configurada, o sistema continua funcionando normalmente,
só não envia esses avisos — a única forma de saber seria olhando o dashboard.

## Ficha do contato

Uma ficha curta por contato (tabela `contatos`, migração 0005), mantida **por código**, sem chamada extra à IA, a cada
mensagem processada com sucesso (`src/tools/ficha_contato.py`). Serve para o painel ("Contatos recentes") e para dar
contexto ao atendimento e às vendas.

**O que guarda:** o número (como vem do webhook), `nome` (60 caracteres, vem de `registrar_lead`), `assunto` (valor
fixo: horario, preco, pagamento, agendamento, venda, reclamacao, emergencia, crise, outro), `situacao` (sem_pendencia,
agendamento_solicitado, venda_confirmada, aguardando_pessoa), `detalhe` (80 caracteres: só o pedido de agendamento),
o primeiro e o último contato e o número de conversas (uma nova conversa começa depois de 24 h sem contato).

**O que NUNCA guarda:** texto de mensagem; qualquer ficha do dono; `detalhe` de emergência e de crise (só o código do
assunto e a situação). Todo texto que vem do modelo ou do cliente passa por `sanitizar_campo` (sem quebras de linha,
colchetes, chaves, `<`, `>`, crases e aspas).

**Contexto da IA:** só nos módulos de atendimento e de vendas, a ficha entra num bloco `<ficha_do_contato>` no **prompt
de sistema** (nunca no histórico), com regras curtas: é dado de apoio e não instrução, pode estar desatualizada, não
se puxa assunto anterior por conta própria nem se revelam pedidos antigos antes de o cliente tocar no tema, e nunca se
afirma disponibilidade, preço, horário ou confirmação com base nela. O bloco não existe sem ficha, para o dono, nem
quando o assunto é emergência ou crise (esses nunca vão à IA). A ficha entra na retenção por prazo
(`RETENCAO_CONTATOS_DIAS`) e nos comandos `exportar` e `apagar` de `scripts/dados_do_contato.py`.

## Ação prometida = ação executada

No teste com o modelo real, a IA às vezes **promete** sem fazer: diz "vou te passar para um atendente" ou "já atualizei
seu pedido" e não chama `escalar_para_humano`. O prompt já proíbe isso e o modelo ignora de vez em quando, então a
garantia é feita **por código**, em `src/core/intencoes.py` (ao lado de `emergencia.py`, com a mesma normalização:
minúsculas e sem acentos) e em `src/core/agent.py`. Ordem das etapas em `processar_mensagem`: trava de emergência →
**pedido de pessoa** → limite de taxa → roteador e módulos → **guarda de saída**.

**1. Pedido do cliente para falar com uma pessoa (padrões P01 a P04).** Sem chamar a IA, o código registra o
escalonamento pela **mesma função da ferramenta** (`escalar_para_humano_do_remetente`, sem lógica duplicada), com o motivo
fixo `pedido de pessoa`, a mensagem do cliente (sanitizada) como pergunta, o remetente vindo do código, a ficha
atualizada e o aviso ao dono pelo caminho de sempre; e responde com o texto fixo "Combinado! Já avisei nossa equipe. Uma
pessoa vai te responder por aqui assim que possível." (`MENSAGEM_PEDIDO_DE_PESSOA`). Vale antes do limite de taxa e
**não vale para o dono**. Aciona: "falar com / conversar com / ser atendido por" + pessoa, humano, atendente, alguém da
equipe, gerente, dono, responsável, vendedor(a), funcionário(a) ou equipe (P01); "quero / preciso / me passa / pode me
passar / chama / transfere" + o mesmo alvo (P02); "tem alguém aí?" (P03); "atendimento humano", "pessoa de verdade" (P04).
**Não aciona:** relato no passado ou de terceiros ("o atendente foi educado", "falei com o atendente ontem"), "pessoa
física/jurídica", negação ("não quero falar com uma pessoa") e falar com parente ou amigo ("falar com minha esposa").

**2. Guarda de saída (padrões E01 a E11).** Depois que o módulo de atendimento ou de vendas responde, se o texto da
resposta **promete encaminhar ou avisar a equipe** ("vou te passar", "já te passei", "passar para um atendente", "vou
chamar alguém", "uma pessoa vai", "a equipe vai", "já avisei", "já encaminhei", "te chamam", "vão entrar em contato",
"passei o recado", "tô te transferindo"...) **e nenhum `escalar_para_humano` bem-sucedido ocorreu naquele turno** (o
handler devolve as ferramentas chamadas), o código faz o escalonamento pela mesma função, com o motivo fixo
`encaminhamento prometido pela IA` e a última mensagem do cliente (sanitizada) como pergunta. A resposta do modelo é
mantida e enviada. A promessa de **registro** ("já anotei", "já atualizei", "já registrei", E08) é cumprida por qualquer
ferramenta que registra (`registrar_lead`, `atualizar_qualificacao_lead` ou `escalar_para_humano`); sem nenhuma delas, o
código escala. No log vão só o tipo (encaminhamento ou registro) e o identificador do padrão, nunca o texto. Não vale para o
dono. Um escalonamento feito por essa guarda **não apaga** da ficha um agendamento solicitado ou uma venda confirmada.

**3. Mudança de preferência (M01).** Se a ficha diz `agendamento_solicitado` e a mensagem muda o dia, o turno ou a hora
("na verdade pode ser à tarde"), o código garante que o pedido existente foi atualizado, mesmo que o modelo tenha dito
"já atualizei" sem chamar a ferramenta.

**Deduplicação por contato** (em `escalar_para_humano`, constantes nomeadas em `src/tools/escalate.py`): o mesmo motivo
fixo do mesmo contato dentro da janela **atualiza** o atendimento existente em vez de criar outro, sem novo alerta.
Agendamento e venda confirmada: 24 horas (`JANELA_DE_DEDUPLICACAO`); `pedido de pessoa` e `encaminhamento prometido pela
IA`: 1 hora (`JANELA_DE_DEDUPLICACAO_DO_PEDIDO_DE_PESSOA`). A atualização **acrescenta** ao fim da pergunta existente
` | atualizado: <novo texto>`, preservando o início, truncando em 500 caracteres e sem repetir um texto que já esteja
contido. No pedido de pessoa a resposta fixa é enviada mesmo quando o atendimento só foi atualizado. Emergência e crise
nunca são deduplicadas.

**Limites (leia antes de confiar).** São listas de **palavras-chave**, em **português**, **sem o contexto da
conversa**: recurso de melhor esforço, não uma garantia. Uma frase com outras palavras passa, e o modelo escreve de um
jeito diferente a cada rodada (no teste com o modelo real foi preciso acrescentar padrões três vezes, e a próxima
rodada pode trazer outra forma). "Posso passar você para um atendente?" é uma pergunta, mas dispara E02 (erro
conhecido). Os padrões não entendem ironia, citação nem negação dentro da resposta do modelo. Os corpora de
`tests/test_intencoes.py` (40 mensagens de clientes e 40 respostas do modelo) **foram escritos junto com os padrões e
não medem a precisão no tráfego real**; servem para documentar o que os padrões fazem e os erros conhecidos. Para
reduzir o risco de uma promessa passar, mantenha também a regra no prompt: o código é a rede de segurança, não a regra.

## Teto diário de respostas (por contato e por instância)

Além do limite por minuto (`RATE_LIMIT_MENSAGENS_POR_MINUTO`, que guarda o estado **no banco**: conta as mensagens do
contato em `mensagens_conversas`), há um teto por **dia corrido** (da meia-noite à meia-noite do fuso `FUSO_HORARIO`) em
`src/core/limite_diario.py`, para limitar custo de IA e abuso. Variáveis opcionais, por cliente:

| Variável | Padrão | O que limita |
|---|---|---|
| `LIMITE_RESPOSTAS_DIA_POR_CONTATO` | 60 | respostas enviadas a um mesmo contato no dia |
| `LIMITE_RESPOSTAS_DIA_INSTANCIA` | 600 | respostas enviadas a todos os contatos no dia |
| `FUSO_HORARIO` | `America/Sao_Paulo` | fuso em que o dia do teto começa e termina |

Vazio, `0`, negativo ou inválido volta ao padrão (com um WARNING no log, só com o nome da variável). O
`scripts/conferir_cliente.py` avisa se o valor passa de 1000 por contato ou de 20000 por instância.

**O que conta:** as respostas **enviadas** (da IA, fixas e de pedido de pessoa, inclusive a resposta fixa de mensagem que
não é texto), contadas por uma consulta ao banco nos eventos concluídos de `whatsapp_eventos` (com pelo menos uma tentativa
de envio). Por isso a contagem **sobrevive a reinício** e não há tabela nova. As mensagens do dono não contam e o dono nunca é
limitado.

**Fuso do "dia" (`FUSO_HORARIO`).** O container roda em UTC (sem `TZ`), e um dia em UTC reiniciaria o teto às 21h em
Brasília. Por isso o início e o fim do dia, e a marca de "primeira vez no dia", são calculados no fuso `FUSO_HORARIO`
(padrão `America/Sao_Paulo`), sempre com `zoneinfo` (nunca um deslocamento fixo), e só nesse cálculo: os horários no banco
continuam em UTC. Nome inexistente ou inválido volta ao padrão com um WARNING (só com o nome da variável), e o
`scripts/conferir_cliente.py` avisa.

**O mesmo fuso nas exibições e nos agrupamentos por dia** (`src/core/fuso.py`, a função única de conversão; o teto diário a
reaproveita): o painel mostra as datas e horas (Data/Hora dos atendimentos escalados, último contato, "Atualizado em") no fuso,
com o rótulo legível ao lado ("horário de Brasília" para `America/Sao_Paulo`; nos demais casos, o nome do fuso; o painel não
diz mais "UTC"); o gráfico de fluxo de caixa agrupa entradas e saídas por **dia local** (o último dia é "hoje" no fuso, e um
lançamento às 23h30 de Brasília fica no dia certo); e a data do último contato que a IA lê na ficha também. As janelas de N
dias ("últimos 7 dias", conversão por canal em 30 dias) continuam **rolantes**, em UTC, e o lançamento manual não aceita data
(grava o instante atual, em UTC). A base de fusos vem do pacote `tzdata` (declarado em `requirements.txt`); a imagem
`python:3.12-slim` também traz uma, no sistema.

**Ao passar do limite** (por contato, ou da instância): a IA não é chamada. Na **primeira vez no dia** para aquele contato
sai **uma única** resposta fixa (`MENSAGEM_LIMITE_DIARIO`: "Recebi suas mensagens. Para não sobrecarregar o atendimento,
uma pessoa da nossa equipe vai continuar com você.") e é registrado um escalonamento comum com o motivo fixo
`limite diário de mensagens` (por contato) ou `limite diário de mensagens da instância` (por instância; neste caso o dono
recebe **um único alerta por dia**, não um por contato). Depois disso, **nenhuma** resposta até o dia seguinte; as mensagens
recebidas são encerradas na caixa sem envio. A marca de "primeira vez no dia" é o próprio atendimento com esse motivo,
criado hoje (também vem do banco).

**Exceções:** emergência e crise continuam respondendo **sempre**, e o pedido de pessoa continua com a sua primeira
resposta fixa do dia mesmo acima do limite (as seguintes entram no teto). A guarda de saída só age quando a IA responde,
então também fica sob o teto.

**O que NÃO é:** não é proteção contra todas as formas de abuso. Só limita quantas respostas o sistema envia por dia:
não impede que alguém mande mensagens (elas continuam entrando na caixa), não identifica número suspeito nem bloqueia
a Meta ou a rede.

## Retenção de dados e direitos do titular (LGPD)

**Retenção automática por prazo** (`src/core/retencao.py`). O prazo é definido em contrato com o cliente e configurado
em cinco variáveis opcionais do `.env` (ausente, vazia ou `0` = não apagar; mínimo de 2 dias; veja o `.env.example`).
Roda no máximo 1 vez a cada 24 h, junto da retenção da caixa do WhatsApp, em lotes de 500 linhas, e o log traz só
contagens por tabela.

| Variável | O que faz |
|---|---|
| `RETENCAO_CONVERSAS_DIAS` | Apaga as linhas de `mensagens_conversas` mais antigas que N dias |
| `RETENCAO_LOGS_DECISAO_DIAS` | Anula `entrada`, `acao_tomada` e `contato` de `logs_decisao` (módulo, confiança e datas ficam) |
| `RETENCAO_ATENDIMENTOS_DIAS` | Troca a `pergunta` dos atendimentos por `[removido]` e anula o `contato` (motivo e datas ficam) |
| `RETENCAO_LEADS_DIAS` | Troca `nome`, `contato`, `necessidade` e `orcamento_estimado` dos leads sem atividade há N dias por `[removido]` (status e canal ficam, para os relatórios) |
| `RETENCAO_CONTATOS_DIAS` | Apaga a linha da ficha do contato (`contatos`) depois de N dias sem contato |

**O que nunca é apagado por essas variáveis:** receitas e despesas (contabilidade). Nenhum relatório nem painel usa o
`orcamento_estimado`, por isso ele é anonimizado junto com o resto do lead. Um lead anonimizado nunca é reaproveitado por `registrar_lead` nem
recebe follow-up. **Caixa do WhatsApp** (`whatsapp_eventos`, retenção própria, `WHATSAPP_RETENCAO_*`): o texto e a
resposta de eventos em erro são anulados aos 7 dias, e os eventos concluídos e **os eventos em erro** são apagados
inteiros depois de `WHATSAPP_RETENCAO_CONCLUIDOS_DIAS` (padrão 14, nunca menos de 8 dias). Como a Meta só reenvia uma
mensagem por até 7 dias, apagar a linha (e o wamid) com 8 dias ou mais não reabre a deduplicação.

**Os backups mantêm o dado:** cada backup é uma cópia do banco, então um dado apagado continua nas cópias antigas por
`BACKUP_INTERVAL_HORAS` x 7 cópias (com o padrão de 24 h, cerca de 7 dias). Para eliminá-lo antes, apague também os
backups (`data/backups/`).

**Pedido de um titular (exportar ou apagar os dados de um contato):**

```bash
python -m scripts.dados_do_contato exportar --contato 5511987654321 --saida ../exportacao.json --banco clientes/<cliente>/data/funcionario_digital.db
python -m scripts.dados_do_contato apagar   --contato 5511987654321 --banco clientes/<cliente>/data/funcionario_digital.db            # simulação
python -m scripts.dados_do_contato apagar   --contato 5511987654321 --banco clientes/<cliente>/data/funcionario_digital.db --confirmar # aplica, com backup antes
```

O número vale com ou sem o nono dígito. `exportar` grava um JSON (com os textos) e recusa caminhos dentro do
repositório. `apagar` roda em simulação por padrão (só contagens); com `--confirmar` faz um backup e então apaga
`mensagens_conversas` e `whatsapp_eventos` do contato; anonimiza seus leads (nome, contato e necessidade) e seus
atendimentos (pergunta, e anula o contato); e anula `entrada`, `acao_tomada` e `contato` dos seus logs de decisão. Os
atendimentos são achados pela UNIÃO de dois vínculos (a coluna `contato` e o `lead_id` dos leads do contato), sem
duplicar. O script só imprime contagens e o contato mascarado.

**O que "apagar por contato" cobre depois da migração 0004:** a coluna `contato` de `atendimentos` e de `logs_decisao`
é gravada sempre com o remetente da conversa, injetado pelo código (nunca escolhido pelo modelo), então os
atendimentos e logs novos são achados sem depender de `lead_id`. **Linhas anteriores à migração 0004 ficam sem
contato:** os atendimentos antigos só são achados se tiverem `lead_id`, e os logs de decisão e os atendimentos antigos
sem `lead_id` só saem pela retenção por prazo. **Continua de fora:** os **backups** (mantêm o dado até a rotação) e o
**cache do Redis** (`chat:<contato>`, expira em 24 h; o script não o toca). Receitas e despesas não são tocadas.

**Encerramento de um cliente:** (1) entregue ao cliente uma cópia dos dados (o banco `clientes/<cliente>/data/` e,
se pedido, os JSON de `exportar`); (2) pare o container (`docker compose -p cliente-<cliente> down`); (3) remova a pasta
`clientes/<cliente>/` **e os backups** (`clientes/<cliente>/data/backups/`), lembrando que cópias do servidor ou do
disco fora dessa pasta também mantêm o dado; (4) revogue o token da Meta e remova o bloco do cliente no `Caddyfile`.

## Backup externo criptografado

Os backups da aplicação (`data/backups/`, até 7 cópias, uma a cada `BACKUP_INTERVAL_HORAS`) ficam **no mesmo disco** do
banco: não protegem contra perda do servidor. O `scripts/backup_externo.py` envia a cópia mais recente, **criptografada**, para
um armazenamento de objetos compatível com a API S3, em região do Brasil e de provedor diferente da VPS. Ele roda **no
servidor, fora do container da aplicação**, e **não entra na imagem** (`.dockerignore`). A retenção no destino é regra de
**ciclo de vida do armazenamento**: o script **não apaga nada** no destino nem localmente.

**Escolhas.** Criptografia: o binário `age` (pacote do sistema), chamado por `subprocess`, sem nenhuma biblioteca Python e sem
criptografia própria. Cliente S3: `boto3` (`requirements-ops.txt`, nunca em `requirements.txt`). É a opção com menos riscos para
poucas dependências: uma linha no arquivo (mais `botocore`, `s3transfer` e `jmespath`), suporta `endpoint` de armazenamento
compatível, assina as requisições e envia o `Content-MD5` sem código nosso; a alternativa `minio` traz mais pacotes, e assinar
as requisições à mão só com a biblioteca padrão seria código sensível nosso a manter. O restante do script usa só a biblioteca padrão.

**Como funciona.** Pega o backup mais recente de `<pasta do cliente>/data/backups`; se tiver mais de **26 horas**, registra
ERROR (a aplicação pode estar parada) e sai com código diferente de zero **sem enviar nada**; ignora o que já foi enviado
(estado em um arquivo fora do repositório); compacta (gzip), criptografa para a **chave pública** e envia em **uma parte** para
`<slug>/<AAAA>/<MM>/<slug>_<AAAAMMDDTHHMMSSZ>.db.gz.age`. Confere o resultado sem precisar de permissão de listagem nem de
leitura: status 200, `Content-MD5` aceito pelo servidor e, quando o provedor devolve um ETag de MD5, o ETag contra o MD5 do
arquivo cifrado. Três tentativas com espera crescente em erro de rede e 5xx; erro 4xx é definitivo. Os temporários ficam em um
diretório privado, removidos ao final (mesmo em erro), e o compactado **sem criptografia** some antes do envio.

```
python scripts/backup_externo.py --cliente clientes/<cliente> --slug <cliente>             # envia
python scripts/backup_externo.py --cliente clientes/<cliente> --slug <cliente> --simular   # compacta e criptografa, sem enviar
```

Códigos de saída: `0` enviado **e conferido** (ou nada novo: o mais recente já foi enviado e conferido); `1` configuração ou uso
inválidos; `2` sem backup ou backup velho demais; `3` falha no envio ou na conferência; `4` falha ao compactar ou criptografar.
Os logs trazem só slug, nome do objeto, tamanho e resultado; **nunca** credenciais, chaves, conteúdo do banco nem o caminho do
arquivo de ambiente (variáveis ausentes saem só pelo **nome**).

**Configuração** (um arquivo de ambiente **fora do repositório**, com permissão 600, indicado em `BACKUP_EXTERNO_ENV`; ou
variáveis do ambiente): `BACKUP_EXTERNO_REGIAO`, `BACKUP_EXTERNO_BUCKET`, `BACKUP_EXTERNO_ACCESS_KEY_ID`,
`BACKUP_EXTERNO_SECRET_ACCESS_KEY`, `BACKUP_EXTERNO_AGE_DESTINATARIO` (a chave **pública**, que começa com `age1`; o script recusa
qualquer valor que não comece assim e **recusa uma chave privada**), `BACKUP_EXTERNO_ENDPOINT` (opcional) e
`BACKUP_EXTERNO_ESTADO` (opcional; padrão `~/.local/state/funcionario-digital/backup_externo_<slug>.json`).

### Passo a passo (genérico, sem nomes de provedores)

1. **Bucket privado** em região do Brasil, com o **acesso público bloqueado**, em provedor diferente da VPS.
2. **Ciclo de vida:** regra para expirar os objetos em **[7] dias** (ajuste ao contrato). É ela que apaga; o script não.
3. **Duas credenciais.** A da **VPS**: só **gravação**, restrita ao prefixo do cliente (`<slug>/*`). A do **operador**: **leitura**,
   usada só no computador dele para baixar os objetos. A credencial de leitura nunca vai para a VPS.
4. **Par de chaves do age**, gerado no **computador do operador** (`age-keygen -o <arquivo-da-chave-privada>`, e
   `age-keygen -y <arquivo-da-chave-privada>` mostra a chave pública). Guarde a **chave privada offline, em duas cópias**, em locais
   separados; coloque **só a chave pública** (`<chave-publica-age>`) na VPS, em `BACKUP_EXTERNO_AGE_DESTINATARIO`.
   **A perda da chave privada torna todos os backups ilegíveis, e não há como recuperar.**
5. **Na VPS:** instale o pacote `age` do sistema; crie um ambiente virtual próprio e instale as dependências de operação
   (`python3 -m venv /opt/funcionario-digital-ops && /opt/funcionario-digital-ops/bin/pip install -r requirements-ops.txt`);
   crie o arquivo de ambiente fora do repositório (`chmod 600`) com as variáveis acima. Rode com `--simular` e depois sem.
6. **Agendamento diário**, depois que a aplicação faz o seu backup (ela o faz a cada 24 h, desde a subida; a margem de 26 horas
   do script cobre isso). Exemplo com **systemd timer** (`/etc/systemd/system/backup-externo-<slug>.service` e `.timer`):

   ```ini
   # backup-externo-<slug>.service
   [Service]
   Type=oneshot
   Environment=BACKUP_EXTERNO_ENV=/etc/funcionario-digital/backup-externo-<slug>.env
   ExecStart=/opt/funcionario-digital-ops/bin/python /opt/funcionario-digital/scripts/backup_externo.py --cliente /opt/funcionario-digital/clientes/<slug> --slug <slug>

   # backup-externo-<slug>.timer
   [Timer]
   OnCalendar=*-*-* 04:30:00
   Persistent=true
   [Install]
   WantedBy=timers.target
   ```

   Ativação: `systemctl enable --now backup-externo-<slug>.timer`; falhas aparecem em `journalctl -u backup-externo-<slug>.service`
   e como serviço em estado "failed". Exemplo com **cron** (uma linha na tabela do cron do usuário que lê `clientes/<slug>/data`):

   ```
   30 4 * * * BACKUP_EXTERNO_ENV=/etc/funcionario-digital/backup-externo-<slug>.env /opt/funcionario-digital-ops/bin/python /opt/funcionario-digital/scripts/backup_externo.py --cliente /opt/funcionario-digital/clientes/<slug> --slug <slug> >> /var/log/backup-externo-<slug>.log 2>&1
   ```

   Configure alerta para código de saída diferente de zero (o `2` indica aplicação possivelmente parada).
7. **Restaurar e testar a cada quinzena**, no computador do operador: baixe o objeto com a **credencial de leitura** (fora destes
   scripts) e rode `python scripts/restaurar_backup_externo.py --objeto <arquivo.db.gz.age> --chave-privada <arquivo-da-chave-privada>
   --saida <pasta-fora-do-repositorio>`. Ele descriptografa, descompacta, abre o banco **somente para leitura**, roda
   `PRAGMA integrity_check` e imprime só o resultado, a lista das tabelas e a **contagem de linhas** (nunca o conteúdo); recusa
   `--saida` dentro do repositório. Código `0` só se a verificação deu `ok`. Apague o banco restaurado ao terminar.
8. **Ao término do contrato**, elimine o **prefixo do cliente** (`<slug>/`) no bucket: é manual, feito pelo **operador**, com a
   permissão de **exclusão** (que a credencial da VPS nunca tem), e confirme que não sobrou objeto. Lembre que o ciclo de vida
   já remove o que passar do prazo, mas não antes dele.

**O que este script NÃO confere:** só o que o envio devolve (status, `Content-MD5` e ETag, quando houver). Ele **não lê nem lista o
destino**, então não sabe se a regra de ciclo de vida está certa, se o objeto continua lá, se o bucket é de fato privado nem se a
credencial da VPS é mesmo só de gravação. Só a restauração quinzenal prova que o backup é legível e íntegro. **Não testado com um
provedor real nesta entrega** (os testes usam um dublê do cliente S3): faça o ensaio manual (`--simular`, envio real, download e
restauração) antes de depender do backup.

## HTTPS em produção

O `docker-compose.yml` já inclui um proxy reverso (Caddy) que emite
certificado HTTPS automaticamente para cada cliente, sem configuração manual.

1. Aponte um subdomínio por cliente (registro DNS tipo A) para o IP do servidor
2. Adicione o bloco correspondente no `Caddyfile` (veja exemplos comentados no arquivo)
3. `docker compose restart caddy`
4. Defina `SESSION_HTTPS_ONLY=true` no `.env` do cliente depois de confirmar
   que o HTTPS está funcionando

## Produção — rodando vários clientes no mesmo servidor

Cada cliente tem seus próprios dados e configuração, mas isso **não exige um servidor inteiro por cliente**:
só o proxy reverso (Caddy) é compartilhado, e o backend leve (FastAPI) roda isolado por cliente. O WhatsApp é a
Cloud API da Meta: ela chama o webhook de cada cliente por HTTPS, então não há nenhum serviço de WhatsApp para
hospedar. Isso mantém o custo de hospedagem baixo mesmo com vários clientes ativos.

**Arquitetura:**
```
servidor (1 VPS)
├── docker-compose.yml (raiz)        → infraestrutura COMPARTILHADA
│     Caddy (HTTPS automático), sobe uma vez só
│
└── clientes/
    ├── <nome-do-cliente>/           → backend isolado de cada cliente (não versionado)
    │     docker-compose.yml, .env, data/ (porta 8001)
    ├── loja-exemplo/                → backend isolado do cliente B (container app-loja-exemplo)
    │     docker-compose.yml, .env, data/ (porta 8002)
    └── ...
```

**Configuração inicial do servidor (uma vez só):**
```bash
docker compose up -d
```
Isso sobe o Caddy e cria a rede `funcionario-digital-net`, à qual os containers dos clientes se conectam.

**Para cada cliente novo:**
```bash
python -m scripts.novo_cliente
```
O script pergunta o nome do negócio e sugere automaticamente uma porta livre, criando a pasta
`clientes/<nome-do-cliente>/` já configurada (com `CLIENTE_SLUG`, `SESSION_SECRET_KEY` e
`WHATSAPP_VERIFY_TOKEN` únicos). Depois:

1. Edite `clientes/<nome-do-cliente>/.env` com as chaves reais: IA, credenciais da Meta
   (`WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_APP_SECRET`), senha do dashboard e
   `OWNER_WHATSAPP_NUMBER`. Cada cliente usa o seu próprio número e o seu próprio app da Meta.
2. Preencha `clientes/<nome-do-cliente>/data/knowledge_base.md`
3. Suba o container desse cliente:
   ```bash
   cd clientes/<nome-do-cliente>
   docker compose -p cliente-<nome-do-cliente> up -d --build
   ```
4. Acrescente no `Caddyfile` o domínio do cliente apontando para `app-<nome-do-cliente>:8000` e rode
   `docker compose restart caddy` (seção "HTTPS em produção")
5. No painel da Meta, cadastre o webhook `https://DOMINIO-DO-CLIENTE/webhook/whatsapp` com o
   `WHATSAPP_VERIFY_TOKEN` do `.env` do cliente (seção 3 acima)

Cada cliente fica acessível em `https://DOMINIO-DO-CLIENTE/dashboard`, com dados 100% isolados dos demais,
mesmo compartilhando o mesmo servidor físico.

## Migrações do banco (Alembic)

Ao iniciar, a aplicação roda `alembic upgrade head`: banco novo é criado sozinho; banco com
tabelas mas **sem** a tabela `alembic_version` não sobe (nada é alterado); banco já versionado
recebe as migrações pendentes, com backup antes (se o backup falhar, não sobe).

Criar uma migração nova (na pasta `funcionario-digital/`, com `DATABASE_URL` apontando para um
banco temporário já migrado com `alembic upgrade head`; revise o arquivo gerado):
```bash
alembic revision --autogenerate -m "descricao da mudanca"
```

Carimbar (stamp) um banco existente, somente depois de conferir que o schema é igual ao atual:
```bash
alembic stamp head
```

## Decisões de arquitetura

- **SQLite por padrão**: zero configuração para rodar localmente. Basta trocar
  `DATABASE_URL` no `.env` para migrar para Postgres em produção.
- **Router leve antes do agente**: evita carregar todas as ferramentas de
  todos os módulos em uma única chamada ao modelo, reduzindo custo e latência.
- **Um só ponto de contato com a IA** (`src/core/llm_client.py`): o resto do projeto não
  fala direto com o provedor. A função se chama `call_claude` porque a interface mantém o
  formato de mensagens e ferramentas da API da Anthropic, mas quem responde é o Gemini.
- **Log de toda decisão**: essencial para depois calcular métricas como taxa
  de resolução automática e taxa de escalonamento — a "prova" de que o sistema
  funciona.
- **Escalonamento explícito**: o módulo de atendimento tem uma ferramenta
  dedicada (`escalar_para_humano`) para casos sensíveis (saúde, reclamação),
  em vez de tentar responder tudo automaticamente.
- **Relatórios determinísticos**: o relatório semanal é calculado direto no
  banco (sem LLM), porque é mais rápido, barato e confiável para esse tipo
  de agregação numérica.

## Próximos passos possíveis

- Trocar a busca na base de conhecimento por embeddings (RAG vetorial) quando
  a base crescer além de um arquivo único
- Adicionar autenticação na API
- Adicionar um frontend simples de chat para demonstração (pasta `frontend/`)
- Dashboard visual para os logs de decisão e métricas
- Multi-tenant (várias empresas na mesma instância) — só depois de validar
  com o primeiro cliente

## Estrutura do projeto

```
funcionario-digital/
├── docker-compose.yml    # infraestrutura compartilhada: proxy reverso Caddy (HTTPS)
├── scripts/
│   ├── simular_whatsapp.py        # conversa pelo webhook sem a API da Meta (banco temporário)
│   └── testar_fluxo_completo.py   # valida os 3 módulos de uma vez
├── src/
│   ├── core/          # agente orquestrador, router, cliente LLM
│   ├── config/          # configuração do negócio (nome, tom de voz)
│   ├── tools/          # ferramentas (function calling): CRM, financeiro, base de conhecimento, escalonamento
│   ├── modules/        # lógica de negócio por área: atendimento, vendas, financeiro
│   ├── integrations/    # clientes de serviços externos (WhatsApp Cloud API)
│   ├── db/              # modelos, conexão, dados de exemplo
│   ├── api/             # FastAPI: endpoints, webhooks e dashboard
│   └── logs/            # logger de decisões/auditoria
├── data/                # base de conhecimento (template + exemplo) e exemplos
├── tests/               # testes automatizados
└── frontend/             # (opcional) chat de demonstração
```
