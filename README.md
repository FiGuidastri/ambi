# Migração do AMBI para o Claude Code

Guia para passar do fluxo manual (copia-e-cola no chat) para o Claude Code
rodando direto na VM Windows, com acesso aos arquivos e ao terminal.

## Por que migrar

O AMBI é um projeto multi-serviço com código em vários diretórios, venvs
separados e serviços NSSM. O Claude Code edita os arquivos no disco, roda os
venvs e os comandos PowerShell direto — elimina o copia-e-cola e mantém o
contexto do projeto via `CLAUDE.md`.

## Pré-requisitos

- Conta **Claude Pro, Max, Team, Enterprise ou Console** (o plano gratuito não
  inclui Claude Code).
- **Git for Windows** — requisito do Claude Code no Windows. Se ainda não tem:
  baixe em https://git-scm.com/download/win e instale.
- A VM já tem tudo o mais que o projeto precisa (Python, Node, etc.).

## Passo 1 — Instalar o Claude Code na VM

No PowerShell da VM (o instalador nativo não precisa de Node):

```powershell
irm https://claude.ai/install.ps1 | iex
```

**Feche e reabra o PowerShell** (o PATH não atualiza na hora — pegadinha
conhecida). Depois confirme:

```powershell
claude --version
```

Se der "claude não é reconhecido", verifique se `%USERPROFILE%\.local\bin`
está no PATH, ou rode `claude doctor` para diagnóstico.

## Passo 2 — Colocar os arquivos do projeto

Extraia o conteúdo de `ambi-claude-code.zip` na raiz `C:\ambi`, preservando a
estrutura. Os arquivos vão se encaixar assim:

```
C:\ambi\
├── CLAUDE.md                      <- contexto do projeto (Claude Code lê sozinho)
├── .gitignore
├── mcp-server\
│   ├── .env.exemplo               <- copie para .env e preencha
│   └── erp\
│       ├── __init__.py
│       ├── conexao.py
│       ├── repositorio.py
│       └── smoke_test.py
└── (demais pastas já existentes: pipeline, agente-*, chromadb, logs, etc.)
```

> Os venvs, logs e dados NÃO vão no zip — já existem na VM e estão no
> `.gitignore`.

## Passo 3 — Configurar o .env do mcp-server

```powershell
cd C:\ambi\mcp-server
copy .env.exemplo .env
notepad .env
```

Preencha `MYSQL_USER`, `MYSQL_PASSWORD`, `MYSQL_DATABASE` com os valores reais.

## Passo 4 — Validar o repositório ERP

```powershell
cd C:\ambi\mcp-server
& C:\ambi\mcp-server\.venv\Scripts\python.exe -m erp.smoke_test
```

Deve imprimir conexão OK e amostras de pedidos, cotações, faturamento e
clientes. Se falhar, o erro indica o quê (conexão, .env, permissão).

## Passo 5 — Abrir o Claude Code no projeto

```powershell
cd C:\ambi
claude
```

A primeira execução abre o navegador para autenticar. Depois, o Claude Code lê
o `CLAUDE.md` automaticamente e já entende o estado do projeto, as convenções e
o schema do banco.

## Como trabalhar a partir daqui

Dentro do `claude`, peça em linguagem natural. Exemplos de próximos passos:

- "Especialize o repositório ERP nas tools do MCP: cotacoes_abertas,
  pedidos_periodo, resumo_faturamento."
- "Crie o esqueleto do MCP server (FastAPI, porta 8011, bearer token, /health)
  importando o pacote erp."
- "Escreva o pipeline de ingestão com /ingest, /health, /stats e chunking."
- "Registre o mcp-server como serviço NSSM seguindo o padrão do ambi-chromadb."

O `CLAUDE.md` mantém o Claude Code alinhado às convenções (Python 3.11 via
`py -3.11`, SQL parametrizado, .env, health checks, etc.) sem você repetir o
contexto a cada sessão.

## Manutenção do CLAUDE.md

Conforme o projeto avança, peça ao Claude Code para atualizar a seção "Estado
atual da infraestrutura" do `CLAUDE.md` — assim a próxima sessão começa do
ponto certo.
```
