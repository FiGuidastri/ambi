// Backfill: recuperacao pontual das mensagens de uma janela de downtime.
//
// POR QUE EXISTE: em 11/09/2026 o agente tratou um `stream:error 500` como
// sessao invalida, apagou as credenciais e ficou 7 dias fora. Re-parear NAO
// traz nada retroativo — o historico do pareamento chega em
// 'messaging-history.set', evento que o fluxo ao vivo nao processa (ver
// mensagens.js), e a reentrega type:'append' do servidor so vale para uma
// sessao que ainda existe. Este modulo pede ao CELULAR as mensagens do
// intervalo perdido, via on-demand history sync.
//
// MECANISMO (Baileys 7.0.0-rc14):
//   1. sock.fetchMessageHistory(n, ancora, tsMs) manda um peer data operation
//      pedindo as n mensagens ANTERIORES a uma ancora. A ancora precisa ser uma
//      mensagem que o celular reconheca e que seja POSTERIOR ao gap — por isso
//      usamos a primeira mensagem AO VIVO de cada chat depois do religamento.
//   2. A resposta volta em 'messaging-history.set' com syncType ON_DEMAND.
//   3. Se o lote mais antigo ainda nao alcancou BACKFILL_DESDE, pedimos outra
//      rodada usando a mensagem mais antiga recebida como nova ancora.
//   4. So no fim do chat remontamos as janelas e enfileiramos.
//
// POR QUE ACUMULAR E SO FECHAR NO FIM: a fronteira de janela depende do
// intervalo entre mensagens consecutivas. Montando janela por lote, uma
// conversa partida entre dois lotes viraria duas janelas erradas — e a dedup
// por SHA-256 do pipeline e por conteudo exato, nao pegaria a quase-duplicata.
//
// ISOLAMENTO: as janelas do backfill NUNCA entram no mapa de janelas ao vivo.
// Sao montadas aqui, com os timestamps ORIGINAIS, e vao direto para a outbox
// (buffer.enfileirarFechada). O origemId segue o mesmo esquema jid:tsInicio,
// entao uma janela que coincida com uma ja ingerida e descartada pela dedup.
//
// LIMITES (explicitos, nao silenciosos):
//  - Chat que nao receber nenhuma mensagem nova nao ganha ancora -> nao recupera.
//  - O celular precisa estar online e ainda ter as mensagens.
//  - On-demand history sync e recurso instavel do WhatsApp: pode voltar
//    incompleto, vazio, ou simplesmente nao responder. Por isso o dry-run e o
//    timeout por chat existem.

import { writeFile, rename, rm } from 'node:fs/promises'
import path from 'node:path'
import { proto } from '@whiskeysockets/baileys'
import config from './config.js'
import { appLogger } from './logger.js'
import { chatNoEscopo } from './escopo.js'
import { normalizarTs, extrairTexto, assuntoGrupo } from './mensagens.js'

const ON_DEMAND = proto.HistorySync.HistorySyncType.ON_DEMAND

// jid -> { rodadas, msgs: Map(id -> linha), maisAntiga: {key, ts}, status, timer, janelas }
const chats = new Map()
const arquivoProgresso = () => path.join(config.STATE_DIR, 'backfill.json')

export const ativo = () => config.BACKFILL_DESDE != null

const iso = (seg) => new Date(seg * 1000).toISOString()

// Progresso em disco: so observabilidade (o estado de verdade e em memoria).
// Escrita atomica, mesmo padrao do buffer.
async function gravarProgresso() {
  const resumo = {
    desde: iso(config.BACKFILL_DESDE),
    ate: iso(config.BACKFILL_ATE),
    dryRun: config.BACKFILL_DRYRUN,
    atualizadoEm: new Date().toISOString(),
    chats: Object.fromEntries(
      [...chats.entries()].map(([jid, c]) => [
        jid,
        {
          status: c.status,
          rodadas: c.rodadas,
          recuperadas: c.msgs.size,
          maisAntiga: c.maisAntiga ? iso(c.maisAntiga.ts) : null,
          janelas: c.janelas ?? 0,
        },
      ])
    ),
  }
  const arquivo = arquivoProgresso()
  const tmp = `${arquivo}.tmp`
  try {
    await writeFile(tmp, JSON.stringify(resumo, null, 2), 'utf8')
    await rename(tmp, arquivo)
  } catch (e) {
    await rm(tmp, { force: true }).catch(() => {})
    appLogger.warn({ erro: e?.message }, 'falha ao gravar progresso do backfill')
  }
}

