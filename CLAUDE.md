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
├── chromadb/          ChromaDB servidor, porta 8012  (serviço NSSM: ambi-chromadb; escuta SÓ em ::1)
├── tunel/             túnel SSH reverso p/ o VPS     (serviço NSSM: ambi-tunel)
├── logs/              logs rotativos de todos os serviços
├── sessions/          sessão Baileys persistente (fora dos dirs de instalação)
└── nssm/              nssm.exe

Ollama server          CPU-only, 127.0.0.1:11434      (serviço NSSM: ambi-ollama)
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
> segurança aplicado (ver [docs/seguranca.md](docs/seguranca.md)). Fase 2 em
> andamento: 2.1 (pipeline), 2.4 (WhatsApp) e 2.5 (busca) em produção; próximo
> 2.3 (e-mail), depois 2.2 (arquivos) — ver [BACKLOG.md](BACKLOG.md).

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
- [x] MCP server (56 tools: 15 ERP + 5 CRM do BAG + 6 PROPACK + 4 RC Genética + 4 PROSPER + 4 compras + 2 despesas + 1 quadro de pessoal + 3 FITEC + 3 OPs das fábricas de bag + 8 NDC + 1 busca semântica, porta 8011, serviço NSSM `ambi-mcp-server`, bearer obrigatório)
- [x] Acesso externo: túnel reverso SSH p/ VPS + `mcp.grupoamb.app.br` (serviço `ambi-tunel`; ver docs/acesso-externo.md)
- [x] IP fixo da VM — não é mais necessário (túnel é outbound)
- [x] Conector Claude Cowork vinculado e sincronizado (as 30 tools aparecem, com as 6 `propack_*` —
  conferido em 17/11/2026). As 6 de compras/despesas e o param `clientes` (04/12/2026)
  estão no serviço (conferido em 04/12); as 3 `fitec_*`, as 3 `producao_*` (04/12/2026) e a
  `quadro_pessoal` (11/12/2026) só aparecem após restart + re-sincronização; idem as 5
  do CRM do BAG (`crm_funil*`, `crm_painel`, `crm_planos_acao`) e o `motivo` nas de ações (16/12/2026)
  e as 4 `rcgenetica_*` (16/12/2026); idem as 4 `prosper_*` (17/12/2026).
  Tool nova/renomeada só aparece após restart do `ambi-mcp-server` **e** re-sincronizar o conector
- [x] Pipeline de ingestão (Fase 2.1) — porta 8010, `/ingest` `/health` `/stats`,
  chunking, dedup SHA-256, embeddings bge-m3 → ChromaDB; **serviço NSSM `ambi-pipeline` Running** (auto-start)
- [x] Agente de WhatsApp (Fase 2.4) — **serviço `ambi-whatsapp` Running (Automatic), em produção (22/06)**:
  pareado, capturando grupos reais e ingerindo no pipeline; busca semântica recupera (Node/Baileys 7.x,
  escopo `WHATSAPP_ESCOPO`=grupos|privado|todos, janela de conversa crash-safe, backlog de downtime via `type:'append'`,
  backfill sob demanda p/ downtime longo em `src/backfill.js` — desligado por padrão) — ver [docs/runbook-whatsapp.md](docs/runbook-whatsapp.md)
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
| Cotações   | fato_cotacoes       | 7.242  | data_inclusao (com hora!)    |
| Pedidos    | fato_pedidos        | 12.236 | data_emissao (com hora!)     |
| Faturamento| fato_faturamento    | 14.485 | data_faturamento             |
| Amostras   | fato_fat_amostras / fato_pedidos_amostras | 1.440 / 1.572 | data_amostra / data_emissao (com hora!) |
| Faturamento interno | fato_faturamento_interno | 20.018 | data_faturamento |
| Compras (NF de entrada) | fato_compras_entrada | 67.362 | dat_entrada (com hora!) |
| OCs pendentes | fato_ordens_compra (foto atual) | 495 | dat_previsao_chegada |
| Prazo de pagamento | fato_compras_prazo_pagamento | 7.501 | dat_entrada |
| Despesas (custo fixo) | fato_despesas_industria | 144.921 | dat_referencia (mês) |

Dimensões: dim_clientes (2023), dim_vendedores (55), dim_produtos (1675),
dim_filial (11), dim_calendario.

**Carteira (atribuição de cliente a vendedor):** `dim_clientes.cod_representante`
(double, sem nulos) == `dim_vendedores.sk_vendedor`. É a atribuição **oficial**
(não derivada de transação) — é o que permite os relatórios de "inativos"
(cliente atribuído que não compra). Base das tools `carteira_resumo`/
`carteira_clientes`. Atenção: `dim_produtos.segmento` (segmento do PRODUTO:
INDUSTRIA/SEMENTES/FERTILIZANTES/AÇUCAR/CAFÉ) é diferente de
`dim_clientes.segmento` (segmento do cliente) — os relatórios usam o do produto.

Tabelas transacionais do CRM: até 15/12/2026 o agente lia o CRM só pelas três
views gold abaixo. Desde 16/12/2026 (pedido após atualizações no CRM do BAG)
lê também, nas tabelas do app, o funil, o painel de cobranças, os planos de
ação e o `motivo` das ações — ver "CRM do BAG nas tabelas do app". Continuam
fora: agenda_comercial, crm_recomendacoes, contatos, conversões, potencial,
regras e `usuarios` (só o nome do SDR, por JOIN; a tabela tem `password_hash`).

### Margem, comissão e tributos (gold desde 05/11/2026, ETL `c1c2eae`)

Pedido do Rubens (roteiro `ROTEIRO_MCP_CAMPOS_MARGEM.md`; dicionário em
`C:\ETL\lakehouse_tracking\SCHEMA.md` §4). Expostos nas tools de detalhe e de
resumo de pedidos, cotações e faturamento. Pegadinhas:
- **Unidades:** `pct_*` e `percentual_comissao` em **fração** (0.17 = 17%);
  `percentual_icms` em **ponto percentual** (12 = 12%).
- **`vlr_total_margem` mudou de base em 05/11/2026:** junto com
  `vlr_total_margem_liquida`, `vlr_total_cpv` e `vlr_total_liquido`, passou da
  quantidade pendente para a **pedida**. Antes, todo pedido atendido tinha
  margem 0; o `total_margem` do `resumo_pedidos` subiu. A margem só da carteira
  está em `vlr_total_margem_pendente`/`vlr_total_margem_liquida_pendente`.
- **Receita líquida é `vlr_receita_liquida`**, não `vlr_faturado` (= bruto −
  IPI). `vlr_total_tributos` = ICMS + ICMS-ST (`vlr_icms_subst`) + IPI + PIS +
  COFINS e fecha com a soma das parcelas; receita líquida = bruto − tributos.
- **Percentuais dos resumos são ponderados** (soma ÷ soma). O nulo muda de
  sentido por campo: margem nula = custo desconhecido (sai do denominador);
  `qtd_faturada` nula = nada faturado (em 100% dos casos pendente = pedido),
  então conta como **0** — excluí-la inflava o atendimento (Everton out/2026:
  70% em vez de 1,4%). Margem pode ser **negativa** (`pct_mc` até −1,24) e
  `pct_atendimento` pode passar de 1.
