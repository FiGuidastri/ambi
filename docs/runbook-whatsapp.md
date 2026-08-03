# AMBI — Runbook do Agente de WhatsApp (Fase 2.4)

> Como parear, operar e diagnosticar o agente de WhatsApp (`agente-whatsapp`,
> serviço NSSM `ambi-whatsapp`). O agente ingere mensagens conforme o escopo
> configurado (`WHATSAPP_ESCOPO` — grupos e/ou conversas privadas 1:1) e as
> empurra para o pipeline de ingestão (porta 8010). Não envia mensagens nem
> fala com IA.

---

## 1. O que o agente faz (resumo)

- Conecta ao WhatsApp via **Baileys 7.x** (multi-device, como um aparelho
  vinculado — "WhatsApp Web").
- Escuta mensagens novas conforme `WHATSAPP_ESCOPO` (`grupos|privado|todos`,
  default `todos`): grupos (`@g.us`) e/ou conversas privadas 1:1
  (`@s.whatsapp.net`/`@lid`). Broadcast, newsletter e status são **sempre
  descartados** (não chegam ao buffer nem ao disco), em qualquer escopo.
- Agrupa as mensagens de cada chat numa **janela de conversa**, que fecha por
  **inatividade** (`IDLE_MS`, padrão 10 min) ou **tamanho** (`MAX_CHARS`, padrão
  1200). A janela fechada vira **um documento** enviado ao pipeline
  (`fonte:"whatsapp"`), que gera os embeddings (`bge-m3`) e grava no ChromaDB.
- **Ignora o histórico** sincronizado no **pareamento** (não dumpa meses de
  conversas antigas).
- **Recupera o backlog de downtime curto:** ao reconectar depois de cair, o
  WhatsApp reentrega as mensagens de grupo que chegaram enquanto o agente esteve
  offline (chegam como `messages.upsert type:'append'`, e o agente as processa).
  **Limites (do WhatsApp, não do agente):** vem **um único lote de até ~100
  mensagens** por reconexão; downtime longo ou mais de ~100 mensagens perdidas
  **não voltam**. Por isso a defesa principal contra perda é **uptime** (rodar
  como serviço), não o catch-up. A dedup por hash do pipeline cobre reentregas.

---

## 2. Pré-requisitos

1. **Pipeline no ar:** serviço `ambi-pipeline` Running (porta 8010).
   ```powershell
   Get-Service ambi-pipeline
   (Invoke-WebRequest -UseBasicParsing http://localhost:8010/health).Content
   ```
2. **`.env` do agente preenchido** (`C:\ambi\agente-whatsapp\.env`), com o
   **mesmo token** do pipeline:
   ```powershell
   # copie o valor de PIPELINE_BEARER_TOKEN de C:\ambi\pipeline\.env
   Select-String -Path C:\ambi\pipeline\.env -Pattern '^PIPELINE_BEARER_TOKEN='
   ```
3. **Dependências instaladas:**
   ```powershell
   cd C:\ambi\agente-whatsapp
   npm install
   ```
4. **Um celular com o WhatsApp** da linha que será vinculada (a conta cujos
   grupos queremos ingerir). O pareamento adiciona o agente como um *aparelho
   conectado* dessa conta.

---

## 3. Pareamento (uma vez, em foreground)

O serviço roda headless e **não consegue exibir o QR**. Por isso, na primeira
vez, rode em foreground para escanear o QR:

```powershell
cd C:\ambi\agente-whatsapp
node index.js          # (equivalente a: npm run parear)
```

- Um **QR Code** aparece no terminal.
- No celular: **WhatsApp → Configurações → Aparelhos conectados → Conectar um
  aparelho** → escaneie o QR.
- Aguarde a mensagem **`WhatsApp conectado.`** no log.
- A sessão fica persistida em `C:\ambi\sessions` (não precisa reparear a cada
  restart).
- Pode encerrar com **Ctrl+C** (o agente sela os buffers antes de sair).

> Logo após o primeiro scan é normal ver um fecho com `restartRequired (515)` —
> o agente **recria o socket sozinho** e conecta. Não é erro.

---

## 4. Instalar como serviço (após parear)

Com a sessão já criada, registre o serviço (**como Administrador**):

```powershell
Start-Process powershell -Verb RunAs
& C:\ambi\agente-whatsapp\instalar_servico.ps1     # cria/atualiza ambi-whatsapp
```

O script valida o token no `.env`, avisa se a sessão ainda não existe, e
configura auto-start + log rotativo (`C:\ambi\logs\agente-whatsapp.log`) +
parada graciosa (`AppStopMethodConsole`, para selar os buffers no stop).

Operar:
```powershell
Get-Service ambi-whatsapp
& C:\ambi\nssm\nssm.exe restart ambi-whatsapp
Get-Content C:\ambi\logs\agente-whatsapp.log -Wait -Tail 30
```

---

## 5. Verificar que está ingerindo

1. Mande (ou aguarde) mensagens num grupo monitorado.
2. A janela fecha após `IDLE_MS` de silêncio (ou ao atingir `MAX_CHARS`). No log:
   `janela fechada` → `janela ingerida no pipeline (status: ingerido)`.
3. Confira a contagem no pipeline:
   ```powershell
   $t = (Select-String -Path C:\ambi\pipeline\.env -Pattern '^PIPELINE_BEARER_TOKEN=(.+)$').Matches.Groups[1].Value
   Invoke-RestMethod http://localhost:8010/stats -Headers @{ Authorization = "Bearer $t" }
   # por_fonte.whatsapp deve crescer
   ```

