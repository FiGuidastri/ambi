# AMBI — Backlog

> Backlog de execução do projeto, ordenado por **prioridade de agregação de
> valor**. Complementa o checklist de infraestrutura do [CLAUDE.md](CLAUDE.md):
> aquele descreve o *estado*, este descreve o *que fazer a seguir*.
> Atualizar conforme os itens forem concluídos.

**Legenda:** ✅ concluído · 🔄 em andamento · ⬜ não iniciado · ⛔ bloqueado

---

## Concluído (base)

- ✅ Infra: diretórios `C:\ambi\*`, Python 3.11 (`py -3.11`), Node 24, NSSM, 5 venvs
- ✅ Ollama + `bge-m3` (dim 1024) + `llama3.1:8b`
- ✅ ChromaDB como serviço `ambi-chromadb` (porta 8012)
- ✅ MySQL camada gold validado ponta-a-ponta; schema mapeado (22 tabelas)
- ✅ **Camada `erp/` (repositório base)** — conexão, 5 consultas parametrizadas,
  filtro de negócio corrigido (`fato.negocio` em cotações vs `dim_produtos.grupo_negocio`
  em pedidos/faturamento), `requirements.txt`, smoke test passando

---

## Fase 1 — ERP → Claude Cowork  ·  ✅ **CONCLUÍDA — entregue 11/06/2026**

Objetivo: primeiro fluxo ponta-a-ponta — diretor consulta o ERP em linguagem
natural via Claude Cowork. Reaproveita a camada `erp/` já validada.
**Entregue e endurecido:** os 4 itens abaixo + revisão de segurança aplicada
(usuário MySQL read-only `ambi_ro`, token/segredo rotacionados, teto de `limite`;
ver [docs/seguranca.md](docs/seguranca.md)).

- ✅ **1.1 Especializar tools de consulta no `erp/`**
  `cotacoes_abertas` (situacao=ABERTO, ordenada por temperatura), `pedidos_periodo`
  (wrapper, com `apenas_pendentes`), `resumo_faturamento` (agrega por
  vendedor/cliente/segmento/mês via whitelist de GROUP BY). SQL parametrizado,
  filtro `GRUPO_NEGOCIO` respeitado, cobertas no smoke test, validadas no banco.

- ✅ **1.2 Esqueleto do MCP server** (`mcp-server/servidor.py`)
  FastMCP transport streamable-http na porta 8011, importando `erp`. `GET /health`
  (sem auth) → `{"status":"ok","service":"mcp-server"}`. **Bearer obrigatório no
  boot** (RuntimeError se `MCP_BEARER_TOKEN` vazio); middleware exige o token em
  `/mcp`. 5 tools registradas: `cotacoes_abertas`, `pedidos_periodo`,
  `resumo_faturamento`, `buscar_cliente`, `buscar_vendedor`. Validado: health 200
  sem token, /mcp 401 sem token, handshake `initialize` 200 com token.

- ✅ **1.3 Registrar mcp-server como serviço NSSM**
  Instalado via `mcp-server/instalar_servico.ps1` (espelha o `ambi-chromadb`:
  auto-start, log rotativo `logs/mcp-server.log` 10 MB, `AppDirectory` =
  `C:\ambi\mcp-server`). Validado: `ambi-mcp-server` Running, StartType Auto,
  `/health` 200.

- ✅ **1.4 Túnel externo — reverso SSH p/ VPS próprio** (ver [docs/acesso-externo.md](docs/acesso-externo.md))
  (Tailscale descartado: DPI corporativo.) Implantado: subdomínio
  `mcp.grupoamb.app.br` (AutoSSL) + ProxyPass → túnel reverso (serviço NSSM
  `ambi-tunel`, ssh nativo, usuário dedicado `ambitunel` no VPS, chave restrita).
  Validado ponta a ponta pela URL pública: /health 200, /mcp 401 sem token,
  initialize MCP 200 com bearer. Runbook de falhas no doc.
  **Conector Claude Cowork vinculado** (rota secreta sem auth — limitação OAuth
  do conector; ver runbook). 5 tools descobertas. **FASE 1 ENTREGUE.**

