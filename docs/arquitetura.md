# AMBI — Arquitetura Detalhada (da VM ao fim da Fase 1)

> Documento de referência técnica completa. Explica **cada camada** do sistema —
> da configuração base da VM até a entrega da Fase 1 em produção — e o **porquê
> de cada decisão**. Escrito para quem quer entender o sistema de ponta a ponta,
> sem precisar abrir o código.
>
> **Data-base:** 11/06/2026 · **Estado:** Fase 1 entregue e em operação.
> Para o resumo executivo (não-técnico), ver [status-report-2026-06-10.md](status-report-2026-06-10.md).
> Para o detalhamento de segurança, ver [seguranca.md](seguranca.md).
> Para o detalhamento do acesso externo, ver [acesso-externo.md](acesso-externo.md).

---

## 0. Visão geral em uma figura

O que a Fase 1 entrega: **o diretor pergunta em português, dentro do Claude, e
recebe dados ao vivo do ERP.** O caminho que uma pergunta percorre:

```
┌─────────────────┐   "Quais cotações quentes estão abertas?"
│  Diretor         │
│  (Claude Cowork) │  pergunta em linguagem natural
└────────┬─────────┘
         │ 1) HTTPS público (internet)
         ▼
┌──────────────────────────────────────────────┐
│  VPS HostGator  (grupoamb.app.br)            │
│  mcp.grupoamb.app.br  — Apache + AutoSSL      │  2) termina o TLS, injeta o
│  ProxyPass  /c/<segredo>/  → 127.0.0.1:18011  │     bearer token, repassa
└────────┬─────────────────────────────────────┘
         │ 3) túnel SSH reverso (já estabelecido de dentro pra fora)
         ▼
┌──────────────────────────────────────────────┐
│  VM Windows Server 2022   (C:\ambi)          │
│  ambi-tunel → 127.0.0.1:8011                  │  4) entrega no MCP server local
│                                                │
│  ambi-mcp-server (FastMCP / uvicorn, 8011)    │  5) valida bearer, escolhe a tool,
│   └── pacote erp/  (consultas parametrizadas) │     monta SQL parametrizado
└────────┬─────────────────────────────────────┘
         │ 6) conexão MySQL outbound (usuário read-only ambi_ro)
         ▼
┌──────────────────────────────────────────────┐
│  MySQL camada gold  (VPS, porta 3306)        │  7) devolve as linhas
│  wwgrup_lakehouse_gold  (fato_* + dim_*)      │
└──────────────────────────────────────────────┘
```

O resultado volta pelo mesmo caminho. **Nenhuma porta de entrada foi aberta na
VM** — o túnel sai de dentro para fora (passo 3). O MCP server **não fala com
nenhum modelo de IA**; quem "pensa" é o Claude na nuvem, que apenas decide qual
ferramenta chamar e com quais argumentos.

---

## 1. A VM — base de tudo

### 1.1 O que é e por que on-premises

- **Máquina:** Windows Server 2022 Standard, 16 GB RAM, **sem GPU**, raiz do
  projeto em `C:\ambi`.
- **Por que on-premises (e não nuvem):** os dados são corporativos e sensíveis
  (clientes, preços, margens, faturamento). Manter o processamento dentro da
  infraestrutura da empresa reduz superfície de exposição e custo recorrente. A
  VM já existia e era paga — **custo de infraestrutura nova = R$ 0**.
- **Por que sem GPU importa:** condiciona toda a escolha de modelos locais. Sem
  GPU, qualquer IA local roda em CPU — o que descarta modelos grandes e obriga a
  escolher modelos pequenos/eficientes (ver §6, Ollama). É a restrição física
  que mais influencia a arquitetura local.

### 1.2 Runtimes instalados e por quê

| Componente | Versão | Por que esta escolha |
|------------|--------|----------------------|
| **Python** | 3.11.9 (via `py -3.11`) | É o runtime de 4 dos 5 serviços. Fixado em 3.11 (não no 3.13 default da VM) porque várias libs do stack de dados/IA (onnxruntime, chromadb, numpy) ainda tinham rodas/compatibilidade mais estáveis no 3.11 na época. O 3.13 coexiste como default do sistema; o projeto **sempre** usa `py -3.11`. |
| **Node.js** | 24 LTS + npm | Necessário **só** para o agente WhatsApp (Baileys é uma lib Node). Nada mais do projeto usa Node. |
| **NSSM** | 2.24 (`C:\ambi\nssm\nssm.exe`) | Transforma qualquer executável (python.exe, ssh.exe) em **serviço do Windows** com auto-start, restart automático e log rotativo. É a peça que faz tudo "subir sozinho" quando a VM liga ou um processo cai. |
| **Git for Windows** | — | Requisito do Claude Code no Windows + versionamento local do projeto. |

