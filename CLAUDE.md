# AMBI — Contexto para o Claude Code

> Este arquivo é lido automaticamente pelo Claude Code ao abrir o projeto.
> Mantém o contexto técnico, convenções e estado atual do AMBI.

## O que é o AMBI

Sistema de inteligência centralizado do Grupo AMB. Conecta múltiplas fontes de
dados corporativas (WhatsApp, e-mail, arquivos de rede, ERP) a uma interface de
consulta em linguagem natural via Claude Cowork, com alertas proativos. Roda
on-premises numa VM Windows Server 2022.

## Topologia

```
VM Windows Server 2022 (16 GB RAM, sem GPU)  — C:\ambi
├── agente-whatsapp/   Node.js + Baileys              (serviço NSSM)
├── agente-email/      Python + imapclient            (serviço NSSM)
├── agente-arquivos/   Python + watchdog              (serviço NSSM)
├── pipeline/          FastAPI, porta 8010            (serviço NSSM)
├── mcp-server/        FastAPI + MCP SDK, porta 8011  (serviço NSSM)
├── chromadb/          ChromaDB servidor, porta 8012  (serviço NSSM: ambi-chromadb)
├── logs/              logs rotativos de todos os serviços
├── sessions/          sessão Baileys persistente (fora dos dirs de instalação)
└── nssm/              nssm.exe

Ollama server          CPU-only, porta 11434          (serviço próprio)
├── bge-m3             embeddings (dim 1024, cosseno)
└── llama3.1:8b        resumos, classificação, alertas

VPS Hostgator (grupoamb.app.br)
├── MySQL — camada gold ERP (acesso pymysql remoto, porta 3306; usuário
│           read-only `ambi_ro`, SELECT só em wwgrup_lakehouse_gold)
├── subdomínio mcp.grupoamb.app.br — proxy reverso (AutoSSL) -> túnel SSH -> VM
└── usuário `ambitunel` (nologin) — ponta do túnel reverso do MCP
```

## Estado atual da infraestrutura (validado)

> **Fase 1 (ERP → Claude Cowork) ENTREGUE em 11/06/2026** e em produção: diretor
> consulta o ERP em linguagem natural via conector MCP. Endurecimento de
> segurança aplicado (ver [docs/seguranca.md](docs/seguranca.md)). Próximo:
> Fase 2 (pipeline de ingestão) — ver [BACKLOG.md](BACKLOG.md).

- [x] Estrutura de diretórios `C:\ambi\*`
- [x] Python 3.11.9 (em `C:\Program Files\Python311`, via `py -3.11`) — coexiste com 3.13 default
- [x] Node.js 24 LTS + npm
- [x] 4 venvs Python (pipeline, mcp-server, agente-email, agente-arquivos) + venv dedicado do chromadb — todos no 3.11.9, imports validados
- [x] NSSM 2.24 em `C:\ambi\nssm\nssm.exe`
- [x] Ollama + bge-m3 (embedding dim 1024 confirmado) + llama3.1:8b
- [x] ChromaDB rodando como serviço `ambi-chromadb` (auto-start, porta 8012, log rotativo)
- [x] Conexão MySQL validada de ponta a ponta (TCP + login + leitura)
- [x] Schema da camada gold mapeado (22 tabelas, modelo dimensional)
- [x] Camada erp/ (repositório base) — consultas parametrizadas validadas, smoke test passando
- [x] MCP server (5 tools ERP, porta 8011, serviço NSSM `ambi-mcp-server`, bearer obrigatório)
- [x] Acesso externo: túnel reverso SSH p/ VPS + `mcp.grupoamb.app.br` (serviço `ambi-tunel`; ver docs/acesso-externo.md)
- [x] IP fixo da VM — não é mais necessário (túnel é outbound)
- [x] Conector Claude Cowork vinculado (5 tools descobertas)
- [ ] Pipeline de ingestão
- [ ] Agentes e-mail / arquivos / WhatsApp

## Schema da camada gold (MySQL)

Modelo dimensional (star schema). As tabelas fato_* ligam às dim_* por
surrogate keys. **As fato_/dim_ não têm PK nem índice em todas as colunas** —
filtrar por colunas de data (que têm índice nas fato_) para performance.