- ✅ **1.5 Ampliação das tools ERP** (16/07/2026) — de 5 → 13 tools de ERP.
  Novas: `buscar_produto`, `cotacoes_periodo` (todas, não só abertas),
  `faturamento_detalhe` (nota a nota), `resumo_pedidos`, `resumo_cotacoes`,
  `amostras` (faturadas|pedidos, ignora `GRUPO_NEGOCIO`). Filtros por
  cliente/vendedor/**produto** em todas; `resumo_faturamento`/`resumo_pedidos`
  ganharam grupos `produto`/`linha`/`uf` e `segmento` passou a ser o de PRODUTO
  (`dim_produtos.segmento`), com `segmento_cliente` à parte. Smoke test estendido
  (19 seções), validado no banco. **Requer restart do serviço + refresh do
  conector p/ descobrir as tools.**

- ✅ **1.6 Relatórios de carteira (ativos/inativos por vendedor)** (16/07/2026) —
  tools `carteira_resumo` e `carteira_clientes`. Carteira = atribuição oficial
  `dim_clientes.cod_representante` == `dim_vendedores.sk_vendedor`. Definições:
  janela de recência fixa (`meses`), volume = quantidade, todas as compras do
  cliente, segmento de produto. Cobre "ativos: volume × carteira" e "inativos por
  vendedor". Validado no banco.

- ✅ **1.7 Filtro de segmento + volume + paginação** (16/07/2026) — filtro
  `segmento` (de produto) em `pedidos_periodo`/`faturamento_detalhe`/
  `resumo_faturamento`/`resumo_pedidos`; `resumo_faturamento` passa a devolver
  `quantidade` (volume) além de R$; `offset` (paginação) nas tools de detalhe
  para varrer além do teto por chamada. (`VW_QV_PRECO_VENDA_30` do ERP não é
  necessária: segmento/quantidade/datas já vêm de `dim_produtos`+`fato_faturamento`;
  além disso está fora do schema que o `ambi_ro` enxerga.) Smoke test 22 seções.

---

## Fase 2 — Ingestão de conhecimento não-ERP  ·  **P1**

Objetivo: trazer WhatsApp, e-mail e arquivos de rede para consulta semântica.
Mais valor potencial que a Fase 1, porém mais esforço e mais superfície de risco.

- ✅ **2.1 Pipeline de ingestão** *(fundação)* — **CONCLUÍDA e em serviço**
  FastAPI na porta 8010. `/ingest`, `/health`, `/stats`. Chunking, dedup por
  hash SHA-256 do conteúdo, embeddings `bge-m3` (dim 1024, cosseno) gravados no
  ChromaDB com metadado `embedding_model`. **Serviço NSSM `ambi-pipeline`
  instalado e Running (auto-start, log rotativo).** Validado: smoke test ponta a
  ponta verde (`ingestao.smoke_test`); HTTP — `/health` 200 sem auth, `/ingest`
  401 sem token, 422 para fonte fora do vocabulário, `ingerido`→`duplicado` no
  reenvio, `/stats` com quebra por fonte. Decisões: coleção única
  `ambi_conhecimento` (cosseno) com `fonte` em metadado; chunks ~1000 chars /
  overlap 150 em fronteira de parágrafo; bind `127.0.0.1` + bearer obrigatório no boot.

- ⬜ **2.2 Agente de arquivos** *(menor esforço entre as fontes)*
  Python + watchdog monitorando os diretórios de rede; empurra para `/ingest`.
  Serviço NSSM. *Pronto quando:* arquivo novo na pasta aparece consultável.

- ⬜ **2.3 Agente de e-mail**
  Python + imapclient; ingestão incremental (controle de UID já processado).
  Serviço NSSM. *Pronto quando:* e-mails novos viram vetores sem reprocessar.

- ✅ **2.4 Agente de WhatsApp** *(maior valor — REPRIORIZADO p/ primeiro agente)* — **CONCLUÍDA e em produção (22/06)**: serviço NSSM `ambi-whatsapp` Running (Automatic), pareado, **capturando grupos reais** (ex.: "Desenvolvimento - Grupo AMB") e ingerindo no pipeline; busca semântica recupera. Captura também o backlog de downtime curto (`type:'append'`, até ~100 msgs/reconexão; defesa principal = uptime). Validado ponta a ponta em produção.
  Node.js (ESM) + Baileys `7.0.0-rc13`; sessão persistida em `C:\ambi\sessions`
  via `useMultiFileAuthState` (fora dos dirs de instalação, no `.gitignore`).
  **Escopo: SOMENTE grupos** (`@g.us`); 1:1/broadcast/newsletter descartados
  (`shouldIgnoreJid` + filtro no handler). **Janela de conversa por chat**
  (fecha por inatividade `IDLE_MS` ou tamanho `MAX_CHARS`), buffer crash-safe
  (escrita atômica + fila de saída durável + dreno). Captura mensagens ao vivo
  (`type==='notify'`) **e o backlog offline reentregue no reconnect**
  (`type==='append'`, até ~100 msgs/lote) — não perde mensagens em downtime
  curto; ignora o histórico do pareamento (não trata `messaging-history.set`).
  Limite: downtime longo / >100 msgs não volta (defesa real = uptime via serviço). Empurra
  janelas para o pipeline (`fonte:"whatsapp"`, bearer, metadados escalares).
  Reconexão robusta (single-flight + geração + backoff; 411 terminal sem apagar
  sessão; 401/500 re-pareiam; 515 com cap). Logger do Baileys travado em `warn`
  + `redact` (não vaza conteúdo). *Pronto quando:* mensagens de grupo viram
  vetores; reconexão sobrevive a restart. **✔ Validado:** imports OK; mapeamento
  de todos os `DisconnectReason` (teste unitário); ingestão ponta a ponta
  buffer→pipeline (`ingerido`), dedup (`duplicado`), recuperação de crash
  (`restaurarNoBoot`), outbox drenada. Desenho verificado adversarialmente
  (workflow). **Pendente (operacional):** parear em foreground (`node index.js`,
  escanear QR) e rodar `agente-whatsapp/instalar_servico.ps1` como Admin
  (serviço `ambi-whatsapp`). Pareamento: ver [docs/runbook-whatsapp.md](docs/runbook-whatsapp.md).

- ✅ **2.5 Tool MCP de busca semântica** — `buscar_conhecimento` (via `busca.py`)
  expõe a consulta ao ChromaDB como tool MCP; o conteúdo ingerido (WhatsApp/
  e-mail/arquivo) fica acessível no Claude Cowork junto com as tools de ERP.
  Filtra por `fonte`; devolve trechos com similaridade.

---

## Fase 3 — Alertas proativos  ·  **P2**

Objetivo: o sistema avisa sem ser perguntado. Depende da ingestão (Fase 2) e do
ERP (Fase 1) estarem alimentando dados.

- ⬜ **3.1 Classificação / resumo via `llama3.1:8b`**
  Resumo e classificação de relevância de novos itens (e-mail, WhatsApp, ERP).
- ⬜ **3.2 Regras de alerta**
  Ex.: cotação BAG sem follow-up há N dias, queda de faturamento por cliente,
  pedido pendente vencendo. Definir gatilhos com o diretor.
- ⬜ **3.3 Canal de entrega**
  Decidir saída (WhatsApp do diretor, e-mail, push). **Decisão de arquitetura em
  aberto** — apresentar opções com prós/contras antes de implementar.

---

## Transversal (contínuo)

- ✅ **Git** — repositório inicializado em `C:\ambi` (branch `main`, só local, sem remote).
- ✅ **Atualizar checklist do CLAUDE.md** — feito (Fase 1 refletida).
- 🔄 **Segurança** — revisão aplicada na Fase 1 (read-only MySQL travado ao IP da
  VM, rotação de segredos, cap de `limite`, ACL do `.env`, log de auditoria; ver
  [docs/seguranca.md](docs/seguranca.md)). Pendências: fail2ban; trocar senha do
  `wwgrup_admin` (com time do ETL).
- ⛔ **OAuth nativo no MCP server — GATE antes de abrir além do piloto.**
  Dá identidade por usuário (cada diretor loga como ele mesmo, revogação
  individual) E aposenta a rota secreta da URL. Hoje o piloto usa token único +
  log de auditoria, suficiente para poucos usuários confiáveis. **Não abrir para
  novos usuários sem isto.**
- ⬜ **Observabilidade** — padronizar logs estruturados rotativos e `/health` em
  todos os serviços HTTP (convenção já definida no CLAUDE.md).
- ⬜ **Qualidade de dados** — `nome_cliente` em `dim_clientes` vem com TAB à
  esquerda (sujeira de origem); avaliar `TRIM()` defensivo nas tools de saída.

---

## Ordem recomendada de ataque

1. ✅ Transversal: `git init` + atualizar CLAUDE.md
2. ✅ Fase 1 completa (1.1 → 1.4) — **entregue 11/06/2026, em produção**
3. ✅ Fase 2.1 (pipeline) — em serviço (`ambi-pipeline`)
4. 👉 **Fase 2, ordem repriorizada: 2.4 (WhatsApp) → 2.3 (e-mail) → 2.2 (arquivos, por último) → 2.5 (busca semântica)**
   (WhatsApp é o de maior valor; arquivos, o de menor esforço, fica por último.)
5. Fase 3