### 1.3 A decisão dos venvs isolados (uma venv por serviço)

Cada serviço Python tem **seu próprio ambiente virtual** (`.venv`):

```
C:\ambi\pipeline\.venv
C:\ambi\mcp-server\.venv
C:\ambi\agente-email\.venv
C:\ambi\agente-arquivos\.venv
C:\ambi\chromadb\.venv      ← venv dedicado só do ChromaDB
```

**Por quê:** serviços diferentes têm dependências que podem conflitar (versões
de numpy, de FastAPI, do SDK do ChromaDB). Um venv compartilhado significa que
atualizar uma lib para um serviço pode quebrar outro. Venvs isolados tornam cada
serviço **independentemente atualizável e reproduzível**, ao custo de um pouco
mais de disco (irrelevante aqui). Todos no mesmo Python 3.11.9 para evitar
divergência de runtime.

**Regra operacional:** nunca invocar `python` do PATH; sempre o do venv:
```powershell
& C:\ambi\<servico>\.venv\Scripts\python.exe <script>
```

### 1.4 Pegadinhas do ambiente Windows (registradas para não repetir)

Estas custaram tempo e estão documentadas para a próxima pessoa:

- `Invoke-WebRequest` exige `-UseBasicParsing` (o IE não está configurado no
  Server, e sem isso o cmdlet trava tentando usar o motor do IE).
- `winget` **não existe** nesta VM — instalações são por download direto.
- Em pip, pacotes com colchetes precisam de aspas no PowerShell:
  `"uvicorn[standard]"`.
- O Python default é 3.13; **sempre** `py -3.11` para os venvs do projeto.
- Após instalar o Claude Code, o PATH não atualiza na sessão atual — **fechar e
  reabrir** o PowerShell.

---

## 2. NSSM — por que tudo é serviço (e não script solto)

Cada componente de longa duração roda como **serviço NSSM** com prefixo
`ambi-*`. Listar o estado de todos:

```powershell
Get-Service ambi-*
```

Serviços da Fase 1:

| Serviço NSSM | O que roda | Porta | Auto-start | Log |
|--------------|-----------|-------|------------|-----|
| `ambi-chromadb` | Servidor ChromaDB | 8012 | sim | `logs/chromadb.log` |
| `ambi-mcp-server` | MCP server (FastMCP/uvicorn) | 8011 | sim | `logs/mcp-server.log` |
| `ambi-tunel` | Túnel SSH reverso (ssh.exe) | — | sim | `logs/tunel.log` |

**Por que serviço e não `python servidor.py` num terminal:**

1. **Sobrevive a reboot** — `SERVICE_AUTO_START` sobe tudo quando a VM liga, sem
   intervenção humana.
2. **Reinício automático** — se o processo morre (exceção, queda de rede), o
   NSSM o reinicia. No túnel, isso substitui o `autossh`: o `ssh.exe` nativo,
   configurado para morrer ao detectar queda, é ressuscitado pelo NSSM.
3. **Log rotativo** — `AppRotateFiles 1` + `AppRotateBytes 10485760` (10 MB)
   evita log infinito enchendo o disco.
4. **Roda sem usuário logado** — o serviço roda como `SYSTEM`; não depende de
   ninguém estar com sessão aberta na VM.

Padrão de instalação (espelhado em todos): script `instalar_servico.ps1` que
configura `AppDirectory`, `AppStdout/Stderr` apontando pro mesmo log, rotação,
auto-start e descrição. O do MCP ainda **valida o `.env` antes de instalar** —
aborta cedo se `MCP_BEARER_TOKEN` estiver vazio, senão o serviço subiria e
morreria no boot (ver §5.2).

---

## 3. A camada de dados (MySQL camada gold) e a decisão de NÃO espelhar

### 3.1 Onde os dados vivem

