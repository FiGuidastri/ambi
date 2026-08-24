# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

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
- [x] MCP server (22 tools: 13 ERP + 8 NDC + 1 busca semântica, porta 8011, serviço NSSM `ambi-mcp-server`, bearer obrigatório)
- [x] Acesso externo: túnel reverso SSH p/ VPS + `mcp.grupoamb.app.br` (serviço `ambi-tunel`; ver docs/acesso-externo.md)
- [x] IP fixo da VM — não é mais necessário (túnel é outbound)
- [x] Conector Claude Cowork vinculado (14 tools descobertas; **re-sincronizar para ver as 8 `ndc_*`**)
- [x] Pipeline de ingestão (Fase 2.1) — porta 8010, `/ingest` `/health` `/stats`,
  chunking, dedup SHA-256, embeddings bge-m3 → ChromaDB; **serviço NSSM `ambi-pipeline` Running** (auto-start)
- [x] Agente de WhatsApp (Fase 2.4) — **serviço `ambi-whatsapp` Running (Automatic), em produção (22/06)**:
  pareado, capturando grupos reais e ingerindo no pipeline; busca semântica recupera (Node/Baileys 7.x,
  escopo `WHATSAPP_ESCOPO`=grupos|privado|todos, janela de conversa crash-safe, backlog de downtime via `type:'append'`) — ver [docs/runbook-whatsapp.md](docs/runbook-whatsapp.md)
- [x] Tool MCP de busca semântica (Fase 2.5) — `buscar_conhecimento` (via `busca.py`, ChromaDB)
- [ ] Agentes e-mail (Fase 2.3) e arquivos (Fase 2.2 — por último)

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

**Carteira (atribuição de cliente a vendedor):** `dim_clientes.cod_representante`
(double, sem nulos) == `dim_vendedores.sk_vendedor`. É a atribuição **oficial**
(não derivada de transação) — é o que permite os relatórios de "inativos"
(cliente atribuído que não compra). Base das tools `carteira_resumo`/
`carteira_clientes`. Atenção: `dim_produtos.segmento` (segmento do PRODUTO:
INDUSTRIA/SEMENTES/FERTILIZANTES/AÇUCAR/CAFÉ) é diferente de
`dim_clientes.segmento` (segmento do cliente) — os relatórios usam o do produto.

Há também um CRM transacional (crm_kanban, crm_acoes, crm_recomendacoes,
agenda_comercial, usuarios) que NÃO faz parte do escopo do agente ERP fase 1
— decisão: sincronizar apenas fato_* + dim_*.

## Decisão de arquitetura ERP

**Não espelhar o ERP localmente.** A camada gold já é destino de um ETL; o
volume é baixo (máx 14k linhas). O MCP server consulta o MySQL direto, sob
demanda, via consultas parametrizadas. Sem cópia local, sem cache a invalidar.
O `erp/` é uma camada de repositório (funções de consulta tipadas) que o MCP
server importa.

## Arquitetura do mcp-server (camada que existe em código)

Três arquivos, em camadas. Entender o todo exige ler os três juntos:

- `erp/conexao.py` — `obter_cursor()` é um context manager que abre **uma
  conexão por operação** (sem pool) e fecha no fim. Decisão deliberada: o
  Hostgator compartilhado derruba conexões ociosas e o volume é baixo.
  Credenciais vêm do `.env` via `load_dotenv` com **caminho explícito** — sob
  NSSM o CWD do serviço não é `mcp-server/`, então um `load_dotenv()` sem
  caminho não acharia o arquivo. Mesmo padrão repetido em `servidor.py`.
- `erp/repositorio.py` — duas camadas na mesma pasta: consultas **base**
  genéricas (`listar_pedidos/cotacoes/faturamento`, `buscar_*_por_nome`) e
  **tools especializadas** (`cotacoes_abertas`, `pedidos_periodo`,
  `resumo_faturamento`) construídas sobre as base. Tudo via placeholders `%s`.
  No `resumo_faturamento`, o `GROUP BY` é dinâmico mas seguro: só a **chave** é
  validada contra o dict whitelist `_GRUPOS_FATURAMENTO` (as expressões SQL são
  literais fixas, nunca input).
