// Agente de WhatsApp do AMBI (Fase 2.4) — entrypoint.
//
// Ingere mensagens do WhatsApp (grupos e/ou conversas privadas, conforme
// WHATSAPP_ESCOPO), agrupa em janelas de conversa e empurra para o pipeline de
// ingestao (porta 8010). NAO fala com IA; nao envia
// mensagens. Roda em foreground para parear (imprime QR) e depois como servico
// NSSM (headless, reusando a sessao persistida).
//
// Uso:
//   node index.js        -> foreground: imprime QR para parear (TTY), depois ingere
//   (servico NSSM)        -> headless: reusa a sessao; sem TTY, QR = erro fatal

import config from './src/config.js' // valida o token no boot (lanca se faltar)
import { appLogger } from './src/logger.js'
import * as buffer from './src/buffer.js'
import { criarHandler, escutarAtualizacoesDeGrupo } from './src/mensagens.js'
import { iniciar, definirAoConectar, encerrar } from './src/conexao.js'
import * as backfill from './src/backfill.js'

let drenoTimer = null
let encerrando = false

async function main() {
  appLogger.info(
    { pipeline: config.PIPELINE_URL, idleMs: config.IDLE_MS, maxChars: config.MAX_CHARS, escopo: config.ESCOPO },
    'iniciando agente de WhatsApp'
  )

  await buffer.inicializar() // garante os diretorios de estado
  await buffer.restaurarNoBoot() // sela janelas pendentes e drena a outbox

  // Dreno periodico: reenvia janelas presas na fila (ex.: pipeline esteve fora).
  drenoTimer = setInterval(() => {
    buffer.drenarOutbox().catch((e) => appLogger.error({ erro: e?.message }, 'falha no dreno periodico'))
  }, config.DRENO_INTERVALO_MS)

  backfill.inicializar() // no-op se BACKFILL_DESDE nao estiver setado

  // A cada (re)conexao, registra os handlers no socket novo.
  definirAoConectar((sock) => {
    sock.ev.on('messages.upsert', criarHandler(sock, buffer, backfill.aoVivo))
    escutarAtualizacoesDeGrupo(sock) // invalida cache de nome em renomeacao
    // Historico sob demanda (backfill). O handler ignora tudo que nao for
    // syncType ON_DEMAND, entao nao processa historico de pareamento.
    sock.ev.on('messaging-history.set', backfill.criarHandlerHistorico(sock, buffer))
  })

  await iniciar()
}

async function aoEncerrar(sinal) {
  if (encerrando) return
  encerrando = true
  appLogger.info({ sinal }, 'encerrando: selando buffers em disco')
  if (drenoTimer) clearInterval(drenoTimer)
  try {
    await buffer.flushTudo()
  } catch (e) {
    appLogger.error({ erro: e?.message }, 'falha ao selar buffers no shutdown')
  }
  try {
    encerrar()
  } catch {
    /* ignore */
  }
  process.exit(0)
}

// Windows nao tem SIGTERM real; o NSSM para via console ctrl event -> SIGINT/SIGBREAK.
for (const s of ['SIGINT', 'SIGTERM', 'SIGBREAK']) {
  process.on(s, () => {
    aoEncerrar(s).catch(() => process.exit(1))
  })
}
process.on('uncaughtException', (e) => appLogger.error({ erro: e?.message, stack: e?.stack }, 'uncaughtException'))
process.on('unhandledRejection', (e) => appLogger.error({ erro: e?.message ?? String(e) }, 'unhandledRejection'))

main().catch((e) => {
  appLogger.fatal({ erro: e?.message, stack: e?.stack }, 'falha fatal no main')
  process.exit(1)
})