Os dados do ERP **não estão na VM**. Vivem num **MySQL no VPS HostGator**
(`grupoamb.app.br:3306`), no schema `wwgrup_lakehouse_gold` — a **camada gold**
de um data warehouse que já é alimentado por um ETL externo (fora do escopo do
AMBI).

### 3.2 Modelo dimensional (star schema)

A camada gold é um **modelo dimensional**: tabelas `fato_*` (eventos de negócio)
ligadas a tabelas `dim_*` (entidades) por **surrogate keys** (`sk_*`).

| Entidade | Tabela fato | Linhas | Coluna de data (indexada) |
|----------|-------------|--------|---------------------------|
| Cotações | `fato_cotacoes` | 7.242 | `data_inclusao` |
| Pedidos | `fato_pedidos` | 12.236 | `data_emissao` |
| Faturamento | `fato_faturamento` | 14.485 | `data_faturamento` |
| Amostras | `fato_fat_amostras` / `fato_pedidos_amostras` | 1.440 / 1.572 | `data_amostra` / `data_emissao` |

Dimensões: `dim_clientes` (2.023), `dim_vendedores` (55), `dim_produtos`
(1.675), `dim_filial` (11), `dim_calendario`.

**Correspondência de chaves** (mapeada e confirmada contra o schema):
```
fato.sk_cliente  → dim_clientes.sk_cliente
fato.sk_vendedor → dim_vendedores.sk_vendedor
fato.sk_produto  → dim_produtos.sk_produto
fato.sk_filial   → dim_filial.sk_filial_id   ← o nome difere na dimensão!
```

**Pegadinha de performance:** as `fato_`/`dim_` **não têm PK nem índice em todas
as colunas**. As colunas de **data** nas fato_ têm índice — por isso as consultas
**sempre filtram por data** para ter desempenho. Filtrar por colunas sem índice
faria full scan.

### 3.3 A assimetria do filtro de linha de negócio (GRUPO_NEGOCIO)

Detalhe sutil do warehouse que afeta a corretude das respostas:

- `fato_cotacoes`, `fato_fat_amostras`, `fato_pedidos_amostras` **têm coluna
  própria `negocio`** — a classificação **comercial** (BAG / OUTROS / SACARIA).
  É a fonte autoritativa; filtramos nela.
- `fato_pedidos` e `fato_faturamento` **NÃO têm `negocio`** — só dá para escopar
  pela classificação do **produto** em `dim_produtos.grupo_negocio` (outra
  taxonomia: BAG / LINER / OUTROS / SACARIA / TEXTIL).

**Consequência:** "cotações BAG" (critério comercial) e "pedidos BAG" (critério
de produto) são universos definidos por **critérios diferentes** — não são
comparáveis 1:1. **Isto é característica do data warehouse, não bug do AMBI.** O
código trata cada caso na coluna certa e isso está documentado no
[repositorio.py](../mcp-server/erp/repositorio.py) para ninguém "corrigir" por
engano.

### 3.4 A decisão central: NÃO espelhar o ERP localmente

> **Decisão:** o MCP server consulta o MySQL **direto, sob demanda**, via
> consultas parametrizadas. **Sem cópia local, sem cache a invalidar.**

**Por quê:**

1. **A camada gold já é destino de um ETL.** Espelhá-la na VM seria um ETL do
   ETL — duplicação de pipeline para nada.
2. **Volume baixíssimo:** a maior tabela tem ~14k linhas. Não há problema de
   escala que justifique cópia local. Uma consulta filtrada por data responde em
   milissegundos.
3. **Dados sempre frescos:** consulta ao vivo = o diretor vê o estado **atual**
   da operação, sem janela de defasagem de sincronização.
4. **Nada a invalidar:** cache que não existe não fica velho nem precisa de
   lógica de invalidação. Menos código, menos bug.

**Trade-off aceito:** dependência da disponibilidade do MySQL remoto e da rede.
Mitigado por: timeouts curtos (`connect_timeout=10s`, `read_timeout=30s`) e
conexão por operação (sem pool ocioso que o servidor compartilhado HostGator
derrubaria — ver §4.2).

A camada `erp/` é, portanto, uma **camada de repositório** (funções de consulta
tipadas), não uma cópia de dados. O MCP server a importa.

### 3.5 Escopo de dados da Fase 1

