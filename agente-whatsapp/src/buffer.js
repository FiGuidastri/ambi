// Buffer de janela de conversa por chat de grupo, crash-safe e idempotente
// perante a dedup por conteudo (SHA-256) do pipeline.
//
// Ciclo de vida de uma janela:
//   append(jid, msg)  -> acumula linhas em memoria; persiste atomicamente o
//                        estado da janela em disco a cada append (janelas/<jid>.json).
//   fechar(jid, motivo) -> quando a janela fecha (inatividade OU tamanho OU
//                        shutdown), grava o documento FINAL na fila de saida
//                        (outbox/<origemId>.closed.json), remove o arquivo de
//                        janela e dispara o envio ao pipeline.
//
// CONCORRENCIA: o handler de mensagens e async e o Baileys pode entregar varios
// 'messages.upsert' concorrentes; um append faz await (I/O de disco) e libera o
// event loop. Sem serializacao, dois appends do MESMO jid se entrelacam e
// corrompem a janela (re-particionamento, dedup por id furada, dupla gravacao
// na outbox). Por isso TODA operacao por jid passa por um MUTEX (comLock):
// operacoes do mesmo jid rodam em serie; jids diferentes seguem em paralelo.
//
// Invariantes de corretude:
//  - FRONTEIRA ESTAVEL: so a janela FECHADA vira documento. Nunca postamos
//    snapshots parciais crescentes — assim o mesmo conjunto de mensagens gera
//    sempre o mesmo texto -> mesmo hash -> o pipeline dedup corretamente.
//  - origemId DETERMINISTICO (jid:tsInicio): um reenvio apos restart regenera o
//    MESMO arquivo e o MESMO conteudo (idempotente).
//  - AT-LEAST-ONCE com dedup downstream: persistimos antes de confirmar; em
//    duvida preferimos reenviar (barato: vira 'duplicado') a perder.
//
// Limites assumidos (documentados, nao silenciosos):
//  - Mensagens recebidas pelo Baileys mas ainda nao gravadas em disco no
//    instante de um crash podem se perder (stream push sem replay; history sync
//    desligado). Janela pequena, limitada as msgs em voo.
//  - Um crash no meio de uma conversa pode re-particionar 1 conversa em 2
//    documentos (a parte selada + a continuacao). Conteudo nao se perde.

import { mkdir, writeFile, rename, rm, readdir, readFile } from 'node:fs/promises'
import path from 'node:path'
import config from './config.js'
import { appLogger } from './logger.js'
import * as cliente from './clientePipeline.js'

const janelas = new Map() // jid -> { jid, origemId, tsInicio, subject, linhas, chars, idsVistos, timer }
const enviando = new Set() // origemId atualmente em voo (evita envio duplo)
const locks = new Map() // jid -> Promise (cauda da fila de operacoes do jid)
let drenando = false // evita drenos concorrentes sobrepostos

// Mutex por jid: encadeia fn apos a ultima operacao do mesmo jid. Operacoes de
// jids distintos nao se bloqueiam. A cauda nunca rejeita (para nao quebrar a
// cadeia); o resultado real (com erro) e devolvido ao chamador.
function comLock(jid, fn) {
  const anterior = locks.get(jid) ?? Promise.resolve()
  const resultado = anterior.then(fn, fn)
  const cauda = resultado.then(
    () => {},
    () => {}
  )
  locks.set(jid, cauda)
  cauda.then(() => {
    if (locks.get(jid) === cauda) locks.delete(jid)
  })
  return resultado
}

const sanitizar = (s) => String(s).replace(/[^a-zA-Z0-9._-]/g, '_')
const arquivoJanela = (jid) => path.join(config.JANELAS_DIR, `${sanitizar(jid)}.json`)
const arquivoOutbox = (origemId) => path.join(config.OUTBOX_DIR, `${sanitizar(origemId)}.closed.json`)