Correspondência de chaves:
- `fato.sk_cliente`  -> `dim_clientes.sk_cliente`
- `fato.sk_vendedor` -> `dim_vendedores.sk_vendedor`
- `fato.sk_produto`  -> `dim_produtos.sk_produto`
- `fato.sk_filial`   -> `dim_filial.sk_filial_id`  (nome difere!)

Tabelas relevantes (entidade do projeto -> tabela real):
| Entidade   | Tabela              | Linhas | Coluna de data (incremental) |
|------------|---------------------|--------|------------------------------|
| Cotações   | fato_cotacoes       | 7.242  | data_inclusao                |
| Pedidos    | fato_pedidos        | 12.236 | data_emissao                 |
| Faturamento| fato_faturamento    | 14.485 | data_faturamento             |
| Amostras   | fato_fat_amostras / fato_pedidos_amostras | 1.440 / 1.572 | data_amostra / data_emissao |

Dimensões: dim_clientes (2023), dim_vendedores (55), dim_produtos (1675),
dim_filial (11), dim_calendario.

Há também um CRM transacional (crm_kanban, crm_acoes, crm_recomendacoes,
agenda_comercial, usuarios) que NÃO faz parte do escopo do agente ERP fase 1
— decisão: sincronizar apenas fato_* + dim_*.

## Decisão de arquitetura ERP

**Não espelhar o ERP localmente.** A camada gold já é destino de um ETL; o
volume é baixo (máx 14k linhas). O MCP server consulta o MySQL direto, sob
demanda, via consultas parametrizadas. Sem cópia local, sem cache a invalidar.
O `erp/` é uma camada de repositório (funções de consulta tipadas) que o MCP
server importa.

## Convenções de código

- **Python**: 3.11 via `py -3.11`; snake_case; type hints obrigatórios;
  docstrings em português.
- **Node.js**: camelCase; async/await; sem callbacks.
- **Segredos**: nunca hardcoded. Sempre `.env` por serviço + python-dotenv
  (ou dotenv no Node). `.env` nunca vai pro git.
- **SQL**: exclusivamente parametrizado (placeholders %s). Nunca interpolar
  input em string SQL.
- **Logs**: estruturados, rotativos, nível via env.
- **Health**: todo serviço HTTP expõe `GET /health` -> `{"status":"ok","service":"<nome>"}`.
- **Idempotência**: hash SHA-256 do conteúdo como chave de dedup no pipeline.
- **Embeddings**: modelo fixo `bge-m3`, dim 1024, métrica cosseno. Registrar
  `embedding_model` como metadado em cada vetor. Trocar o modelo obriga
  reprocessar todo o backlog.

## Como rodar / operar

Cada serviço Python tem seu venv. Sempre invocar pelo python do venv:
```powershell
& C:\ambi\<servico>\.venv\Scripts\python.exe <script>
```

Criar venv (sempre 3.11):
```powershell
py -3.11 -m venv C:\ambi\<servico>\.venv
```

Serviços (NSSM):
```powershell
Get-Service ambi-*                      # status de todos
& C:\ambi\nssm\nssm.exe restart <nome>  # reiniciar
& C:\ambi\nssm\nssm.exe edit <nome>     # editar config (GUI)
```

Logs ficam em `C:\ambi\logs\<servico>.log`.

## Ambiente Windows — pegadinhas conhecidas

- `Invoke-WebRequest` exige `-UseBasicParsing` (IE não configurado no Server).
- `winget` não existe nesta VM; instalar por download direto.
- PowerShell: aspas em pacotes pip com colchetes — `"uvicorn[standard]"`.
- Python default é o 3.13; usar `py -3.11` sempre para os venvs do projeto.

## Perfil do desenvolvedor

Cientista/analista de dados. Forte em Python, FastAPI, MySQL, Oracle SQL,
pandas, Power BI. Node.js só para o agente Baileys. Respostas diretas e
técnicas, sem preâmbulo. Ao gerar código: sempre com tratamento de erro,
logging e `.env`. Decisões de arquitetura em aberto: apresentar opções com
prós/contras antes de recomendar.