Há também um **CRM transacional** no banco (`crm_kanban`, `crm_acoes`,
`crm_recomendacoes`, `agenda_comercial`, `usuarios`). **Decisão: fora do escopo
da Fase 1** — sincronizamos/consultamos **apenas `fato_*` + `dim_*`**. Manter o
escopo enxuto reduz superfície e foca no valor imediato (consulta comercial).

---

## 4. A camada `erp/` — repositório de consultas

Localização: [`mcp-server/erp/`](../mcp-server/erp/). Três peças:

### 4.1 `conexao.py` — gerência de conexão

- Expõe um **context manager** `obter_cursor()` que abre conexão, entrega um
  cursor pronto e **fecha tudo no fim** (inclusive em caso de erro).
- **Decisão: conexão por operação, sem pool persistente.** Por quê: o volume é
  baixo (não há custo de reabrir) e o servidor compartilhado HostGator derruba
  conexões ociosas por timeout — um pool persistente acumularia conexões mortas.
  Abrir/fechar por operação é mais robusto neste ambiente.
- **`.env` com caminho explícito:** `load_dotenv(Path(__file__)...)`. Necessário
  porque, sob NSSM, o **diretório de trabalho do serviço não é** `mcp-server/`;
  um `load_dotenv()` sem caminho não acharia o arquivo. Pegadinha real,
  documentada no código.
- **`DictCursor` + `utf8mb4`:** retorna linhas como dicionários (chave = nome da
  coluna) e suporta o conjunto completo de caracteres (acentos, emojis).

### 4.2 `repositorio.py` — as consultas

Contém as **consultas-base** (genéricas, filtros opcionais combináveis:
`listar_pedidos`, `listar_cotacoes`, `listar_faturamento`,
`buscar_cliente_por_nome`, `buscar_vendedor_por_nome`) e as **tools
especializadas** construídas sobre elas (`cotacoes_abertas`, `pedidos_periodo`,
`resumo_faturamento`).

Princípios de segurança/corretude embutidos:

- **SQL 100% parametrizado** (placeholders `%s`) — **nunca** interpolação de
  input em string. Vale inclusive para `LIKE` (o termo entra como parâmetro
  `%termo%`) e `LIMIT`. Isso **elimina a superfície de SQL injection**.
- **`GROUP BY` por whitelist:** no `resumo_faturamento`, o usuário escolhe
  agrupar por `vendedor|cliente|segmento|mes`, mas a **expressão SQL** de cada
  grupo é um literal fixo num dicionário — só a **chave** é validada. O input do
  modelo nunca vira fragmento de SQL. (Detalhe fino: `DATE_FORMAT` usa `%%`
  porque a query é parametrizada e o pymysql escapa `%` literal.)
- **Resolução de dimensões:** as fato_ guardam `sk_*`; as consultas fazem
  `LEFT JOIN` nas dim_ para devolver **nomes legíveis** (nome do cliente,
  vendedor, produto) em vez de números opacos.
- **Ordenação útil ao negócio:** `cotacoes_abertas` ordena por
  `FIELD(temperatura, 'QUENTE','MORNO','FRIO','NULO')` e depois por data — o
  diretor vê primeiro o que está **quente e pendente**.
- **Limite padrão** (`LIMITE_PADRAO = 200`) em toda consulta — nunca devolve a
  tabela inteira.

### 4.3 `smoke_test.py` — validação ponta a ponta

Script que valida conexão + amostras de cada consulta. Rodado a cada mudança
estrutural; é o "está tudo de pé?" antes de subir o serviço.

---

## 5. O MCP server — o coração da Fase 1

Arquivo: [`mcp-server/servidor.py`](../mcp-server/servidor.py). Roda como serviço
`ambi-mcp-server` na **porta 8011**.

### 5.1 O que é MCP e por que ele

**MCP (Model Context Protocol)** é o protocolo aberto que o Claude usa para
descobrir e chamar **ferramentas** (tools) externas. O MCP server **publica
ferramentas**; o Claude (na nuvem) decide **quando** e **com quais argumentos**
chamá-las, com base na pergunta do usuário.

**Ponto crítico de arquitetura:** o MCP server **não fala com nenhum modelo de
IA nem usa chave da Anthropic.** Ele só:
1. publica a lista de tools (com descrições que ensinam o Claude a usá-las),
2. recebe chamadas de tool já decididas pelo Claude,
3. executa a consulta no ERP e devolve as linhas.

A "inteligência" (entender o português, escolher a tool, formatar a resposta)
acontece no Claude, na nuvem. Isso mantém a VM simples e sem dependência de
GPU/modelo grande para o fluxo de ERP.