> Para acelerar um teste, baixe temporariamente `IDLE_MS` (ex.: 15000) e/ou
> `MAX_CHARS` no `.env` e reinicie o serviço.

---

## 6. Comportamento de reconexão (referência)

O agente decide pelo `statusCode` do fecho da conexão (`DisconnectReason`):

| Código | Motivo | Ação do agente |
|--------|--------|----------------|
| 515 | `restartRequired` (pós-scan/reinício pedido) | **Recria o socket imediatamente** (com cap anti tight-loop) |
| 408 / 428 / 503 | timeout / conexão fechada / serviço indisponível | **Reconecta com backoff** exponencial + jitter |
| 401 | `loggedOut` (deslogado no celular) | **Apaga a sessão** → reparear (foreground) ou para (serviço) |
| 500 | `badSession` | Igual ao 401 (sessão inválida) |
| 411 | `multideviceMismatch` | **Para** com log fatal — **atualize o Baileys**; a sessão é **preservada** (não é credencial inválida) |
| 405 | `connectionFailure` — WhatsApp **rejeitando a versão do cliente** (Baileys pinado ficou velho) | Hoje cai em "outro" (backoff infinito — foi o que parou a ingestão de 28 a 31/07/2026); a correção real é **atualizar o Baileys** |
| 440 | `connectionReplaced` (outra sessão assumiu) | **Para** — reconectar geraria ping-pong |
| 403 | `forbidden` (conta bloqueada/sem permissão) | **Para** |
| outro | desconhecido | Reconecta com backoff |

**QR em modo serviço:** se o serviço receber um QR, significa que a sessão
sumiu/invalidou. O agente loga **fatal** e encerra — **não** fica em loop. Ação:
pare o serviço e refaça o pareamento em foreground (§3).

---

## 7. Problemas comuns

| Sintoma | Causa provável | Correção |
|---------|----------------|----------|
| Serviço sobe e morre no boot | `PIPELINE_BEARER_TOKEN` vazio no `.env` | Preencher com o token do pipeline e reiniciar |
| Log: "QR recebido em modo servico" e o serviço para | Sessão ausente/invalidada | Parar o serviço, rodar `node index.js`, reparear |
| `loggedOut` repetido | Aparelho removido no celular / conta deslogada | Reparear; confirmar que ninguém removeu o aparelho |
| `multideviceMismatch (411)` | Versão do protocolo desatualizada | `npm update @whiskeysockets/baileys` (ou subir a versão pinada) e reparear se preciso |
| Loop infinito de `405 Connection Failure` (1 tentativa/min, dias) | WhatsApp passou a rejeitar a versão embutida no Baileys pinado (aconteceu em 28/07/2026 com o rc13; rc14 saiu em 29/07 corrigindo) | `npm install @whiskeysockets/baileys@<versão nova> --save-exact` + reiniciar `ambi-whatsapp` (como admin). Sessão é preservada — **não** precisa reparear. Atenção: no episódio de 07/2026 o processo **emudeceu** após ~3 dias de loop (serviço "Running", log parado) — se o log estiver mudo, reinicie |
| Janelas não chegam ao ChromaDB | Pipeline fora do ar | O agente **mantém as janelas na `estado\outbox`** e reenvia no dreno periódico / no próximo boot — nada se perde. Subir o `ambi-pipeline` |
| Nada é ingerido de um grupo | Grupo sem mensagens de **texto** (só mídia) | Esperado: mídia pura/sticker sem legenda não vira documento |

---

## 8. Privacidade e segurança

- **Escopo de captura** (`WHATSAPP_ESCOPO`) aplicado em **duas camadas que usam
  o mesmo predicado** (`chatNoEscopo` em `src/escopo.js`): `shouldIgnoreJid` no
  socket (descarta fora de escopo **antes** de decriptar) **e** o filtro no
  handler `messages.upsert`. Trocar o escopo exige reiniciar o serviço.
- **⚠️ LGPD — conversas privadas:** com `WHATSAPP_ESCOPO=privado` ou `todos`, o
  agente passa a capturar **DMs 1:1** (conteúdo pessoal, muito mais sensível que
  grupos de trabalho). Antes de ligar em produção: confirmar **base legal**,
  **ciência dos titulares** e que a conta pareada tem autorização para isso.
  Para reverter ao comportamento histórico: `WHATSAPP_ESCOPO=grupos` + restart.
- **Sem vazamento de conteúdo no log:** o logger do Baileys fica travado em
  `warn` (em debug/trace ele despejaria corpos de mensagem); o `LOG_LEVEL` do
  `.env` afeta **só** o logger da aplicação, que nunca loga texto de mensagem.
  **Nunca** use `LOG_LEVEL=debug/trace` em produção.
- **Dados sensíveis no disco:** a sessão (`C:\ambi\sessions`) e o estado
  operacional (`agente-whatsapp\estado\`, que contém texto de conversa em
  trânsito) devem ter **ACL restrita** (somente `SYSTEM`/`Administradores`),
  como já feito para o `.env` na Fase 1. Ambos estão no `.gitignore`.
- O agente é **read-only** no WhatsApp: não envia mensagens (entrega de alertas
  por WhatsApp, se vier, é decisão da Fase 3).