- `percentual_comissao` da nota: **sempre a do pedido de origem** (regra do ETL
  desde 06/11/2026; a da nota é ignorada); nulo se o pedido não estiver na gold.
  `total_comissao` (pedidos) = `SUM(qtd_pedido * vlr_comissao_unit)`, só linhas
  com comissão.
- **Vínculo nota → pedido e margem do faturado** (pedido do Rubens de 05/11,
  ETL desde 06/11/2026; `Solicitacao_TI_Vinculo_Faturamento_Pedido.pdf`):
  `fato_faturamento.sk_pedido_origem` + `sk_produto` = o item do pedido. A gold
  não traz número de item, mas as parcelas de entrega de um mesmo produto têm
  os mesmos unitários (0 divergências; o smoke test guarda isso). A nota traz
  `vlr_total_cpv`/`vlr_total_margem`/`vlr_total_margem_liquida` do pedido
  **proporcionais à quantidade da nota** (Σ total ÷ Σ qtd_pedido do par ×
  quantidade) e os unitários `custo_operacional`/`vlr_comissao_unit`. Nos itens
  100% faturados, a margem pelas notas fecha com a dos pedidos (±0,3%).
  Cobertura: BAG ≈ 100% do valor; OUTROS/TEXTIL/LINER têm notas cujo pedido
  não entra na `fato_pedidos` (margem nula) — por isso o `resumo_faturamento`
  devolve `faturado_sem_margem`, e os `pct_margem*` são sobre o faturado das
  notas com margem (o `vlr_unitario` do pedido ≈ `vlr_faturado` ÷ quantidade).
  Filtro `sk_pedido` em `faturamento_detalhe`/`pedidos_periodo`. Sem
  `custo_operacional` no pedido (58% das linhas de 2026), MC líquida = MC.
- **Não expostos, de propósito:** `faixa_comissao` (o ERP grava sempre
  '0.000 / 0.000') e a comissão estimada do faturamento (base de cálculo a
  confirmar com o Rubens).

### Resultado e motivo de encerramento das cotações (gold desde 11/11/2026)

Pedido do Rubens de 11/11/2026. `fato_cotacoes.resultado_cotacao` (GANHO
TOTAL/GANHO PARCIAL/PERDA/NÃO INFORMADO; nulo = não FECHADO),
`motivo_encerramento` (só nas perdas) e `pendencia_resultado`. Expostos em
`cotacoes_periodo` (colunas + filtros `resultado`/`motivo`) e em
`resumo_cotacoes` (`agrupar_por` resultado|motivo + `qtd_cotacoes_distintas`).
- **Grão cotação × produto:** `qtd_cotacoes` conta itens; para contar cotações
  e para conversão use `qtd_cotacoes_distintas`. Resultado/motivo são iguais
  em todos os itens (0 divergências; o smoke test guarda isso). Só
  produto/linha (e `negocio`, em 63 cotações) variam dentro da cotação — nesses
  agrupamentos as distintas não somam entre grupos.
- **Conversão** = ganhos ÷ (ganhos + PERDA), em cotações distintas; nulo e NÃO
  INFORMADO ficam fora. Base inteira em 12/11: 1.313/4.824 (27,2%); escopo BAG
  2026: 329/1.108 (29,7%).
- O grupo nulo de `motivo` = ganhos + abertas + não informadas, não um motivo.
- A collation é `utf8mb3_general_ci`: o filtro ignora acento e caixa
  ('NAO INFORMADO' casa com 'NÃO INFORMADO').
- O ERP **não tem** data/usuário do encerramento, valor ganho no ganho parcial
  nem o pedido gerado pela cotação.

### CRM de ações comerciais (3 views do mesmo schema gold)

Registram o **esforço** comercial (ligação, visita, WhatsApp, proposta) sobre
clientes do ERP e sobre prospects — complemento das fato_*, que registram o
**resultado**. Grão: uma linha por ação (`acao_id` único). Mesmas colunas nas
três; as duas últimas são recortes da primeira (equivalência verificada,
diferença simétrica = 0 linhas):

| View                    | Linhas | Equivale a                                        |
|-------------------------|--------|---------------------------------------------------|
| `vw_crm_acoes`          | 1.324  | base (todas)                                      |
| `vw_crm_acoes_sdr`      | 84     | `vw_crm_acoes WHERE lancado_por_sdr = 1`          |
| `vw_crm_acoes_vendedor` | 1.086  | `vw_crm_acoes WHERE vinculo_vendedor IS NOT NULL` |

(Contagens de 16/12/2026; em ago/2026 eram 598, 154 e 490.)

Tools: `crm_resumo_acoes` (agregado) e `crm_acoes` (ação a ação), ambas com o
param `escopo`: todas|sdr|vendedor. Código em `erp/repositorio.py`.

**Pegadinhas (confirmadas contra os dados):**
- **`sdr` e `vendedor` se SOBREPÕEM** (em ago/2026: 598 = 154 + 490 − 53 nas
  duas + 7 em nenhuma). Nunca somar os dois escopos; para totais use
  `escopo='todas'`.
- **O recorte `sdr` segue o PERFIL ATUAL do autor** (`autor_perfil = 'sdr'`),
  não o papel na data da ação. Em dez/2026 a Camila passou a perfil
  'vendedor' (SDR em `usuarios.funcoes_extras`) e as 420 ações dela saíram
  do `sdr` (154 → 84; hoje só a Beatriz). Corrigir é na view, do lado do CRM.
- **Há ações com `data_acao` no FUTURO** (agenda de compromissos: PENDENTE com
  data à frente). Consulta sem período inclui o futuro — por isso o resumo
  devolve `agendadas` separado. `atrasada=1` só ocorre em PENDENTE.
- **AUTOR ≠ VENDEDOR**: `autor_nome` é quem registrou a ação no CRM;
  `nom_vendedor` é a quem a ação está atribuída (via `vinculo_vendedor`:
  acao|prospect|carteira). Divergem, e o autor é nulo em ações antigas.
- **`segmento` aqui é o do CLIENTE**, com grafias inconsistentes
  ('SEMENTES'/'SEMENTE', 'Fertilizantes') — o filtro é `LIKE`, não igualdade.
- **As chaves batem com as dimensões do ERP**: `cod_cliente` ==
  `dim_clientes.sk_cliente` e `cod_vendedor` (varchar) ==
  `dim_vendedores.sk_vendedor` (os nomes conferem em 100% dos pares). Logo
  `buscar_cliente`/`buscar_vendedor` resolvem os filtros `sk_*` — é a única
  fonte de CRM que cruza com o ERP (o CRM do NDC não cruza).
- **`GRUPO_NEGOCIO` não se aplica** (as views não têm `negocio` nem produto);
  `ano`/`mes` são consistentes com `data_acao` em 100% das linhas.
- `origem_registro` é sempre 'MANUAL' — não virou filtro. `plano_id` passou a
  ser preenchido com os planos de ação (4 ações em 16/12/2026) e sai em
  `crm_acoes`.