- **Framework:** FastMCP (do SDK MCP oficial) sobre **uvicorn**.
- **Transport:** `streamable-http` — é o que o Claude Cowork consome.

### 5.2 As 5 tools publicadas

| Tool | O que faz |
|------|-----------|
| `cotacoes_abertas` | Cotações em aberto, priorizadas por temperatura; filtros opcionais por vendedor e temperatura |
| `pedidos_periodo` | Pedidos emitidos num período (datas ISO); flag `apenas_pendentes` para o que não foi atendido |
| `resumo_faturamento` | Faturamento agregado por vendedor / cliente / segmento / mês |
| `buscar_cliente` | Resolve nome falado → `sk_cliente` (para usar como filtro) |
| `buscar_vendedor` | Resolve nome falado → `sk_vendedor` |

As duas últimas existem por um motivo de design: o usuário fala "pedidos da JBS",
mas o filtro real é por `sk_cliente` (um número). A descrição das tools **ensina
o Claude** a resolver o nome primeiro (`buscar_cliente`) e só então filtrar — um
fluxo de duas etapas orquestrado pelo próprio modelo.

### 5.3 Segurança no servidor (defesa em camadas)

Tudo isto está **no código do servidor**, não em configuração frágil:

1. **Bearer obrigatório no boot.** Se `MCP_BEARER_TOKEN` estiver vazio, o
   servidor **levanta `RuntimeError` e não sobe**. Não existe modo
   "sem autenticação". O instalador NSSM também valida isso antes de registrar o
   serviço (falha cedo, não no boot).
2. **Middleware de autenticação** (`BearerAuthMiddleware`): exige
   `Authorization: Bearer <token>` em **tudo**, exceto `GET /health`. Compara o
   token com **`secrets.compare_digest`** — comparação de tempo constante, que
   **neutraliza timing attacks**.
3. **`/health` sem auth**, no padrão do projeto
   (`{"status":"ok","service":"mcp-server"}`) — para o NSSM/monitoração checarem
   sem credencial.
4. **Teto rígido de linhas** (`_capar`, 1..500). O `limite` vem do modelo (input
   não confiável); sem teto, um valor enorme permitiria **exfiltrar a base toda**
   ou estourar memória numa chamada. Provado: `limite=999999` é capado.
5. **Proteção anti-DNS-rebinding** (`TransportSecuritySettings`): o SDK valida o
   header `Host`. Por isso o host público (`mcp.grupoamb.app.br`) precisa estar
   na whitelist (`MCP_HOST_PUBLICO`), senão requisições legítimas vindas do proxy
   levam `421 Invalid Host header`.
6. **Log de auditoria** (decorator `auditar`): cada chamada de tool é registrada
   (`TOOL <nome> args=<filtros>`) no log do serviço. Dá rastreabilidade do
   **quê/quando** no piloto; o **quem** (por usuário) virá com OAuth.

### 5.4 Por que um usuário MySQL read-only dedicado (`ambi_ro`)

Mesmo com o servidor só expondo tools de leitura, o **banco** é endurecido por
baixo:

- Antes: o MCP conectava como `wwgrup_admin@%` — `ALL PRIVILEGES ON *.*`,
  `SUPER`, `FILE`, `DROP`, conectável de qualquer host, com a senha em texto no
  `.env`. **Risco crítico:** um comprometimento do servidor daria controle total
  do banco.
- Agora: usuário **`ambi_ro`** com **apenas `SELECT ON wwgrup_lakehouse_gold.*`**,
  travado à origem **`138.186.1.166`** (o IP de saída da VM). Provado em
  produção: `SELECT` OK; `INSERT/UPDATE/CREATE/DROP` negados (erro 1142); outros
  schemas inacessíveis; conexão de outros IPs recusada.
- **Defesa em profundidade:** ainda que alguém burlasse a camada de aplicação, o
  banco fisicamente **não permite** escrita nem leitura fora da gold.
- **Caveat operacional:** se o IP de saída da VM mudar, atualizar o host do
  usuário (`RENAME USER ... TO 'ambi_ro'@'<novo_ip>'`) — 1 comando.

---

## 6. Ollama + modelos locais (provisionados, ainda não no fluxo da Fase 1)