export function inicializar() {
  if (!ativo()) return
  appLogger.warn(
    {
      desde: iso(config.BACKFILL_DESDE),
      ate: iso(config.BACKFILL_ATE),
      dryRun: config.BACKFILL_DRYRUN,
      lote: config.BACKFILL_LOTE,
      maxRodadas: config.BACKFILL_MAX_RODADAS,
    },
    config.BACKFILL_DRYRUN
      ? 'BACKFILL ATIVO em DRY-RUN: nada sera ingerido, so registrado no log'
      : 'BACKFILL ATIVO: janelas recuperadas SERAO ingeridas no pipeline'
  )
}

// Chamado pelo handler ao vivo a cada mensagem. A primeira mensagem de cada
// chat vira a ancora daquele chat e dispara a primeira rodada.
export function aoVivo(sock, jid, key, ts) {
  if (!ativo()) return
  if (chats.has(jid)) return
  if (!key?.id) return // sem id nao serve de ancora
  if (ts <= config.BACKFILL_DESDE) return // a ancora precisa ser POSTERIOR ao gap

  chats.set(jid, { rodadas: 0, msgs: new Map(), maisAntiga: null, status: 'pedindo', timer: null, janelas: 0 })
  appLogger.info({ jid, ancora_ts: iso(ts) }, 'backfill: ancora obtida, pedindo historico')
  pedirRodada(sock, jid, key, ts).catch((e) =>
    appLogger.error({ jid, erro: e?.message }, 'backfill: falha ao pedir historico')
  )
}

async function pedirRodada(sock, jid, key, ts) {
  const c = chats.get(jid)
  if (!c) return
  c.rodadas += 1
  armarTimeout(sock, jid)
  await sock.fetchMessageHistory(config.BACKFILL_LOTE, key, ts * 1000)
  await gravarProgresso()
}

// O celular simplesmente nao responde quando nao ha mais historico — sem
// timeout o chat ficaria pendente para sempre.
function armarTimeout(sock, jid) {
  const c = chats.get(jid)
  if (!c) return
  if (c.timer) clearTimeout(c.timer)
  c.timer = setTimeout(() => {
    finalizar(sock, jid, 'sem resposta do celular', c.buffer).catch((e) =>
      appLogger.error({ jid, erro: e?.message }, 'backfill: falha ao finalizar por timeout')
    )
  }, config.BACKFILL_TIMEOUT_MS)
}