- **`motivo` não está nas views** (são de 24/08; o campo existe desde
  03/11/2026): vem por `LEFT JOIN crm_acoes c ON c.id = a.acao_id` (casa em
  100%; smoke test seção 40). Filtro `motivo` + `agrupar_por='motivo'`.
- Há ação com ano digitado errado (`data_acao` em 0026-10-21): aparece como
  `primeira_acao` no grupo de motivo nulo.

### CRM do BAG nas tabelas do app (desde 16/12/2026)

Código em `erp/crm.py`, 5 tools (`crm_funil`, `crm_funil_cards`,
`crm_funil_movimentos`, `crm_painel`, `crm_planos_acao`), smoke test seção 40.
Não há view gold: são tabelas do app de CRM, que ele altera sem aviso — por
isso colunas sempre explícitas (a `usuarios` tem `password_hash`) e o smoke
test guarda as premissas abaixo. A fonte do app não está nesta VM.
- **Funil = dois quadros com tabelas diferentes:** `crm_kanban` (vendedor: um
  card por cliente × vendedor, `cod_vendedor` == `sk_vendedor` em 100%; 3
  clientes com 2 cards) e `crm_kanban_sdr` (pré-vendas, dono =
  `sdr_user_id` → `usuarios.nome_completo`; ~84% prospects, sem vendedor nem
  status do cliente). Em 16/12: 1.236 e 98 cards; 786 em Prospecção, quase
  todos parados desde a carga de maio.
- **O id da etapa não é o rótulo** (`crm_kanban_etapas`, por quadro): no SDR
  'descartado' = "Amostras", 'entregue' = "Cotação Solicitada", 'em_dialogo'
  = "Prioridades"; no vendedor 'recuperado' = "Negócio Fechado". As tools
  devolvem o rótulo (e o id), ordenam pela `posicao` (`ordem_fixa` em
  `erp/agrupamento.py`) e o filtro aceita os dois.
- **"Na etapa desde"** = último registro de `crm_kanban_movimentos`, que bate
  com a etapa atual em 100% dos cards (o smoke test falha se deixar de bater).
  O histórico começa em 06/08/2026: card sem movimento conta da criação (é um
  teto). Destino nulo = o card saiu do quadro; ~44 movimentos são de cards
  apagados.
- **Fora de propósito:** `dias_desde_ultimo` do card (não bate com os dias
  desde o último pedido da `agenda_comercial`: 27 × 6, 31 × 15) e
  `score_prioridade` (escalas de 0,03 a 234).
- **Painel de cobranças = FOTO diária** gerada pelo app (só 15/12/2026 até
  agora). `crm_painel_cobrancas.chave` aponta para a origem, e casa em 100%:
  `acao:`<acao_id>, `ativo:`/`semdono:`<sk_cliente>, `cot:`<sk_cotacao>,
  `prosp:`<id em `crm_clientes_sdr`>. `valor` = total da cotação nas `cot_*`,
  um valor do cliente calculado pelo app nas demais (≈ faturamento 24 meses,
  não exato), 0 nos prospects. Pessoa 'Gestor' = clientes sem dono; o nome
  vem em caixas diferentes (sai em maiúsculas).
- **Placar:** conferidos contra as cobranças do dia (smoke test):
  `cob_abertas` = itens; `cot_aband_*`, `cot_sem_fu_*`, `sem_dono_*` = n e R$
  do tipo; `rs_risco` = cotações abandonadas + sem follow-up + ativos sem
  atividade. **Sem definição confirmada:** `cob_ativos` (66), `cob_geral`
  (59,5), `crm_ativos` (16,3), `trabalhadas` (18) — saem marcados "não
  interpretar" até a equipe do CRM dizer o que são. `crm_painel_decisoes`/
  `_destino` e `crm_regras_negocio` estão vazias (não expostas).
- **Planos de ação** (desde 28/10/2026, 8 planos, 7 EXCLUIDO): itens ligam à
  ação gerada por `acao_id` (o andamento vem de `crm_acoes`); EXCLUIDO fica
  fora por padrão. Item com `acao_id` e sem ação = ação apagada no CRM.

### Faturamento interno, compras e despesas (gold desde 04/12/2026, ETL `de7050f`)

Escopo decidido em 04/12/2026: entram faturamento interno, compras e despesas;
`fato_quadro_pessoal` ficou fora até 11/12/2026, quando entrou **com a massa
salarial** a pedido da diretoria (ver o bullet do quadro de pessoal). Código: `erp/repositorio.py` (interno), `erp/compras.py`,
`erp/despesas.py`; smoke test seções 33–35. As três famílias são do grupo
todo: o `GRUPO_NEGOCIO` não se aplica e `filial` é filtro vindo do modelo
(`_validar_filial`), não o escopo de `_aplicar_escopo`.
- **Faturamento interno** = vendas aos clientes do grupo (6, 377, 1280, 7,
  2886), que a `fato_faturamento` exclui. Mesmas colunas, na mesma ordem, e
  clientes disjuntos (o smoke test guarda as duas premissas: o `UNION ALL`
  com `*` depende delas). Exposto pelo param `clientes`
  (terceiros|grupo|todos, padrão terceiros = SQL de antes) nas 4 tools de
  faturamento, + `agrupar_por='tipo_cliente'`. **Margem do interno só com
  CPV**, em qualquer escopo: 5.887 das 5.909 notas internas com margem não
  têm CPV (o ERP grava margem = preço, ~80%). É ~86% do faturado da PROPACK
  em 2026. Paridade Qlik = terceiros + interno **só da 63_1**.
- **Compras:** `vlr_total_entrada` = mercadoria com ICMS/PIS/COFINS embutidos
  (IPI à parte); `vlr_total_liq` ≈ entrada − ICMS − PIS − COFINS (custo sem
  impostos recuperáveis). `grupo_economico='AMBBAG'` = fornecedor do grupo
  (~30% do valor das entradas, ~60% das OCs) — o espelho do faturamento
  interno, não somar. `dat_entrada` tem **hora**: o fim do período é
  exclusivo no dia seguinte (`_aplicar_periodo_dia`). `cod_material` ≠
  `sk_produto` (só ~65% casa). Sem unidade de medida: quantidade/preço médio
  só com `materiais_distintos` = 1. OCs: foto atual, "atrasada" é pela
  previsão do ERP (310 de 495). Prazo: média simples por parcela (sem valor).
- **Despesas = o OMA** (`VW_QV_OMA_MATRIZ_MENSAL`), mas **só o título 600
  (CUSTO FIXO)**: o filtro está no SQL do ETL; os demais títulos do OMA não
  estão na gold (as docstrings dizem isso desde 11/12/2026, para o modelo
  ligar "OMA" às tools `despesas_*`).