A VM roda **Ollama** (servidor de modelos, CPU-only, porta 11434) com dois
modelos, **já instalados e validados**, mas que **só entram em uso nas Fases 2 e
3**:

| Modelo | Papel | Por que este |
|--------|-------|--------------|
| **`bge-m3`** | Embeddings (dim **1024**, métrica **cosseno**) | Modelo de embedding multilíngue forte, roda bem em CPU. A dimensão 1024 e a métrica cosseno são **fixadas** — trocar o modelo obriga reprocessar todo o backlog de vetores. |
| **`llama3.1:8b`** | Resumos, classificação, alertas | 8B é o maior que roda **com latência aceitável em CPU** nesta VM (sem GPU). Suficiente para resumir/classificar; não precisa do raciocínio do Claude para essas tarefas mecânicas. |

**Por que dois modelos diferentes:** embedding e geração são tarefas distintas.
`bge-m3` transforma texto em vetor (para busca semântica); `llama3.1:8b` gera
texto (resumo/classificação). Separar deixa cada um otimizado para seu papel.

**Por que local e não Claude para tudo:** as tarefas de massa da Fase 2/3
(gerar embedding de milhares de mensagens, classificar relevância) seriam caras
e lentas via API. Rodá-las localmente é grátis e mantém os dados na VM. O Claude
fica reservado para a interface conversacional (onde seu raciocínio agrega valor).

Estes modelos **não participam do fluxo de ERP da Fase 1** — estão prontos
esperando a ingestão da Fase 2.

---

## 7. ChromaDB — banco vetorial (provisionado, uso na Fase 2)

- Roda como serviço `ambi-chromadb` (porta **8012**, venv dedicado, log
  rotativo).
- **Papel:** armazenar os **embeddings** (vetores) do conteúdo não-ERP (WhatsApp,
  e-mail, arquivos) para **busca semântica**. Cada vetor carrega o metadado
  `embedding_model` (= `bge-m3`) — rastreabilidade de qual modelo o gerou,
  essencial porque trocar de modelo invalida os vetores antigos.
- **Por que existe já na Fase 1:** foi provisionado junto com a base de infra
  para a "estrada" estar pronta; **não é usado pelo fluxo de ERP** (que vai
  direto ao MySQL). Entra em ação na Fase 2.

---

## 8. Acesso externo — o problema mais difícil da Fase 1

**O desafio:** o Claude Cowork roda na nuvem; o MCP server roda na VM, em
`localhost:8011`, atrás do firewall corporativo. Como dar ao Claude uma **URL
HTTPS estável e autenticada** sem **abrir porta de entrada na VM** e sem
**depender de IP fixo da VM**?

### 8.1 Caminho de decisão (o que foi descartado e por quê)

| Opção | Status | Motivo |
|-------|--------|--------|
| **Tailscale Funnel** | ❌ Descartado (10/06) | A rede corporativa **bloqueia `*.tailscale.com` por DPI** (inspeção de SNI): o TCP 443 conecta, mas o handshake TLS é **resetado**. Sem alcançar o control plane, o Tailscale não opera. (`microsoft.com`/`example.com` passavam no mesmo teste — confirmando que o bloqueio era seletivo.) |
| **Cloudflare (named tunnel)** | ⏸️ Plano B | Viável, mas migrar os nameservers do `grupoamb.app.br` arrisca quebrar **MySQL 3306** e **e-mail (MX/SPF/DKIM)** se ficarem *proxied* (Cloudflare grátis não faz proxy de TCP arbitrário). Alternativa de risco zero (domínio separado) custaria ~US$10-15/ano. Adiado. |
| **Túnel reverso SSH → VPS próprio** | ✅ **Escolhido (Plano C)** | Ver abaixo. |

### 8.2 A solução escolhida — túnel reverso SSH para o VPS próprio

> **Insight-chave:** o destino do túnel é o **próprio servidor da empresa**
> (`grupoamb.app.br`), não um domínio de provedor de VPN. Por isso **escapa do
> bloqueio DPI** — o firewall não tem motivo para barrar tráfego SSH para a
> infraestrutura da própria empresa. (Confirmado: SSH de saída funciona —
> github/gitlab:22 abrem.)

Como funciona, peça por peça:

