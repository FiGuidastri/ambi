// Conexao com o WhatsApp via Baileys 7.x e maquina de estados de reconexao.
//
// Decisoes de robustez (verificadas contra a doc/issues do Baileys 7.x):
//  - SINGLE-FLIGHT + GERACAO: uma tentativa de conexao por vez; cada socket tem
//    um numero de geracao e eventos de sockets obsoletos sao ignorados. Antes de
//    recriar, removemos os listeners e encerramos o socket anterior — sem isso
//    handlers sobreviventes disparam reconexoes concorrentes (tempestade/vazamento).
//  - BACKOFF exponencial com teto + jitter nos transientes; timer unico (sempre
//    clearTimeout antes de reagendar). Contadores resetam em 'open'.
//  - DisconnectReason:
//      loggedOut(401)/badSession(500) -> sessao invalida: apagar SESSIONS_DIR e
//          reparear (foreground) ou parar pedindo re-pareamento (servico).
//      restartRequired(515)           -> recriar socket IMEDIATO (caminho feliz
//          pos-scan); com cap de consecutivos para evitar tight-loop.
//      multideviceMismatch(411)       -> TERMINAL: e mismatch de PROTOCOLO; a
//          remediacao e ATUALIZAR o baileys, NAO apagar a sessao.
//      connectionReplaced(440)        -> TERMINAL: outra sessao assumiu; reconectar
//          gera ping-pong infinito.
//      forbidden(403)                 -> TERMINAL: conta bloqueada/sem permissao.
//      transientes (408/428/503) e desconhecidos -> reconectar com backoff.
//  - QR: em 7.x printQRInTerminal foi REMOVIDO. Renderizamos o campo `qr` do
//    connection.update com qrcode-terminal — mas SO em TTY (pareamento foreground).
//    QR em modo servico = sessao ausente/invalida -> log fatal e parar.

import makeWASocket, {
  useMultiFileAuthState,
  makeCacheableSignalKeyStore,
  DisconnectReason,
  Browsers,
} from '@whiskeysockets/baileys'
import qrcode from 'qrcode-terminal'
import { rm } from 'node:fs/promises'
import config from './config.js'
import { appLogger, baileysLogger } from './logger.js'
import { chatNoEscopo } from './escopo.js'

const estado = {
  sock: null,
  geracao: 0,
  reconectando: false, // single-flight: tentativa de conexao em andamento
  tentativas: 0, // contador de backoff (reseta em 'open')
  consecutivos515: 0, // anti tight-loop de restartRequired
  timer: null, // unico timer de reconexao pendente
  parado: false, // estado terminal: nao reconectar mais
  aoConectar: null, // callback(sock) para registrar handlers (mensagens)
}

// Registra a funcao que liga handlers de aplicacao a cada novo socket.
export function definirAoConectar(callback) {
  estado.aoConectar = callback
}

function agendarReconexao(delayMs) {
  if (estado.timer) clearTimeout(estado.timer)
  estado.timer = setTimeout(() => {
    iniciar().catch((e) => appLogger.error({ erro: e?.message }, 'falha ao reiniciar socket'))
  }, delayMs)
}

function proximoBackoff() {
  const d = Math.min(config.RECONNECT_BASE_MS * 2 ** estado.tentativas, config.RECONNECT_TETO_MS)
  estado.tentativas++
  return d + Math.floor(Math.random() * 1000) // jitter
}

async function apagarSessao() {
  await rm(config.SESSIONS_DIR, { recursive: true, force: true }).catch((e) =>
    appLogger.error({ erro: e?.message }, 'falha ao apagar a sessao')
  )
}

function lerStatusCode(lastDisconnect) {
  const out = lastDisconnect?.error?.output
  return out?.statusCode ?? out?.payload?.statusCode
}

// Decisao PURA do que fazer dado o statusCode de um fecho de conexao. Extraida
// para ser testavel isoladamente — e o ponto mais critico (verificacao
// adversarial). Retorna: 'terminal' | 'reparear' | 'restart' | 'backoff'.
export function acaoParaCodigo(code) {
  const R = DisconnectReason
  // Terminais (parar): 411 e mismatch de PROTOCOLO (atualizar lib, NAO apagar
  // sessao); 440 evita ping-pong com a sessao que assumiu; 403 e bloqueio.
  if (code === R.multideviceMismatch || code === R.connectionReplaced || code === R.forbidden) {
    return 'terminal'
  }
  // Sessao invalida -> apagar e reparear.
  if (code === R.loggedOut || code === R.badSession) return 'reparear'
  // Pos-scan / reinicio pedido pelo servidor -> recriar socket imediato.
  if (code === R.restartRequired) return 'restart'
  // 408 (timedOut/connectionLost), 428 (connectionClosed), 503 e desconhecidos.
  return 'backoff'
}

const MOTIVO_TERMINAL = {
  [DisconnectReason.connectionReplaced]:
    'connectionReplaced (440): outra sessao assumiu este numero. Parando para evitar ping-pong.',
  [DisconnectReason.forbidden]: 'forbidden (403): conta bloqueada ou sem permissao. Parando.',
  [DisconnectReason.multideviceMismatch]:
    'multideviceMismatch (411): incompatibilidade de protocolo. Atualize @whiskeysockets/baileys. Sessao preservada. Parando.',
}