- **Despesas:** meta e realizado em **linhas separadas**, meta sem repetição
  (o smoke test guarda). `variacao` = realizado − meta (`vlr_diferenca` tem o
  sinal oposto e não sai). Mês corrente e anterior incompletos (a tool avisa).
  **A folha (pacote PESSOAL, `cod_pacote = 1`, ~53% do custo fixo) ENTRA
  desde 11/12/2026**, a pedido da diretoria (de 04/12 a 11/12 era excluída).
  `excluir_pessoal=True` nas duas tools devolve o custo fixo sem ela (2026:
  R$ 62,5 mi com, R$ 29,2 mi sem). Única proteção: **dentro da folha, o
  favorecido e a nota não saem** (`_FAVORECIDO`/`_COD_FAVORECIDO`/`_NOTA`):
  267 linhas de 2026 trazem nome de pessoa física (autônomos, empreita,
  indenização trabalhista, pró-labore). No agrupamento por fornecedor a folha
  cai no grupo nulo, e o filtro `fornecedor` não a alcança (um nome buscado
  revelaria o valor pago). O smoke test guarda a máscara, o filtro e que toda
  conta de folha esteja no pacote 1 (a máscara é por pacote). Continua
  visível, por decisão: seção × conta da folha (seção com uma pessoa só
  mostra o salário dela) e a conta RETIRADA PRO LABORE (diretoria).
- **Quadro de pessoal (exposto em 11/12/2026, a pedido da diretoria):** tool
  `quadro_pessoal` (`erp/pessoal.py`, smoke test seção 38) — funcionários,
  headcount, admissões, saídas, massa salarial e salário médio por **mês ×
  (total|filial)**. A gold já é agregada (mês × filial × área, sem nome,
  código, cargo nem salário individual); o smoke test falha se a tabela
  ganhar coluna nova. **Piso de privacidade:** massa e salário médio saem
  nulos em grupos com menos de `MIN_FUNCIONARIOS_MASSA` (5) funcionários; hoje
  nenhum grupo fica abaixo (PROSPER tem 6–12). A massa é o **salário-base**
  cadastrado (~R$ 1,5 mi/mês), não o custo da folha (~R$ 3 mi/mês no pacote
  PESSOAL das despesas). `rescisoes_mes` não sai (data quase nunca
  preenchida); saídas = `saidas_mes`, nula no 1º mês. Só 13 meses (desde
  dez/2025), 7 filiais (sem GW e PROPACK PARAGUAI). A tabela tem coluna
  `mes`: `GROUP BY mes` pega a coluna, não o alias (agrupe por
  `dat_referencia`).
- **Detalhe que cabe na conversa (16/12/2026, smoke test seção 39):** o
  detalhe já existia, mas não cabia: 500 lançamentos de despesa eram ~100
  mil tokens, e a manutenção de 2026 tem 3.454 lançamentos (7 páginas) — o
  claude.ai paginava e acabava só somando. Três respostas: JSON sem
  indentação em todas as tools; detalhe em tabela compacta (compras 547 → 118
  mil caracteres por 500 itens, 20 de 32 colunas; despesas 355 → 111 mil,
  11 colunas + meta/moeda só quando têm conteúdo) com `totais` do filtro
  inteiro, para o modelo não paginar só para somar; e a abertura em níveis.
  Nos níveis, as expressões saem como `g1..gN` (a `fato_despesas_industria`
  tem colunas `mes`/`ano`: o alias com o nome do nível cairia na pegadinha do
  GROUP BY) e a ordem é de relatório (cada nível pelo subtotal do seu ramo,
  mês/ano cronológico, via window function); `grupos_no_filtro` conta as
  combinações antes do `limite`. Lista de 1 nível devolve o formato antigo
  (dicts com `grupo`). A unidade de medida das compras não entrou: a gold só
  tem o código numérico (12, 1, 8...).
- **Aberto no ETL:** `fato_quadro_pessoal.dpto_criado` vem 'OUTROS' em 100%
  das linhas (a regra de área não pegou). Por isso a `quadro_pessoal` não
  agrupa por área; quando o ETL corrigir, o agrupamento entra já sob o piso
  (DIRETORIA com 2–3 pessoas exporia salários).

### Fichas técnicas dos bags — FITEC (gold desde 02/12/2026)

Tabelas `fitec*` no mesmo schema gold, mas **fora do ETL do lakehouse**: um
serviço monitora a pasta das planilhas de ficha técnica (uma por cliente,
`FITEC - <CLIENTE>.xlsx`) e regrava a ficha a cada alteração salva — dado
quase em tempo real (`fitec_carga` = log de cada arquivo lido). Código em
`erp/fitec.py`; smoke test seção 36. 3 tools: `fitec_fichas` (cabeçalho),
`fitec_formulacao` (lista de materiais, com busca inversa por matéria-prima)
e `fitec_revisoes` (histórico). As duas primeiras devolvem `totais` do filtro
inteiro.
- **Custo fora, de propósito (04/12/2026):** `fitec_custo_*` e `vw_fitec_custo*`
  não são expostos — cobrem ~80% do peso, uma única data-base (05/10/2026),
  `margem_kg` da planilha, e `fitec_custo_mp_erp` está vazia. O plano é
  calcular o custo da ficha a partir das compras de MP
  (`fato_compras_entrada`). O smoke test falha se sair coluna de custo/margem.
  O `ambi_ro` não tem `SHOW VIEW`: a lógica das views de custo não é legível
  daqui.
- **Elo com o ERP é o produto:** `fitec.cod_sistema` (varchar numérico,
  único) == `dim_produtos.sk_produto` em 990 de 1.093 fichas (91%); a
  descrição do produto no ERP começa com o `num_fitec`. `cod_cliente` da
  planilha **não** é o `sk_cliente` (75% vazio, formato '023.0017') e não sai;
  o cliente da ficha é texto.
- `num_fitec` = 'CFN-' + ≥3 dígitos (CFN-009, CFN-1165), sempre BAG;
  `_num_fitec` normaliza '53'/'cfn 53'. Uma linha por ficha, na revisão
  vigente.
- Pesos: `peso_kg` do componente = quantidade × largura × altura ×
  gramatura (kg/m²); `peso_bag_vazio_kg` = soma sem a embalagem (fecha em 98%
  das fichas); `peso_total_pc_kg` inclui fardo/pallet rateado. LINHA,
  IMPRESSÃO e INFORMATIVO são valores padrão da planilha.
- `fitec_revisao` é preenchida à mão: data/revisão/solicitante vazios em ~1/3
  das linhas, e o histórico pode estar incompleto (CFN-053 na REV17 com 2
  revisões registradas).

## Decisão de arquitetura ERP