1. **VM → VPS (outbound):** o serviço `ambi-tunel` roda `ssh.exe` nativo do
   Windows com `-R 127.0.0.1:18011:127.0.0.1:8011`, conectando ao VPS na porta
   **22022**. Isso cria, **no loopback do VPS**, a porta 18011 que reflete o MCP
   server da VM.
   - `-N -T`: sem comando remoto, sem TTY — só o forward.
   - `ExitOnForwardFailure=yes` + `ServerAliveInterval=30`/`CountMax=3`: se o
     forward falha ou a conexão cai (~90s), o `ssh.exe` **morre** — e o **NSSM o
     reinicia** (com `AppRestartDelay 5000` para não martelar o VPS). É o
     comportamento de `autossh` reconstruído com NSSM + ssh nativo.
   - **Destino IPv4 explícito** (`127.0.0.1`, não `localhost`): no Windows,
     `localhost` no ssh pode resolver para `::1` (IPv6), onde o uvicorn
     (escutando IPv4) não está → `502`. Pegadinha real, corrigida.

2. **VPS expõe HTTPS:** o Apache/cPanel serve `mcp.grupoamb.app.br` com
   **AutoSSL (Let's Encrypt)** e faz `ProxyPass` para `127.0.0.1:18011` (a ponta
   do túnel). **DNS apenas aditivo:** só adiciona o subdomínio → risco
   baixíssimo, sem mexer no que já existe.

3. **Autenticação do túnel:** chave SSH **dedicada**, usuário **`ambitunel`**
   (`nologin`), restrita no `authorized_keys` do VPS a
   `restrict,port-forwarding` — **sem shell, só forward de porta**. Mesmo que a
   chave vazasse, ela não dá acesso ao VPS, só ao encaminhamento.

**Invariantes** (valem em qualquer opção de exposição):
- O `MCP_BEARER_TOKEN` **sempre** protege o `/mcp`.
- O túnel é **sempre outbound** — nenhuma porta de entrada na VM, sem IP fixo.
- Trocar de abordagem **não altera o `servidor.py`** — muda só a camada de
  exposição. Custo de migrar entre opções é baixo.

### 8.3 A rota secreta — limitação do conector do Claude

**O problema:** o conector customizado do Claude Cowork só suporta **OAuth** ou
**sem autenticação** — **não tem campo para header Bearer**. Ao receber `401`,
ele tenta registro OAuth, que o servidor não oferece → não conecta.

**A solução (trade-off consciente):** no proxy do VPS há uma **rota secreta**
`<Location /c/<segredo>/>` que **injeta o header `Authorization: Bearer`**
automaticamente. O conector usa a URL secreta **sem auth do seu lado**; o Apache
adiciona o bearer antes de repassar à VM.

- **Trade-off aceito:** o segredo fica **na URL**, que aparece nos logs de acesso
  do Apache **local do VPS** (legíveis só por root/dono da conta — não públicos).
- **Mitigação definitiva planejada:** **OAuth nativo no MCP server**, que dá
  **identidade por usuário** (cada diretor loga como ele mesmo, revogação
  individual) **e aposenta a rota secreta de uma vez.** É o **gate** antes de
  abrir além do piloto.

### 8.4 Runbook (problemas reais já resolvidos)

| Sintoma | Causa | Correção |
|---------|-------|----------|
| `502 Proxy Error` | ssh resolvia `localhost`→`::1` (IPv6); uvicorn só IPv4 | `-R` com `127.0.0.1` explícito |
| `421 Invalid Host header` | Anti-DNS-rebinding não conhecia o host público | `MCP_HOST_PUBLICO` no `.env` |
| `bad permissions` da chave | Serviço roda como SYSTEM; OpenSSH exige ACL restrita | `takeown` + `icacls` (só SYSTEM/Administrators) |
| `Connection reset` em loop na 22022 | Anti-brute-force do VPS após falhas repetidas de auth | Corrigir a causa da falha; bloqueio expira sozinho |
| Conector "não foi possível registrar no login" | Conector só faz OAuth/sem-auth | Rota secreta injetando o bearer (§8.3) |

---

## 9. Segurança — quadro consolidado da Fase 1

Detalhe completo em [seguranca.md](seguranca.md). Resumo por camada:

**Controles ativos (provados em produção):**
- SQL 100% parametrizado + `GROUP BY` por whitelist → **sem SQL injection**.
- Bearer obrigatório, comparado com `compare_digest` (anti-timing); boot recusa
  sem token.