// Handler de 'messaging-history.set'. Registrado a cada (re)conexao.
export function criarHandlerHistorico(sock, buffer) {
  return async (data) => {
    if (!ativo()) return
    // So ON_DEMAND: um sync INITIAL_BOOTSTRAP/RECENT despejaria a base inteira.
    if (data?.syncType !== ON_DEMAND) {
      appLogger.debug({ syncType: data?.syncType }, 'backfill: history sync ignorado (nao e ON_DEMAND)')
      return
    }

    const porChat = new Map()
    for (const m of data.messages ?? []) {
      const jid = m?.key?.remoteJid
      if (!jid || !chats.has(jid)) continue // chat que nao pedimos
      if (!chatNoEscopo(jid)) continue
      const c = chats.get(jid)
      c.buffer = buffer
      const ts = normalizarTs(m.messageTimestamp)
      // Toda mensagem do lote conta para a paginacao (inclusive as que nao
      // viram linha), senao a ancora nao anda e o loop nao termina.
      if (!c.maisAntiga || ts < c.maisAntiga.ts) c.maisAntiga = { key: m.key, ts }
      porChat.set(jid, (porChat.get(jid) ?? 0) + 1)

      if (ts < config.BACKFILL_DESDE || ts > config.BACKFILL_ATE) continue
      if (m.key?.fromMe) continue
      if (m.messageStubType != null) continue
      if (!m.message) continue
      const texto = extrairTexto(m.message)
      if (!texto) continue
      const id = m.key?.id
      if (id && c.msgs.has(id)) continue
      const autor = m.pushName || m.key?.participant || String(jid).split('@')[0] || 'desconhecido'
      c.msgs.set(id ?? `${ts}:${c.msgs.size}`, { ts, autor, texto })
    }

    for (const [jid, recebidas] of porChat) {
      const c = chats.get(jid)
      if (!c || c.status !== 'pedindo') continue
      if (c.timer) clearTimeout(c.timer)
      appLogger.info(
        {
          jid,
          rodada: c.rodadas,
          recebidas,
          uteis: c.msgs.size,
          mais_antiga: c.maisAntiga ? iso(c.maisAntiga.ts) : null,
        },
        'backfill: lote recebido'
      )

      if (c.maisAntiga && c.maisAntiga.ts <= config.BACKFILL_DESDE) {
        await finalizar(sock, jid, 'alcancou o inicio do intervalo', buffer)
      } else if (c.rodadas >= config.BACKFILL_MAX_RODADAS) {
        await finalizar(sock, jid, 'teto de rodadas atingido', buffer)
      } else {
        await pedirRodada(sock, jid, c.maisAntiga.key, c.maisAntiga.ts)
      }
    }
  }
}

async function finalizar(sock, jid, motivo, buffer) {
  const c = chats.get(jid)
  if (!c || c.status === 'concluido') return
  if (c.timer) clearTimeout(c.timer)
  c.status = 'concluido'

  const linhas = [...c.msgs.values()].sort((a, b) => a.ts - b.ts)
  if (!linhas.length) {
    appLogger.warn({ jid, motivo, rodadas: c.rodadas }, 'backfill: chat sem mensagens no intervalo')
    await gravarProgresso()
    return
  }

  const subject = await assuntoGrupo(sock, jid).catch(() => jid)
  const janelas = montarJanelas(jid, subject, linhas)
  c.janelas = janelas.length

  appLogger.warn(
    {
      jid,
      subject,
      motivo,
      rodadas: c.rodadas,
      mensagens: linhas.length,
      janelas: janelas.length,
      de: iso(linhas[0].ts),
      ate: iso(linhas[linhas.length - 1].ts),
      dryRun: config.BACKFILL_DRYRUN,
    },
    config.BACKFILL_DRYRUN
      ? 'backfill: DRY-RUN — janelas NAO ingeridas'
      : 'backfill: ingerindo janelas recuperadas'
  )

  if (!config.BACKFILL_DRYRUN && buffer) {
    for (const janela of janelas) {
      await buffer.enfileirarFechada(janela)
    }
  }
  await gravarProgresso()
}

// Remonta janelas com a MESMA semantica do buffer ao vivo (fecha por
// inatividade OU por tamanho), porem sobre os timestamps ORIGINAIS das
// mensagens — nao sobre o relogio de parede. Exportada para teste.
export function montarJanelas(jid, subject, linhas) {
  const janelas = []
  let atual = null
  let ultimoTs = null

  const selar = () => {
    if (atual && atual.linhas.length) {
      janelas.push({
        origemId: `${jid}:${atual.tsInicio}`,
        jid,
        subject,
        tsInicio: atual.tsInicio,
        linhas: atual.linhas,
      })
    }
    atual = null
  }

  for (const l of linhas) {
    if (atual && ultimoTs != null && (l.ts - ultimoTs) * 1000 > config.IDLE_MS) selar()
    if (!atual) atual = { tsInicio: l.ts, linhas: [], chars: 0 }
    atual.linhas.push({ ts: l.ts, autor: l.autor, texto: l.texto })
    atual.chars += l.texto?.length || 0
    ultimoTs = l.ts
    if (atual.chars >= config.MAX_CHARS) selar()
  }
  selar()
  return janelas
}