// Escrita atomica: grava em .tmp e renomeia (rename e atomico no mesmo volume).
// Em falha de rename (ex.: arquivo-alvo travado por AV/backup no Windows),
// remove o .tmp para nao deixar orfao acumulando em disco.
async function escreverAtomico(arquivo, obj) {
  const tmp = `${arquivo}.tmp`
  await writeFile(tmp, JSON.stringify(obj), 'utf8')
  try {
    await rename(tmp, arquivo)
  } catch (erro) {
    await rm(tmp, { force: true }).catch(() => {})
    throw erro
  }
}

const serializarJanela = (j) => ({
  jid: j.jid,
  origemId: j.origemId,
  tsInicio: j.tsInicio,
  subject: j.subject,
  linhas: j.linhas,
  idsVistos: [...j.idsVistos],
})

const aClosed = (j) => ({
  origemId: j.origemId,
  jid: j.jid,
  subject: j.subject,
  tsInicio: j.tsInicio,
  linhas: j.linhas,
})

export async function inicializar() {
  await mkdir(config.JANELAS_DIR, { recursive: true })
  await mkdir(config.OUTBOX_DIR, { recursive: true })
}

// --- API publica (serializada por jid) --------------------------------------

export function append(jid, msg) {
  return comLock(jid, () => appendInterno(jid, msg))
}

export function fechar(jid, motivo) {
  return comLock(jid, () => fecharInterno(jid, motivo))
}

// Enfileira uma janela JA MONTADA por fora (backfill de downtime) na mesma fila
// de saida das janelas ao vivo: mesma durabilidade, mesmo dreno, mesmo formato.
// NAO passa pelo mapa de janelas ao vivo — uma janela historica nunca deve se
// misturar a conversa corrente do mesmo jid. Roda sob o lock do jid para nao
// correr com um fechamento ao vivo gravando na outbox ao mesmo tempo.
export function enfileirarFechada(closed) {
  return comLock(closed.jid, async () => {
    appLogger.info(
      { jid: closed.jid, origem_id: closed.origemId, n_mensagens: closed.linhas.length, origem: 'backfill' },
      'janela de backfill enfileirada'
    )
    await escreverAtomico(arquivoOutbox(closed.origemId), closed)
    enviarClosed(closed).catch((e) =>
      appLogger.error({ origem_id: closed.origemId, erro: e?.message }, 'falha ao enviar janela de backfill')
    )
  })
}

// --- Núcleo (assume execucao sob o lock do jid) ------------------------------

async function appendInterno(jid, { id, ts, autor, texto, subject }) {
  let j = janelas.get(jid)
  if (!j) {
    j = {
      jid,
      origemId: `${jid}:${ts}`,
      tsInicio: ts,
      subject: subject || null,
      linhas: [],
      chars: 0,
      idsVistos: new Set(),
      timer: null,
    }
    janelas.set(jid, j)
  }
  // Dedup intra-janela por id (reentrega sob carga/reconexao nao infla a janela).
  // check-then-act seguro: rodamos sob o lock do jid (sem interleaving).
  if (id && j.idsVistos.has(id)) return
  if (id) j.idsVistos.add(id)
  if (subject && !j.subject) j.subject = subject

  j.linhas.push({ ts, autor, texto })
  j.chars += texto?.length || 0
  await escreverAtomico(arquivoJanela(jid), serializarJanela(j))

  // (Re)arma o timer de inatividade por chat (no maximo um por janela).
  if (j.timer) clearTimeout(j.timer)
  j.timer = setTimeout(() => {
    fechar(jid, 'inatividade').catch((e) =>
      appLogger.error({ jid, erro: e?.message }, 'falha ao fechar janela por inatividade')
    )
  }, config.IDLE_MS)

  if (j.chars >= config.MAX_CHARS) {
    await fecharInterno(jid, 'tamanho') // mesmo lock — chamada direta, sem re-lock
  }
}

