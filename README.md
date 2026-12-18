# Atendimento-Acompanhamento

**Funcionário Digital**: um assistente de WhatsApp para pequenas empresas, que cuida de **atendimento**, **vendas** e
**financeiro**, com um painel web para o dono acompanhar o que aconteceu.

Python 3.12, FastAPI, SQLAlchemy com SQLite (um banco por cliente), Google Gemini como modelo de IA e a WhatsApp Cloud API
da Meta como canal.

> **Estado atual:** em desenvolvimento. O comportamento é coberto por testes automatizados e simulações, mas o sistema ainda
> **não foi usado com um cliente real nem com um número real de WhatsApp**. Os exemplos usam uma clínica fictícia.

## O que ele faz

- **Atendimento:** responde com base em um arquivo de informações da empresa e encaminha para uma pessoa quando precisa.
- **Vendas:** registra e qualifica interessados, e só marca a venda quando o cliente confirma.
- **Financeiro:** o dono lança receitas e despesas e consulta o resumo por mensagem. Só o número do dono tem esse acesso.
- **Painel:** fluxo de caixa por dia, atendimentos aguardando uma pessoa, contatos e leads recentes.

## Proteções

- **Urgências** (saúde, crise emocional e animal): uma trava por palavras-chave e uma segunda classificação pelo modelo.
  Responde com orientação fixa e avisa o dono. **Não é um serviço de emergência e não garante a detecção.**
- **Pedido de pessoa** e promessas da IA: o código registra o encaminhamento, mesmo que o modelo esqueça.
- **Custo e abuso:** limite por minuto e teto diário de respostas por contato e por instalação.
- **Dados pessoais (LGPD):** retenção por prazo, exportar e apagar os dados de um contato.
- **Backup:** cópia local automática e envio externo criptografado.

Os limites de cada proteção estão descritos na [documentação completa](funcionario-digital/README.md).

## Experimentar sem conta na Meta

A simulação usa um banco temporário, uma IA simulada (sem custo) e mostra na tela o que seria enviado:

```bash
cd funcionario-digital
pip install -r requirements.txt
python -m scripts.simular_whatsapp
```

Para usar o modelo real, copie `.env.example` para `.env`, preencha `GEMINI_API_KEY` e acrescente `--llm-real`.

## Testes

```bash
cd funcionario-digital
pip install -r requirements-dev.txt
pytest
```

## Onde está cada coisa

| Caminho | Conteúdo |
|---|---|
| [`funcionario-digital/`](funcionario-digital/) | a aplicação |
| [`funcionario-digital/README.md`](funcionario-digital/README.md) | documentação completa |
| [`funcionario-digital/ONBOARDING_CLIENTE.md`](funcionario-digital/ONBOARDING_CLIENTE.md) | passo a passo para colocar um cliente no ar |
| `funcionario-digital/src/` | código |
| `funcionario-digital/scripts/` | ferramentas de operação |
| `funcionario-digital/tests/` | testes |

Chaves, senhas e bancos de dados nunca são versionados: cada instalação tem o seu arquivo `.env`.