**Não espelhar o ERP localmente.** A camada gold já é destino de um ETL — o
repo separado `C:\ETL\lakehouse_tracking` (Oracle → bronze/silver em Parquet
local → gold no MySQL `wwgrup_lakehouse_gold`; tem CLAUDE.md próprio). Mudança
de schema, classificação ou regra na gold nasce lá; o AMBI só lê. As views NDC
(`dw_amb`) vêm de outro repo, `C:\projetos\dw-amb` (coletores NSSM `coletor-*`
→ `bronze_*` → views `gold_*`). O volume é baixo (máx 14k linhas). O MCP server consulta o MySQL direto, sob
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
  `erp` (+ `ndc` p/ o laticínio, + `busca` p/ a semântica) e expõe **56 tools**.
  Não fala com nenhum modelo nem usa chave Anthropic. Inventário das tools:
  - **Resolvers** (nome → sk): `buscar_cliente`, `buscar_vendedor`, `buscar_produto`.
  - **Cotações**: `cotacoes_abertas` (só abertas, por temperatura),
    `cotacoes_periodo` (todas, por período/status/situação), `resumo_cotacoes` (agregado).
  - **Pedidos**: `pedidos_periodo` (detalhe), `resumo_pedidos` (agregado).
  - **Faturamento**: `faturamento_detalhe` (nota a nota), `resumo_faturamento` (agregado);
    param `clientes` terceiros|grupo|todos (faturamento interno).
  - **Amostras**: `amostras` (`tipo` faturadas|pedidos; **ignora** `GRUPO_NEGOCIO`).
  - **Carteira** (relatórios ativos/inativos): `carteira_resumo`, `carteira_clientes`.
  - **CRM de ações** (prefixo `crm_*`, o ESFORÇO comercial — views
    `vw_crm_acoes*`): `crm_resumo_acoes`, `crm_acoes`, param `escopo`
    todas|sdr|vendedor, + `motivo` (filtro e agrupamento, via tabela
    `crm_acoes`). Pegadinhas na seção do schema (os escopos sdr e
    vendedor se sobrepõem — não somar).
  - **CRM do BAG nas tabelas do app** (16/12/2026, `erp/crm.py`):
    `crm_funil` (foto do kanban por etapa, níveis com responsável etc.),
    `crm_funil_cards`, `crm_funil_movimentos` (histórico de etapa),
    `crm_painel` (cobranças por pessoa + placar do dia) e
    `crm_planos_acao`. Pegadinhas na seção do schema.
  - **Compras** (grupo todo): `compras_resumo`, `compras_entradas`,
    `compras_ordens_abertas` (lista + bloco `totais` do filtro inteiro),
    `compras_prazo_pagamento`.
  - **Despesas** (custo fixo **com a folha**, favorecido mascarado na folha;
    `excluir_pessoal`; é o OMA, só o título 600):
    `despesas_resumo`, `despesas_lancamentos`.
  - **Detalhe de compras e despesas** (16/12/2026): `compras_resumo` e
    `despesas_resumo` aceitam `agrupar_por` em **lista de até 3 níveis**
    (tabela aberta, ex. fornecedor × conta × mês; `erp/agrupamento.py`);
    `compras_entradas` e `despesas_lancamentos` respondem em **tabela
    compacta** (`colunas` + uma lista por linha) com `totais` do filtro
    inteiro, `linhas_no_filtro` e `proximo_offset`; `completo=True` traz
    todas as colunas. Pegadinhas na seção do schema.
  - **Quadro de pessoal** (agregado, com massa salarial; piso de 5
    funcionários por grupo): `quadro_pessoal`.
  - **FITEC** (fichas técnicas dos bags, das planilhas da engenharia, **sem
    custo**): `fitec_fichas`, `fitec_formulacao` (exige filtro; busca inversa
    por MP), `fitec_revisoes`. Elo com o ERP pelo `sk_produto`.
  - **OPs das fábricas de bag** (`erp/producao.py`; tudo menos a 63_1, que é
    das `propack_*`): `producao_ordens`, `producao_resumo` (padrão
    `tipo='origem'`), `producao_familia` (árvore origem → derivadas, CTE
    recursiva). Pegadinhas na seção da PROPACK (ordens de produção).
  - **Conhecimento**: `buscar_conhecimento` (semântica no ChromaDB, não ERP).
  - **PROPACK** (prefixo `propack_*`, 6 tools — filial 63_1, mesma gold do
    ERP com escopo de filial): `propack_pedidos`/`propack_resumo_pedidos`,
    `propack_faturamento_detalhe`/`propack_resumo_faturamento`,
    `propack_ordens_producao`/`propack_resumo_producao`. Pegadinhas na seção
    própria abaixo.
  - **RC Genética** (prefixo `rcgenetica_*`, 4 tools — filial 66_1, pecuária,
    mesmo escopo de filial; `erp/rc_genetica.py`): `rcgenetica_pedidos`/
    `rcgenetica_resumo_pedidos` (situação do pedido pelas NOTAS),
    `rcgenetica_faturamento_detalhe`/`rcgenetica_resumo_faturamento`.
    Pegadinhas na seção própria abaixo.
  - **PROSPER** (prefixo `prosper_*`, 4 tools — filial 62_1, mesmo escopo
    de filial, consultas do repositório): `prosper_pedidos`/
    `prosper_resumo_pedidos`, `prosper_faturamento_detalhe`/
    `prosper_resumo_faturamento`. Único lugar do leite fluido a granel (as
    vendas à Tirolez de 2025); o laticínio é o mesmo das `ndc_*` (não
    somar). Pegadinhas na seção própria abaixo.
  - **Nata do Campo** (prefixo `ndc_*`, 8 tools): universo SEPARADO do ERP —
    outra empresa, outros schemas, outros produtos. Ver seção própria abaixo.
  - Filtros por cliente/vendedor/produto/**segmento (de produto)** são
    combináveis nas tools de ERP. O grouping/filtro `segmento` = **segmento de
    PRODUTO** (`dim_produtos.segmento`); o do cliente é `segmento_cliente`.
    Tools de detalhe (`pedidos_periodo`, `faturamento_detalhe`, `cotacoes_periodo`)
    têm `offset` (paginação, varre além do teto de 500/chamada). `resumo_faturamento`
    devolve `quantidade` (volume) além de R$. Margem/comissão/tributos: ver a
    seção própria no schema gold — as docstrings das tools repetem as unidades
    porque é o que o modelo lê.
  Pontos que só se enxerga lendo o arquivo:
  - `BearerAuthMiddleware` exige `Authorization: Bearer <MCP_BEARER_TOKEN>` em
    `/mcp`; usa `secrets.compare_digest`. O servidor **se recusa a subir** sem
    token (`RuntimeError` no boot). Qualquer rota fora de `/mcp` e `/health`
    devolve **404, não 401** — de propósito: o conector do Claude sonda
    `/.well-known/*`/`/register` e, ao receber 401, insiste no fluxo OAuth e
    falha. Não "corrigir" para 401.
  - O conector **não envia o bearer**: ele usa a URL secreta
    `https://mcp.grupoamb.app.br/c/<segredo>/mcp` e o Apache do VPS injeta o
    header (`RequestHeader set Authorization`). O segredo da URL **≠**
    `MCP_BEARER_TOKEN` (ele só existe no `proxy.conf` do VPS). Detalhes e
    runbook em [docs/acesso-externo.md](docs/acesso-externo.md).
  - `TransportSecuritySettings` (anti-DNS-rebinding) valida o header `Host`.
    Por isso `MCP_HOST_PUBLICO` no `.env` é **obrigatório** quando acessado pelo
    proxy do VPS — sem ele o `/mcp` responde 421 "Invalid Host header".
  - `_capar()` limita `limite` a `[1, 500]` (`LIMITE_MAX`): `limite` vem do
    modelo (input não confiável) e sem teto permitiria exfiltrar a base inteira.
  - **Fim de período = o dia inteiro** (`ATE_FIM_DO_DIA` = `< DATE_ADD(fim,
    INTERVAL 1 DAY)`, em `_aplicar_periodo` e nos resumos do repositório). A
    `data_emissao` dos pedidos (e das amostras-pedido) e a `data_inclusao` das
    cotações têm **hora**: com o `<= data_fim` de antes, o último dia de todo
    período caía (até 17/12/2026 "pedidos de 15/12" voltava vazio; os totais
    de pedidos e cotações subiram um pouco com a correção). Nas colunas sem
    hora o resultado não muda. Consulta nova em coluna DATETIME: use
    `ATE_FIM_DO_DIA`, nunca `<=`/`BETWEEN` com a data pura.
  - `@auditar` loga nome + argumentos de cada tool (rastreabilidade do piloto;
    o "quem" virá com OAuth) e **devolve o resultado já em JSON compacto**
    (desde 16/12/2026): o FastMCP serializa o dict com `indent=2`, o que
    inflava as respostas em 25–70% (500 itens de compra = 547 mil caracteres).
    Mesmo serializador (`pydantic_core.to_json`), mesmo conteúdo, sem
    indentação. Só funciona porque nenhuma tool tem schema de saída (retorno
    `dict` puro) — uma tool com retorno tipado receberia a string e falharia
    na validação. `_serializar()` converte datas para ISO antes de devolver ao
    modelo; nas tabelas compactas, `_celula()` também devolve Decimal como
    número e tira a hora zerada das datas.
- `busca.py` — busca semântica (fora das camadas do ERP): embute a consulta com
  o mesmo `bge-m3` da ingestão e consulta a coleção `ambi_conhecimento` (a
  mesma que o pipeline grava). Clientes ChromaDB/Ollama são singletons
  **lazy** (o import não falha com o ChromaDB fora). Teto próprio de
  resultados (`_capar_busca`, 1..20). O achado "singleton não reconecta após
  restart do ChromaDB" já foi analisado (jun/2026) e descartado: o pool httpx
  reconecta sozinho.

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

## PROPACK (filial 63_1) — escopo de filial na gold do ERP

Adicionada em 17/11/2026. A PROPACK (COD_EMPRESA 63 + COD_FILIAL 1) já está
na gold (`sk_filial = '63_1'`); não há ETL novo. Fabrica tecido (TC/TL), fio
DTEX, alça, cadarço, bobina e resinas para as empresas do grupo. As consultas
são as do `erp/repositorio.py` com o kwarg `filial` (constante
`FILIAL_PROPACK`, nunca input do modelo): com `filial`, o escopo é a filial
inteira e o `GRUPO_NEGOCIO` **não** se aplica (`_aplicar_escopo`). Sem
`filial`, o SQL das tools BAG é o mesmo de antes (o smoke test 32 confere).

Pegadinhas (confirmadas contra os dados em 17/11/2026):
- **O faturamento não tem os clientes do grupo.** O ETL do lakehouse
  (`consultas/faturamento.sql`) exclui `COD_CLIENTE` 6, 377, 1280, 8, 7, 2886
  (PROPACK Brasil, AMBBAG ×2, Veneto, Vera Food, GW BAG); o de pedidos só
  exclui 6 e 377. A AMBBAG (sk 1280) responde por ~88% do valor de pedidos da
  PROPACK desde 2025 e está **só nos pedidos**. Por isso as tools de
  faturamento avisam "só terceiros" e o fornecimento ao grupo se lê pelo
  `pct_atendimento` dos pedidos. O smoke test falha se o ETL mudar isso.
  **Desde 04/12/2026** essas vendas estão na `fato_faturamento_interno`
  (param `clientes='grupo'|'todos'` das tools `propack_*faturamento*`), que é
  a visão completa: os pedidos não têm a AMBBAG sk 377 nem a PROPACK Brasil
  (sk 6), e em 2026 a sk 377 faturou mais que a 1280.
- **Margem sem custo.** Nas linhas TEXTIL/OUTROS da PROPACK o ERP não traz
  CPV e grava `vlr_unit_mc == vlr_liquido_unit` (margem ≈ 80% = preço
  inteiro). No escopo de filial, `_margem()` anula a margem onde
  `vlr_total_cpv` é nulo — hoje só o BAG (CFN-) da PROPACK tem margem. A regra
  **não** vale para o escopo BAG: há 1.484 linhas BAG antigas sem CPV com
  margem calculada pelo ERP.
- **O BAG da PROPACK (CFN-) aparece nas duas famílias** de tools (BAG e
  `propack_*`): nunca somar.
- **Ordens de produção** (`fato_ordens_producao`, escrita pelo
  `ETLLakehouseOP` quase em tempo real e compartilhada com o app de corte):
  grão OP (`num_op` PK), janela só desde 01/01/2025. `qtd_produzir` é a
  quantidade **programada** e não tem unidade de medida — o resumo devolve
  `materiais_distintos`; com mais de 1, a soma não é volume. `status_op`:
  A/P ativas, C/F encerradas, há nulos (o significado exato de P e C não está
  documentado na origem). `cod_material` == `dim_produtos.sk_produto` (100%).
- **OPs das fábricas de bag (desde 04/12/2026)** — mesma tabela, escopo
  oposto: as tools `producao_*` cobrem tudo **menos** a 63_1 (60_1
  Cafelândia, 60_2 CLI, 69_1 GW, 61_1 STE; `filial='63_1'` é recusada), então
  as duas famílias nunca se sobrepõem. Smoke test seção 37. Pegadinhas
  (confirmadas em 04/12/2026):
  - **ORIGEM** = produto final (sem `op_origem`); **FILHA/derivada** =
    componente cortado/impresso (`INT CORPO`, `INT ALCA`...; sempre com
    `op_origem`). Até 3 níveis (a `INT IMPRESSAO` gera o corte do corpo):
    `op_raiz` **não** é a raiz verdadeira nesses casos — a família é montada
    por CTE recursiva. A família atravessa filiais (bag da GW cortado em 60_1).
  - **Dados com ciclo:** 17 derivadas com `op_origem = num_op` e um ciclo de 2
    OPs; 248 com pai fora da base (320 derivadas sem origem alcançável). A
    CTE guarda o caminho (`FIND_IN_SET`) — sem isso entra em loop até o teto.
  - Quantidade da derivada = peças do **componente** (4.000 bags = 16.000
    alças): nunca somar com a origem; o resumo usa `tipo='origem'` por padrão.
    Um componente pode ter várias derivadas (reprogramação/complemento).
  - **"Origem BAG" não é só bag:** por `linha_produto`, CFN- (bag de linha),
    AM- (amostra), GW- e INT (componente avulso, ~6% das peças). Bags =
    `linha='CFN-'`. O `GRUPO_NEGOCIO` não se aplica (as derivadas são OUTROS
    no cadastro e sumiriam).
  - **Status não é "em produção":** muitas OPs nunca são encerradas (60_2:
    1.143 das 1.444 origens ativas com mais de 90 dias; STE quase não
    encerra) e o status da derivada é independente do da origem — as tools
    devolvem `aviso`.
  - Bag ↔ FITEC: `cod_material` == `fitec.cod_sistema` em 100% das OPs CFN.
  - `des_geral` traz `\n` no fim em ~10% das OPs (`_DESC` limpa).
  - A `dim_produtos` não tem índice: `EXISTS` correlacionado nela estoura o
    timeout do Hostgator — use JOIN.
- Cotações (5) e amostras (109) da PROPACK ficaram de fora de propósito
  (volume irrelevante).

## RC Genética (filial 66_1) — pecuária, escopo de filial

Adicionada em 16/12/2026, a pedido ("tools separadas por filial"). Gado
bovino de genética, esterco e, desde abr/2026, leite a granel para a Vera
Food. Mesma gold, mesmo padrão da PROPACK (`FILIAL_RC_GENETICA`, nunca input
do modelo): todo produto da RC é OUTROS no cadastro e sumia no escopo BAG.
Despesas e quadro de pessoal da RC já saíam pelas tools do grupo
(`filial='66_1'`). Código: `erp/rc_genetica.py` (pedidos) + as consultas de
faturamento do repositório com `filial`; smoke test seção 41.
- **O ERP não baixa os pedidos da RC:** nas linhas com nota, `qtd_faturada`
  = 0 e status PENDENTE (104 de 104 em 16/12/2026), com a nota cobrindo o
  pedido. Por isso as `rcgenetica_*pedidos` não usam status/pendente/
  atendimento da fato_pedidos: a `situacao` (faturado|parcial|sem_nota) e o
  faturado vêm das notas (terceiros + interno) pelo vínculo
  `sk_pedido_origem` + `sk_produto` (o smoke test exige o item único por
  pedido × produto). `pct_faturado` é por VALOR. "sem_nota" não é carteira
  aberta: 16 linhas (R$ 1,8 mi, 2024-2025) podem ser pedidos cancelados sem
  baixa.
- A nota da Vera Food (sk 7) vai para o interno, mas o pedido dela está na
  fato_pedidos (lote de 249 cabeças, dez/2023, R$ 3,4 mi).
- **Sem custo:** nenhuma linha da RC tem CPV (o smoke test falha se passar a
  ter); as tools tiram da resposta os campos de margem/comissão.
- Unidades: gado em cabeças, esterco em kg, leite em litros: quantidade só é
  volume por produto. Um vendedor (VENDA DIRETA); clientes quase todos
  pessoas físicas. 44 notas (R$ 1,7 mi) têm pedido fora da fato_pedidos.
- **As outras filiais fora do BAG não ganharam tools, de propósito** (dados
  de 16/12/2026; a PROSPER ganhou as suas em 17/12, seção abaixo): Empório
  (73_1) só tem o laticínio do NDC (R$ 7 mil de notas) — coberto pelas
  `ndc_*`; VECES (67_1) só tem mar–mai/2024 (R$ 70 mil); EMPRESA_74 (74_1), 6
  linhas em ago/2026; 60_4 (CLI), 1 linha; PROPACK PARAGUAI (71_1), nada.
  Cotações, amostras, OPs e compras da RC não existem na gold (as consultas
  de OCs e de prazo do ETL só incluem as empresas 60/61/63/69 e 60/63).

## PROSPER (filial 62_1) — laticínio e leite a granel, escopo de filial

Adicionada em 17/12/2026, a pedido do Rubens (as vendas à Laticínios
Tirolez). Mesmo padrão da PROPACK (`FILIAL_PROSPER`, nunca input do modelo),
sem módulo próprio: as consultas do repositório com `filial`. Smoke test
seção 42.
- **O leite fluido a granel (sk 22775) só aparece aqui.** O coletor do NDC
  (`C:\projetos\dw-amb\coletores\faturamento_ndc\coletor.py`) filtra
  `NOT LIKE '%GRANEL%'` em faturamento e pedidos, e o produto é OUTROS (some
  no escopo BAG). Vendido a laticínios de fev a out/2025: 276 notas, ~1,09
  mi L, R$ 3,11 mi — Tirolez (sk 4587) R$ 1,68 mi de fev a jul, Promissão
  R$ 1,44 mi de mar a out —, sem tributos e sem CPV (margem nula). A Tirolez
  só existe na gold nessas notas: sem pedido, cotação, CRM ou NDC. O smoke
  test falha se o granel aparecer no NDC. O granel da RC à Vera Food (desde
  abr/2026) é outra coisa: sai nas `rcgenetica_*` com `clientes='grupo'`.
- **Buracos de vínculo:** as notas do granel têm `sk_pedido_origem`, mas
  nenhum desses pedidos está na `fato_pedidos`; e os pedidos de gado de 2024
  (R$ 5,8 mi, ATENDIDOS) não têm nota na gold.
- **O laticínio (LEIT/IOGU/QUEI, desde ago/2025) é o mesmo das `ndc_*`:** as
  notas batem mês a mês com a `gold_faturamento_ndc_venda`; os pedidos não
  (a `gold_pedidos_ndc` tem outro recorte: 4.020 linhas contra 9.563 na gold
  em 17/12/2026). Nunca somar as duas famílias. Diferente da RC, o ERP baixa
  os pedidos da PROSPER (ATENDIDO/PENDENTE servem).
- Margem: parte do laticínio tem CPV (~57% das notas); `_margem` anula onde
  não há (granel, avulsas). Avulsas: gado, telhas (2023–2024), ordenhadeira
  (2022), Hilux à STE (mar/2026, R$ 260 mil), silagem, esterco. Interno
  irrisório (AMBBAG, ~R$ 2 mil).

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

# Debug da busca semântica direto no ChromaDB (mesmo mecanismo da tool MCP)
& C:\ambi\pipeline\.venv\Scripts\python.exe consultar.py "cotacao big bags" --fonte whatsapp --n 5
& C:\ambi\pipeline\.venv\Scripts\python.exe consultar.py --stats   # só contagem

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

Único serviço em **Node.js** (ESM). Baileys `7.0.0-rc14` (pinado exato em
`@whiskeysockets/baileys`; o dist-tag `latest` aponta pra essa RC, `6.x` é
`legacy`). Pin envelhecido = o WhatsApp rejeita o cliente com **405**, que o
agente trata como transitório e fica em backoff infinito (parou a ingestão de
28 a 31/07/2026) — a correção é subir o Baileys. Sempre a partir de
`C:\ambi\agente-whatsapp`:
```powershell
npm install                              # instala deps (baileys, pino, qrcode-terminal, dotenv)

# 1) PAREAR (foreground, uma vez): imprime QR -> escanear em Aparelhos conectados
node index.js                            # (== npm run parear) Ctrl+C apos "WhatsApp conectado"

# 2) Instalar como serviço NSSM — RODAR COMO ADMINISTRADOR (só após parear)
& C:\ambi\agente-whatsapp\instalar_servico.ps1   # cria ambi-whatsapp

Get-Content C:\ambi\logs\agente-whatsapp.log -Wait -Tail 30   # acompanhar

# Diagnóstico em um comando (serviço + log; exit 0 = saudável, 1 = problema; sem admin)
powershell -ExecutionPolicy Bypass -File C:\ambi\agente-whatsapp\verificar_conexao.ps1
# Versão p/ o Agendador de Tarefas: mesmo check + evento de Erro no Event Log
# (+ e-mail se -SmtpServer/-De/-Para). -TestAlert força o caminho de alerta.
powershell -NoProfile -ExecutionPolicy Bypass -File C:\ambi\agente-whatsapp\monitorar_conexao.ps1
```
Runbook completo de pareamento/reconexão: [docs/runbook-whatsapp.md](docs/runbook-whatsapp.md).

Sem test runner. As decisões críticas são funções puras exportadas para teste
ad hoc — `acaoParaCodigo` (`conexao.js`) e `montarJanelas` (`backfill.js`).
Importar não conecta ao WhatsApp, mas o `config.js` exige o `.env` com token:
```powershell
node --input-type=module -e "const { acaoParaCodigo } = await import('./src/conexao.js'); console.log(acaoParaCodigo(500))"
```

Arquitetura (`src/`): `config.js` (.env explícito; valida token,
`WHATSAPP_ESCOPO` e `BACKFILL_*` no boot), `logger.js` (pino; **logger do
Baileys travado em `warn`** e separado do da app — em debug/trace o Baileys vaza
corpos de mensagem; `redact` defensivo), `escopo.js` (`chatNoEscopo`: predicado
**único** de escopo, usado por duas camadas que precisam concordar —
`shouldIgnoreJid` no socket, que descarta antes de decriptar, e o filtro do
handler), `conexao.js` (makeWASocket + máquina de reconexão: single-flight +
geração + backoff; `411` terminal **sem apagar sessão**, `401/500` apagam a
sessão e exigem re-pareamento, `515` com cap; a decisão fica em
`acaoParaCodigo`), `mensagens.js` (handler `messages.upsert`: `type` `'notify'`
(ao vivo) **e** `'append'` (backlog offline reentregue no reconnect — até ~100
msgs; ver runbook); escopo `grupos|privado|todos`, default `todos`: grupos
`@g.us` + DM `@s.whatsapp.net`/`@lid`; status/broadcast/newsletter sempre fora;
`extractMessageContent` antes de ler texto p/ cobrir efêmeras/view-once),
`buffer.js` (janela de conversa por chat, crash-safe: escrita atômica
tmp+rename, fila de saída durável `outbox/`, dedup intra-janela por id,
fronteira **estável** p/ casar com a dedup por hash do pipeline),
`clientePipeline.js` (POST `/ingest`, bearer, retry/backoff, `400/422`=descarta,
transitório=mantém na outbox), `backfill.js` (ver abaixo). Decisões fixas: em DM
não há `groupMetadata`, então `chat_nome`/autor caem para `pushName`/jid; ignora
histórico do pareamento; QR só em TTY (em serviço, QR = sessão inválida → log
fatal). Estado operacional em `agente-whatsapp/estado/` (gitignored; contém
texto de conversa). **Privacidade/LGPD:** `privado` e `todos` capturam conversas
pessoais 1:1 — o default é `todos`.

**Pegadinha:** Windows não tem SIGTERM real — o NSSM para via console ctrl event;
o agente ouve `SIGINT`/`SIGTERM`/`SIGBREAK` e sela os buffers no shutdown
(`AppStopMethodConsole` dá a janela).

**Pegadinha (incidente de 11/09/2026):** `badSession` (500) segue o mesmo
caminho do `loggedOut` (401): `apagarSessao()` e, em serviço, parada fatal. Um
`stream:error 500` foi tratado assim, as credenciais foram apagadas e o agente
ficou 7 dias fora. O mapeamento 500 → apagar sessão **continua** em
`acaoParaCodigo`.

**Backfill (`src/backfill.js`)** — recupera do **celular** as mensagens de um
intervalo perdido (downtime longo, que o `type:'append'` não cobre) via
on-demand history sync. Liga só com `BACKFILL_DESDE` no `.env` (ISO ou epoch em
segundos; `BACKFILL_ATE` default = agora) e roda em **dry-run por padrão** — só
ingere com `BACKFILL_DRYRUN=0`, depois de conferir o log. Mecanismo: a 1ª
mensagem ao vivo de cada chat após religar vira âncora → `fetchMessageHistory`
pagina para trás até `BACKFILL_DESDE` → as janelas são remontadas com os
timestamps originais e vão direto para a outbox (`buffer.enfileirarFechada`),
nunca para o mapa de janelas ao vivo; `origemId` = `jid:tsInicio`, então o que
já foi ingerido cai na dedup. O handler de `messaging-history.set` só aceita
`syncType` ON_DEMAND (o histórico do pareamento continua ignorado). Limites:
chat sem mensagem nova não ganha âncora; o celular precisa estar online; o
WhatsApp pode devolver incompleto ou não responder (daí o timeout por chat).
Progresso em `estado/backfill.json`.

## Ambiente Windows — pegadinhas conhecidas

- `Invoke-WebRequest` exige `-UseBasicParsing` (IE não configurado no Server).
- `winget` não existe nesta VM; instalar por download direto.
- PowerShell: aspas em pacotes pip com colchetes — `"uvicorn[standard]"`.
- Python default é o 3.13; usar `py -3.11` sempre para os venvs do projeto.
- ChromaDB escuta **só em `::1`** (IPv6 loopback): use `localhost:8012`;
  `127.0.0.1:8012` recusa conexão e parece queda. Ollama e pipeline, ao
  contrário, escutam em `127.0.0.1`.
- **O app de bandeja do Ollama (`ollama app.exe`) não pode rodar** (incidente
  de 05 a 17/11/2026). Ele se auto-atualiza: em 05/11 o instalador apagou
  `lib\ollama` (onde fica o `llama-server.exe`), não conseguiu trocar o
  `ollama.exe` em uso pelo `ambi-ollama`, abortou e a reversão não restaurou a
  pasta. Desde então todo `/api/embed` deu 500 "llama-server binary not
  found": ingestão do WhatsApp e `buscar_conhecimento` fora por 12 dias (a
  outbox segurou 260 janelas, sem perda). Além disso, o app sobe um
  `ollama serve` próprio na 11434, que impede o serviço de subir. O atalho
  saiu do Startup (guardado em `%LOCALAPPDATA%\Ollama\Ollama.lnk.desativado`).
  Para atualizar o Ollama: parar o serviço, rodar
  `OllamaSetup.exe /VERYSILENT /NORESTART /SUPPRESSMSGBOXES`, matar
  `ollama app`/`ollama` (o instalador abre o app) e religar o serviço.
  Sintoma rápido: `GET /health` do pipeline fica 200, mas o
  `ingestao.smoke_test` falha no embed.

## Documentação de apoio

- [docs/arquitetura.md](docs/arquitetura.md) — referência detalhada e o porquê
  de cada decisão (data-base 11/06/2026: cobre só a Fase 1).
- [docs/acesso-externo.md](docs/acesso-externo.md) — túnel, proxy, URL secreta
  do conector e runbook de falhas.
- [docs/seguranca.md](docs/seguranca.md) — endurecimento aplicado.
- [docs/runbook-whatsapp.md](docs/runbook-whatsapp.md) — pareamento, reconexão,
  tabela de códigos de desconexão.

## Perfil do desenvolvedor

Cientista/analista de dados. Forte em Python, FastAPI, MySQL, Oracle SQL,
pandas, Power BI. Node.js só para o agente Baileys. Respostas diretas e
técnicas, sem preâmbulo. Ao gerar código: sempre com tratamento de erro,
logging e `.env`. Decisões de arquitetura em aberto: apresentar opções com
prós/contras antes de recomendar.