async function fecharInterno(jid, motivo) {
  const j = janelas.get(jid)
  if (!j) return
  if (j.timer) clearTimeout(j.timer)
  janelas.delete(jid)

  const closed = aClosed(j)
  appLogger.info(
    { jid, origem_id: j.origemId, motivo, n_mensagens: j.linhas.length, chars: j.chars },
    'janela fechada'
  )
  // Durabilidade primeiro: grava na outbox e remove o arquivo de janela.
  await escreverAtomico(arquivoOutbox(j.origemId), closed)
  await rm(arquivoJanela(jid), { force: true }).catch(() => {})

  // Envio fire-and-forget: nao bloqueia o processamento de mensagens. Se falhar,
  // o arquivo permanece na outbox e o dreno periodico reenvia.
  enviarClosed(closed).catch((e) =>
    appLogger.error({ origem_id: closed.origemId, erro: e?.message }, 'falha ao enviar janela')
  )
}

async function enviarClosed(closed) {
  if (enviando.has(closed.origemId)) return // ja em voo (inline x dreno)
  enviando.add(closed.origemId)
  try {
    const status = await cliente.enviar(closed)
    if (status === 'ok' || status === 'permanente') {
      await rm(arquivoOutbox(closed.origemId), { force: true }).catch(() => {})
    }
    // 'falha' -> mantem na outbox para o proximo dreno
  } finally {
    enviando.delete(closed.origemId)
  }
}

export async function drenarOutbox() {
  if (drenando) return
  drenando = true
  try {
    let arquivos = []
    try {
      arquivos = await readdir(config.OUTBOX_DIR)
    } catch {
      return
    }
    for (const nome of arquivos) {
      if (!nome.endsWith('.closed.json')) continue
      try {
        const closed = JSON.parse(await readFile(path.join(config.OUTBOX_DIR, nome), 'utf8'))
        await enviarClosed(closed) // sequencial: evita rajada de POSTs concorrentes
      } catch (e) {
        appLogger.error({ arquivo: nome, erro: e?.message }, 'falha ao drenar item da outbox')
      }
    }
  } finally {
    drenando = false
  }
}

// No boot: selar janelas que ficaram em construcao (restart no meio), limpar
// .tmp orfaos e drenar a outbox (inclui o que acabamos de selar + falhas anteriores).
export async function restaurarNoBoot() {
  let janelaArqs = []
  try {
    janelaArqs = await readdir(config.JANELAS_DIR)
  } catch {
    janelaArqs = []
  }
  for (const nome of janelaArqs) {
    const alvo = path.join(config.JANELAS_DIR, nome)
    if (nome.endsWith('.tmp')) {
      await rm(alvo, { force: true }).catch(() => {}) // orfao de escrita interrompida
      continue
    }
    if (!nome.endsWith('.json')) continue
    try {
      const j = JSON.parse(await readFile(alvo, 'utf8'))
      await escreverAtomico(arquivoOutbox(j.origemId), aClosed(j))
      await rm(alvo, { force: true }).catch(() => {})
      appLogger.info(
        { jid: j.jid, origem_id: j.origemId, n_mensagens: j.linhas?.length },
        'janela restaurada e selada no boot'
      )
    } catch (e) {
      appLogger.error({ arquivo: nome, erro: e?.message }, 'falha ao restaurar janela no boot')
    }
  }
  await drenarOutbox()
}

// No shutdown: selar todas as janelas abertas para a outbox (duravel) — rapido,
// so I/O de disco. O envio fica para o proximo boot/dreno (nao bloquear o stop
// do servico com retries de rede). Cada selagem passa pelo lock do jid para nao
// correr com um append em andamento.
export async function flushTudo() {
  const jids = [...janelas.keys()]
  await Promise.all(
    jids.map((jid) =>
      comLock(jid, async () => {
        const j = janelas.get(jid)
        if (!j) return
        if (j.timer) clearTimeout(j.timer)
        janelas.delete(jid)
        try {
          await escreverAtomico(arquivoOutbox(j.origemId), aClosed(j))
          await rm(arquivoJanela(jid), { force: true }).catch(() => {})
          appLogger.info({ jid, origem_id: j.origemId, n_mensagens: j.linhas.length }, 'janela selada no shutdown')
        } catch (e) {
          appLogger.error({ jid, erro: e?.message }, 'falha ao selar janela no shutdown')
        }
      })
    )
  )
}