- `servidor.py` — FastMCP em transport **streamable-http**. Importa o pacote
  `erp` (+ `ndc` p/ o laticínio, + `busca` p/ a semântica) e expõe **22 tools**. Não fala
  com nenhum
  modelo nem usa chave Anthropic. Inventário das tools:
  - **Resolvers** (nome → sk): `buscar_cliente`, `buscar_vendedor`, `buscar_produto`.
  - **Cotações**: `cotacoes_abertas` (só abertas, por temperatura),
    `cotacoes_periodo` (todas, por período/status/situação), `resumo_cotacoes` (agregado).
  - **Pedidos**: `pedidos_periodo` (detalhe), `resumo_pedidos` (agregado).
  - **Faturamento**: `faturamento_detalhe` (nota a nota), `resumo_faturamento` (agregado).
  - **Amostras**: `amostras` (`tipo` faturadas|pedidos; **ignora** `GRUPO_NEGOCIO`).
  - **Carteira** (relatórios ativos/inativos): `carteira_resumo`, `carteira_clientes`.
  - **Conhecimento**: `buscar_conhecimento` (semântica no ChromaDB, não ERP).
  - **Nata do Campo** (prefixo `ndc_*`, 8 tools): universo SEPARADO do ERP —
    outra empresa, outros schemas, outros produtos. Ver seção própria abaixo.
  - Filtros por cliente/vendedor/produto/**segmento (de produto)** são
    combináveis nas tools de ERP. O grouping/filtro `segmento` = **segmento de
    PRODUTO** (`dim_produtos.segmento`); o do cliente é `segmento_cliente`.
    Tools de detalhe (`pedidos_periodo`, `faturamento_detalhe`, `cotacoes_periodo`)
    têm `offset` (paginação, varre além do teto de 500/chamada). `resumo_faturamento`
    devolve `quantidade` (volume) além de R$.
  Pontos que só se enxerga lendo o arquivo:
  - `BearerAuthMiddleware` exige `Authorization: Bearer <MCP_BEARER_TOKEN>` em
    tudo menos `GET /health`; usa `secrets.compare_digest`. O servidor **se
    recusa a subir** sem token (`RuntimeError` no boot).
  - `TransportSecuritySettings` (anti-DNS-rebinding) valida o header `Host`.
    Por isso `MCP_HOST_PUBLICO` no `.env` é **obrigatório** quando acessado pelo
    proxy do VPS — sem ele o `/mcp` responde 421 "Invalid Host header".
  - `_capar()` limita `limite` a `[1, 500]` (`LIMITE_MAX`): `limite` vem do
    modelo (input não confiável) e sem teto permitiria exfiltrar a base inteira.
  - `@auditar` loga nome + argumentos de cada tool (rastreabilidade do piloto;
    o "quem" virá com OAuth). `_serializar()` converte datas para ISO antes de
    devolver ao modelo.

### Pegadinha do GRUPO_NEGOCIO (assimetria do data warehouse)

`GRUPO_NEGOCIO` (env, ex.: `BAG`) escopa o agente a uma linha de negócio, mas o
**critério muda conforme a tabela** — não é um bug, é o modelo:
- `fato_cotacoes` / `fato_*_amostras` têm coluna própria `negocio`
  (classificação **comercial**: BAG/OUTROS/SACARIA) — filtra-se nela.
- `fato_pedidos` / `fato_faturamento` **não** têm `negocio`; só dá para escopar
  por `dim_produtos.grupo_negocio` (taxonomia **do produto**:
  BAG/LINER/OUTROS/SACARIA/TEXTIL).

Consequência: "cotações BAG" e "pedidos BAG" são universos definidos por
critérios diferentes — **não comparáveis 1:1**. E com o filtro de produto ativo,
o `LEFT JOIN dim_produtos` passa a se comportar como `INNER JOIN` (linhas sem
produto resolvido caem). Ao escrever consultas novas, replique essa escolha de
coluna por tabela.

## Nata do Campo (NDC) — laticínio, universo separado do ERP

Segunda fonte de dados do agente, adicionada em 24/08/2026. **Não tem chave em
comum com o ERP** (outra empresa, outros clientes, outros produtos: leite,
iogurte, queijo) — nunca cruzar nem somar com as tools de ERP. Mesmo servidor
MySQL do Hostgator, dois schemas próprios, acessados pelo mesmo usuário
read-only `ambi_ro` (que precisou de `GRANT SELECT` nos dois):

| Schema            | View                            | Grão                    | Linhas |
|-------------------|---------------------------------|-------------------------|--------|
| `dw_amb`          | `gold_faturamento_ndc_venda`    | item de NF (FAT.TERCEIRO)| 4.814 |
| `dw_amb`          | `gold_faturamento_ndc_troca`    | item de NF (FAT.REMESSA) |   475 |
| `dw_amb`          | `gold_pedidos_ndc`              | **item** de pedido       | 2.611 |
| `crm_natadocampo` | `vw_acoes_sdr`                  | ação de prospecção       |   697 |
| `crm_natadocampo` | `vw_acoes_vendedor`             | ação do vendedor         |    36 |
| `crm_natadocampo` | `vw_repasse_sdr_vendedor`       | **lead** repassado       |    28 |

Código: pacote `mcp-server/ndc/` espelhando o `erp/` — `conexao.py` (só
re-exporta `erp.conexao.obter_cursor` + constantes de schema; ponto de extensão
se o NDC migrar de servidor), `repositorio.py` (consultas), `smoke_test.py`.
As views já vêm desnormalizadas: **não há dimensão nem surrogate key**, os
filtros por nome são `LIKE` direto — por isso as tools NDC não precisam de
resolvers (`buscar_cliente` etc. são só do ERP).

8 tools, todas prefixadas `ndc_`: `ndc_resumo_faturamento` /
`ndc_faturamento_detalhe` (param `tipo`: venda|troca|ambos),
`ndc_resumo_pedidos` / `ndc_pedidos`, `ndc_resumo_acoes` / `ndc_acoes`
(param `origem`: sdr|vendedor), `ndc_resumo_repasses` / `ndc_repasses`.

### Pegadinhas do NDC (todas confirmadas contra os dados, não presumidas)

- **A coluna `registo` do faturamento é lixo**: 100% das linhas divergem de
  `ano`/`mes`/`dia`, com valores de `0000-00-00` a `9962-05-06`. O período é
  filtrado por `(ano*10000+mes*100+dia)` e a data devolvida ao modelo é
  reconstruída; `registo` **nunca** sai na resposta. Ao escrever consulta nova
  nessas views, repita isso — usar `registo` produz relatório silenciosamente
  errado.
- **`quant` mistura unidades de medida**: o mesmo `cod_produto` aparece em
  LITRO e GRAMA (e há QUILOGRAMA no queijo). Todo agregado devolve `unidades`
  junto; se vier mais de uma, `quantidade` e `preco_medio` não são reportáveis
  como volume/preço.
- **Venda e troca são disjuntas** (0 linhas em comum por `seq_base_fat_aux`):
  `tipo='ambos'` faz UNION sem risco de dupla contagem.
- **`gold_pedidos_ndc` é item de pedido**: 2.611 linhas para 1.358 pedidos. Os
  resumos separam `linhas` de `pedidos_distintos`.
- **`GRUPO_NEGOCIO` (BAG) não se aplica ao NDC** — nessas views `negocio` é
  sempre 'OUTROS'. Nenhuma consulta do pacote `ndc` lê essa env.
- **A receita da `vw_repasse_sdr_vendedor` vem do CRM, não do fiscal**: não
  confrontar nem somar com `ndc_resumo_faturamento` (universos diferentes).
- O CRM do NDC é recente (ações desde 26/06/2026, repasses desde 24/07/2026) —
  volumes pequenos são o estado real da base, não bug de filtro.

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

### mcp-server (Fase 1)

Sempre a partir de `C:\ambi\mcp-server` e com o python do venv:
```powershell
# (Re)instalar dependências fixadas
& C:\ambi\mcp-server\.venv\Scripts\python.exe -m pip install -r requirements.txt

# Smoke test do repositório ERP — É O ÚNICO "teste" do projeto.
# Bate no MySQL REAL (não há mocks/CI): exige .env preenchido e rede até o VPS.
& C:\ambi\mcp-server\.venv\Scripts\python.exe -m erp.smoke_test

# Smoke test do repositório NDC (Nata do Campo) — também bate no MySQL real.
# Exige GRANT SELECT de `ambi_ro` em dw_amb e crm_natadocampo.
& C:\ambi\mcp-server\.venv\Scripts\python.exe -m ndc.smoke_test

# Rodar o MCP server em dev (foreground; lê mcp-server/.env)
& C:\ambi\mcp-server\.venv\Scripts\python.exe servidor.py

# Health (sem auth) e teste de auth do /mcp
(Invoke-WebRequest -UseBasicParsing http://localhost:8011/health).Content
& C:\ambi\nssm\nssm.exe restart ambi-mcp-server   # aplicar mudança de código/.env

# (Re)instalar como serviço NSSM — RODAR COMO ADMINISTRADOR
& C:\ambi\mcp-server\instalar_servico.ps1
```

Não há `pytest`, linter ou CI configurado. A verificação é: smoke test verde +
`/health` 200 + (com token) `initialize` 200 no `/mcp`.

### pipeline (Fase 2.1 — ingestão)

Sempre a partir de `C:\ambi\pipeline` e com o python do venv:
```powershell
# (Re)instalar dependências fixadas
& C:\ambi\pipeline\.venv\Scripts\python.exe -m pip install -r requirements.txt

# Smoke test ponta a ponta — bate no ChromaDB (8012) e Ollama (bge-m3) REAIS.
# Ingere um doc de teste, valida dedup/busca/stats e LIMPA o que criou.
& C:\ambi\pipeline\.venv\Scripts\python.exe -m ingestao.smoke_test

# Rodar o pipeline em dev (foreground; lê pipeline/.env; escuta só 127.0.0.1:8010)
& C:\ambi\pipeline\.venv\Scripts\python.exe servidor.py

# Health (sem auth) e ingestão (com token do .env)
(Invoke-WebRequest -UseBasicParsing http://localhost:8010/health).Content
& C:\ambi\nssm\nssm.exe restart ambi-pipeline   # aplicar mudança de código/.env

# (Re)instalar como serviço NSSM — RODAR COMO ADMINISTRADOR
& C:\ambi\pipeline\instalar_servico.ps1
```

Arquitetura (em camadas, como o `erp/`): pacote `ingestao/` —
`config.py` (env explícito + invariantes), `chunking.py`
(`RecursiveCharacterTextSplitter`, ~1000 chars/overlap 150 em fronteira de
parágrafo), `embeddings.py` (Ollama `bge-m3`, valida dim 1024 a cada chamada,
retry com backoff), `vetores.py` (ChromaDB: coleção **única**
`ambi_conhecimento` cosseno, dedup por `doc_hash`, metadados reservados
protegidos), `pipeline.py` (orquestra: texto → SHA-256 → dedup → chunks →
embeddings → grava). `servidor.py` (FastAPI) expõe `/ingest` `/stats` (com
bearer) e `/health` (sem). **Bind só no loopback** (agentes 2.2–2.4 são locais)
+ bearer obrigatório no boot. Dedup é por **conteúdo** (hash do texto, não da
origem): reenvio idêntico de qualquer fonte é descartado. `fonte` é vocabulário
controlado (`arquivo|email|whatsapp`) e vira metadado por chunk junto com
`embedding_model` — base para a busca semântica da Fase 2.5.

### agente-whatsapp (Fase 2.4 — Node/Baileys)

Único serviço em **Node.js** (ESM). Baileys `7.0.0-rc13` (pinado exato; o
dist-tag `latest` aponta pra essa RC, `6.x` é `legacy`). Sempre a partir de
`C:\ambi\agente-whatsapp`:
```powershell
npm install                              # instala deps (baileys, pino, qrcode-terminal, dotenv)

# 1) PAREAR (foreground, uma vez): imprime QR -> escanear em Aparelhos conectados
node index.js                            # (== npm run parear) Ctrl+C apos "WhatsApp conectado"

# 2) Instalar como serviço NSSM — RODAR COMO ADMINISTRADOR (só após parear)
& C:\ambi\agente-whatsapp\instalar_servico.ps1   # cria ambi-whatsapp

Get-Content C:\ambi\logs\agente-whatsapp.log -Wait -Tail 30   # acompanhar
```
Runbook completo de pareamento/reconexão: [docs/runbook-whatsapp.md](docs/runbook-whatsapp.md).

Arquitetura (`src/`): `config.js` (.env explícito, valida token no boot),
`logger.js` (pino; **logger do Baileys travado em `warn`** e separado do da app
— em debug/trace o Baileys vaza corpos de mensagem; `redact` defensivo),
`conexao.js` (makeWASocket + máquina de reconexão: single-flight + geração +
backoff; `411` terminal **sem apagar sessão**, `401/500` re-pareiam, `515` com
cap; `acaoParaCodigo` é função pura testável), `mensagens.js` (handler
`messages.upsert`: `type` `'notify'` (ao vivo) **e** `'append'` (backlog offline reentregue no reconnect — até ~100 msgs; ver runbook), escopo via `WHATSAPP_ESCOPO` (`grupos|privado|todos`, default `todos`: grupos `@g.us` + DM `@s.whatsapp.net`/`@lid`; status/broadcast/newsletter sempre fora), `extractMessageContent`
antes de ler texto p/ cobrir efêmeras/view-once), `buffer.js` (janela de conversa
por chat, crash-safe: escrita atômica tmp+rename, fila de saída durável `outbox/`,
dedup intra-janela por id, fronteira **estável** p/ casar com a dedup por hash do
pipeline), `clientePipeline.js` (POST `/ingest`, bearer, retry/backoff, `400/422`=descarta,
transitório=mantém na outbox). Decisões fixas: escopo configurável por
`WHATSAPP_ESCOPO` (grupos e/ou DM 1:1 — `chatNoEscopo` em `mensagens.js`; em DM
não há `groupMetadata`, então `chat_nome`/autor caem para `pushName`/jid); ignora
histórico do pareamento; QR só em TTY (em serviço, QR = sessão inválida → log
fatal). Estado operacional em `agente-whatsapp/estado/` (gitignored; contém texto
de conversa — agora inclui conversas privadas, ver nota de privacidade abaixo).
**Pegadinha:** Windows não tem SIGTERM real — o NSSM para via console ctrl event;
o agente ouve `SIGINT`/`SIGTERM`/`SIGBREAK` e sela os buffers no shutdown
(`AppStopMethodConsole` dá a janela).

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