- Anti-DNS-rebinding ligado.
- **Read-only em dois níveis:** tools só leem **e** o usuário MySQL (`ambi_ro`)
  fisicamente só faz `SELECT` na gold, travado ao IP da VM.
- Teto de linhas por chamada (≤500) → sem extração em massa.
- Túnel só `port-forwarding` + usuário `nologin`; backend só no loopback do VPS;
  **nenhuma porta de entrada na VM**; TLS válido (Let's Encrypt).
- `.env` com ACL endurecida (só SYSTEM/Administrators/dono).
- Log de auditoria de cada chamada de tool.

**Endereçado por correção na entrega:**
- Credencial god-mode → trocada por `ambi_ro` read-only.
- Token e segredo da URL expostos na implantação → **rotacionados** (antigos
  dão 401).
- `limite` sem teto → capado.

**Pendências registradas (nada "aceito e esquecido"):**
- **OAuth nativo** — gate antes de ampliar além do piloto (fecha identidade por
  usuário + remove a rota secreta).
- Rotacionar a senha do `wwgrup_admin` (exposta no histórico; coordenar com o
  time do ETL, que também a usa).
- Rate-limit no HTTPS público — **opcional/baixa prioridade** (token de 256 bits
  já torna brute force inviável; fail2ban **descartado** para não conflitar com
  o csf/lfd do cPanel em produção).

**Risco intrínseco (decisão de negócio, não patch técnico):**
- O processamento das respostas acontece na **nuvem da Anthropic** — inerente a
  usar IA em nuvem. Tratamento: termos contratuais (ex.: zero-retention/
  Enterprise), a ser ratificado pela diretoria.

---

## 10. Resumo das decisões e seus porquês (tabela de consulta rápida)

| Decisão | Alternativa rejeitada | Porquê |
|---------|----------------------|--------|
| On-premises (VM própria) | Nuvem | Dados sensíveis na infra da empresa; custo novo R$ 0 |
| Python 3.11 fixo (`py -3.11`) | 3.13 default | Compatibilidade de libs de dados/IA |
| Venv por serviço | Venv compartilhado | Isolar dependências conflitantes; atualização independente |
| Tudo como serviço NSSM | Scripts soltos | Auto-start, restart, log rotativo, roda sem login |
| Consultar MySQL ao vivo | Espelhar/cache local | ETL já existe; volume baixo; dados frescos; nada a invalidar |
| Conexão por operação | Pool persistente | HostGator derruba conexões ociosas |
| SQL parametrizado + whitelist | Interpolar input | Elimina SQL injection |
| MCP server sem IA/chave Anthropic | Embutir LLM na VM | Inteligência fica no Claude; VM simples, sem GPU |
| Usuário `ambi_ro` read-only travado ao IP | `wwgrup_admin` god-mode | Defesa em profundidade no banco |
| Túnel reverso SSH → VPS próprio | Tailscale / Cloudflare | Escapa do DPI; custo zero; URL na própria marca; sem abrir porta |
| Rota secreta injetando bearer | — (limitação do conector) | Único jeito hoje; trade-off consciente; OAuth nativo planejado |
| `bge-m3` (1024/cosseno) fixo | Trocar livremente | Trocar obriga reprocessar todo o backlog |
| `llama3.1:8b` local | Modelo maior / Claude p/ tudo | Maior que roda em CPU; tarefas de massa grátis e locais |

---

## 11. O que vem depois (contexto de planejamento)

A Fase 1 construiu a **"estrada"**: VM, serviços, banco vetorial, modelos locais,
acesso externo seguro e a ponte com o Claude. **Essa infraestrutura é construída
uma vez.** As próximas fases adicionam capacidades **sobre ela**, sem retrabalho:

- **Fase 2 — Memória institucional:** pipeline de ingestão (porta 8010) →
  agentes (arquivos, e-mail, WhatsApp) empurrando conteúdo → embeddings `bge-m3`
  no ChromaDB → nova tool MCP de busca semântica. Aí `bge-m3`, `llama3.1:8b` e o
  ChromaDB (provisionados na Fase 1) entram em uso.
- **Fase 3 — Alertas proativos:** o sistema avisa sem ser perguntado (cotação
  quente sem follow-up, queda de faturamento, pedido pendente vencendo), usando
  `llama3.1:8b` para classificar/resumir.

Detalhe e ordem de ataque em [BACKLOG.md](../BACKLOG.md).
```