// Encerra o socket atual de forma confiavel antes de recriar/parar.
function descartarSocketAtual() {
  if (!estado.sock) return
  try {
    estado.sock.ev.removeAllListeners()
  } catch {
    /* ignore */
  }
  try {
    estado.sock.end(undefined)
  } catch {
    /* ignore */
  }
  estado.sock = null
}

export function encerrar() {
  estado.parado = true
  if (estado.timer) clearTimeout(estado.timer)
  descartarSocketAtual()
}

export async function iniciar() {
  if (estado.parado) return
  if (estado.reconectando) return // single-flight
  estado.reconectando = true

  let geracao
  let sock
  let saveCreds
  try {
    descartarSocketAtual() // limpa handlers/ws do socket anterior

    geracao = ++estado.geracao
    const auth = await useMultiFileAuthState(config.SESSIONS_DIR)
    saveCreds = auth.saveCreds

    sock = makeWASocket({
      auth: { creds: auth.state.creds, keys: makeCacheableSignalKeyStore(auth.state.keys, baileysLogger) },
      logger: baileysLogger,
      browser: Browsers.appropriate('AMBI'),
      markOnlineOnConnect: false, // servico silencioso
      // syncFullHistory:false -> nao puxa o historico COMPLETO. NAO usar
      // shouldSyncHistoryMessage:()=>false: ele desliga TODO o app-state sync,
      // inclusive os mapeamentos LID que o Baileys precisa, causando
      // instabilidade e "failed to find key to decode mutation" (o proprio
      // Baileys avisa: DANGER). O backlog historico e ignorado na camada da
      // app: so processamos messages.upsert type==='notify' e nao tratamos o
      // evento messaging-history.set (ver mensagens.js).
      syncFullHistory: false,
      // Descarta no socket (antes de decriptar) tudo que esta FORA do escopo
      // configurado. Mesmo criterio do handler (escopo.js) p/ as camadas casarem.
      shouldIgnoreJid: (jid) => !chatNoEscopo(jid),
      getMessage: async () => undefined, // agente read-only, nao reenvia
    })
    estado.sock = sock
  } catch (erro) {
    // Falha ANTES de registrar os handlers (ex.: useMultiFileAuthState /
    // makeWASocket). Sem isto o flag reconectando ficaria travado em true para
    // sempre (lock infinito no single-flight) e nada reconectaria.
    estado.reconectando = false
    appLogger.error({ erro: erro?.message }, 'falha ao iniciar socket; reagendando com backoff')
    if (!estado.parado) agendarReconexao(proximoBackoff())
    return
  }

  // Guarda de geracao tambem no creds.update: um socket obsoleto nao deve gravar.
  sock.ev.on('creds.update', (...args) => {
    if (geracao !== estado.geracao) return
    return saveCreds(...args)
  })
  if (typeof estado.aoConectar === 'function') estado.aoConectar(sock)

  sock.ev.on('connection.update', async (update) => {
    if (geracao !== estado.geracao) return // evento de socket obsoleto

    const { connection, lastDisconnect, qr } = update

    if (qr) {
      if (process.stdout.isTTY) {
        appLogger.info('Escaneie o QR em WhatsApp > Aparelhos conectados > Conectar:')
        qrcode.generate(qr, { small: true })
      } else {
        appLogger.fatal(
          'QR recebido em modo servico = sessao ausente/invalida. Pare o servico e ' +
            'rode o pareamento em foreground (npm run parear).'
        )
        encerrar()
        process.exit(1)
      }
      return
    }

    if (connection === 'open') {
      estado.reconectando = false
      estado.tentativas = 0
      estado.consecutivos515 = 0
      appLogger.info('WhatsApp conectado.')
      return
    }

    if (connection !== 'close') return

    estado.reconectando = false // libera o single-flight; decisao abaixo (re)agenda
    const code = lerStatusCode(lastDisconnect)
    appLogger.warn({ code, msg: lastDisconnect?.error?.message }, 'conexao fechada')

    const acao = acaoParaCodigo(code)

    if (acao === 'terminal') {
      appLogger.fatal(MOTIVO_TERMINAL[code] || `codigo terminal ${code}: parando.`)
      estado.parado = true
      return
    }

    if (acao === 'reparear') {
      appLogger.warn({ code }, 'sessao invalida (loggedOut/badSession): apagando sessao')
      await apagarSessao()
      if (process.stdout.isTTY) {
        appLogger.info('Sessao apagada. Reiniciando para novo pareamento (QR).')
        estado.tentativas = 0
        agendarReconexao(1000)
      } else {
        appLogger.fatal('Sessao invalida em modo servico. Pare o servico e rode o pareamento em foreground.')
        encerrar()
        process.exit(1)
      }
      return
    }

    if (acao === 'restart') {
      // restartRequired (515): recriar imediato, com cap anti tight-loop.
      estado.consecutivos515++
      if (estado.consecutivos515 > config.MAX_515) {
        const d = proximoBackoff()
        appLogger.warn({ consecutivos: estado.consecutivos515, delayMs: d }, '515 repetido sem conectar; aplicando backoff')
        agendarReconexao(d)
      } else {
        appLogger.info('restartRequired (515): recriando socket imediatamente')
        agendarReconexao(0)
      }
      return
    }

    // backoff: transientes (408/428/503) e desconhecidos.
    const d = proximoBackoff()
    appLogger.warn({ code, delayMs: d, tentativa: estado.tentativas }, 'reconectando com backoff')
    agendarReconexao(d)
  })

  return sock
}
