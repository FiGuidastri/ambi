// Configuracao central do agente de WhatsApp (Fase 2.4).
// Le o .env com caminho explicito (sob NSSM o CWD do servico nao e o dir do
// agente, entao um dotenv sem caminho nao acharia o arquivo — mesma pegadinha
// ja documentada nos servicos Python). Valida o token no boot.

import path from 'node:path'
import { fileURLToPath } from 'node:url'
import dotenv from 'dotenv'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const RAIZ_AGENTE = path.resolve(__dirname, '..')

dotenv.config({ path: path.join(RAIZ_AGENTE, '.env') })

const env = process.env
const num = (chave, padrao) => {
  const v = parseInt(env[chave] ?? '', 10)
  return Number.isFinite(v) ? v : padrao
}

// Escopo de captura: quais chats o agente ingere.
//   'grupos'  -> somente grupos @g.us (comportamento historico da Fase 2.4)
//   'privado' -> somente conversas 1:1 (DM)
//   'todos'   -> grupos + conversas 1:1 (default)
// status@broadcast, listas de transmissao (@broadcast) e canais (@newsletter)
// NUNCA entram, em nenhum escopo — nao sao conversa. Reverter para o
// comportamento antigo = WHATSAPP_ESCOPO=grupos.
const ESCOPOS_VALIDOS = ['grupos', 'privado', 'todos']
const ESCOPO = (() => {
  const v = (env.WHATSAPP_ESCOPO ?? 'todos').trim().toLowerCase()
  if (!ESCOPOS_VALIDOS.includes(v)) {
    throw new Error(
      `WHATSAPP_ESCOPO invalido: "${v}". Use ${ESCOPOS_VALIDOS.join(' | ')}.`
    )
  }
  return v
})()

// Destino: o pipeline de ingestao (Fase 2.1), bind no loopback.
const PIPELINE_URL = (env.PIPELINE_URL ?? 'http://127.0.0.1:8010/ingest').trim()
const PIPELINE_BEARER_TOKEN = (env.PIPELINE_BEARER_TOKEN ?? '').trim()

// Token obrigatorio: o agente nao sobe sem ele (espelha mcp-server/pipeline).
if (!PIPELINE_BEARER_TOKEN) {
  throw new Error(
    'PIPELINE_BEARER_TOKEN ausente ou vazio no .env — o agente nao envia sem o ' +
    'token do pipeline. Copie o token de pipeline/.env para agente-whatsapp/.env.'
  )
}

// Sessao Baileys (credenciais) — FORA do dir de instalacao, ja no .gitignore.
const SESSIONS_DIR = (env.SESSIONS_DIR ?? 'C:\\ambi\\sessions').trim()

// Estado operacional do buffer (janelas em construcao + fila de saida).
// Separado das credenciais; coberto pelo .gitignore (agente-whatsapp/estado/).
const STATE_DIR = (env.STATE_DIR ?? path.join(RAIZ_AGENTE, 'estado')).trim()
const JANELAS_DIR = path.join(STATE_DIR, 'janelas')
const OUTBOX_DIR = path.join(STATE_DIR, 'outbox')

// --- Backfill (recuperacao de downtime) -------------------------------------
// Desligado por padrao: so liga com BACKFILL_DESDE preenchido. Recupera do
// CELULAR as mensagens de um intervalo perdido, via on-demand history sync.
// Ver src/backfill.js para o mecanismo e os limites.
const dataEnv = (chave) => {
  const v = (env[chave] ?? '').trim()
  if (!v) return null
  const ms = /^\d+$/.test(v) ? Number(v) * 1000 : Date.parse(v)
  if (!Number.isFinite(ms)) {
    throw new Error(`${chave} invalido: "${v}". Use ISO (2026-09-11T09:26:00-03:00) ou epoch em segundos.`)
  }
  return Math.floor(ms / 1000)
}

const BACKFILL_DESDE = dataEnv('BACKFILL_DESDE')
const BACKFILL_ATE = dataEnv('BACKFILL_ATE') ?? Math.floor(Date.now() / 1000)

if (BACKFILL_DESDE && BACKFILL_DESDE >= BACKFILL_ATE) {
  throw new Error('BACKFILL_DESDE deve ser anterior a BACKFILL_ATE.')
}

export default {
  PIPELINE_URL,
  PIPELINE_BEARER_TOKEN,
  SESSIONS_DIR,
  STATE_DIR,
  JANELAS_DIR,
  OUTBOX_DIR,

  // Escopo de captura (grupos | privado | todos). Ver bloco acima.
  ESCOPO,

  // Nivel de log da APLICACAO (nunca do Baileys — ver logger.js). Em producao
  // manter info/warn: debug/trace da app sao verbosos, e o Baileys fica travado
  // em warn por privacidade independentemente disto.
  LOG_LEVEL: (env.LOG_LEVEL ?? 'info').trim().toLowerCase(),

  // Janela de conversa: fecha por inatividade OU por tamanho.
  IDLE_MS: num('IDLE_MS', 10 * 60 * 1000), // 10 min
  MAX_CHARS: num('MAX_CHARS', 1200),

  // TTL do cache de nome (subject) de grupo — groupMetadata bate na rede.
  GROUP_META_TTL_MS: num('GROUP_META_TTL_MS', 60 * 60 * 1000), // 1 h

  // Cliente HTTP para o pipeline.
  HTTP_TIMEOUT_MS: num('HTTP_TIMEOUT_MS', 15000),
  RETRY_MAX: num('RETRY_MAX', 5),
  RETRY_BASE_MS: num('RETRY_BASE_MS', 1000),
  RETRY_TETO_MS: num('RETRY_TETO_MS', 30000),

  // Reconexao do socket WhatsApp (backoff exponencial com teto).
  RECONNECT_BASE_MS: num('RECONNECT_BASE_MS', 2000),
  RECONNECT_TETO_MS: num('RECONNECT_TETO_MS', 60000),
  // Cap de restartRequired(515) consecutivos antes de aplicar backoff
  // (515 normal e imediato; 515 repetido sem 'open' indicaria tight-loop).
  MAX_515: num('MAX_515', 3),

  // Dreno periodico da fila de saida (reenvia janelas presas se o pipeline caiu).
  DRENO_INTERVALO_MS: num('DRENO_INTERVALO_MS', 60000),

  // --- Backfill (ver bloco acima e src/backfill.js) ---
  // Intervalo a recuperar (epoch em segundos). BACKFILL_DESDE nulo = desligado.
  BACKFILL_DESDE,
  BACKFILL_ATE,
  // DRY-RUN LIGADO POR PADRAO: loga o que recuperaria e NAO ingere nada.
  // So desligue (BACKFILL_DRYRUN=0) depois de conferir o dry-run no log.
  BACKFILL_DRYRUN: (env.BACKFILL_DRYRUN ?? '1').trim() !== '0',
  // Mensagens por rodada de fetchMessageHistory e teto de rodadas por chat.
  BACKFILL_LOTE: num('BACKFILL_LOTE', 50),
  BACKFILL_MAX_RODADAS: num('BACKFILL_MAX_RODADAS', 20),
  // Silencio apos o ultimo lote para considerar o chat esgotado (o celular
  // simplesmente nao responde quando nao ha mais historico).
  BACKFILL_TIMEOUT_MS: num('BACKFILL_TIMEOUT_MS', 90000),
}
