// Handler de mensagens recebidas. Filtra pelo ESCOPO configurado (grupos e/ou
// conversas privadas 1:1), extrai texto (cobrindo efemeras/view-once via
// extractMessageContent) e empurra para o buffer de janela de conversa.
// Nao envia nada ao WhatsApp.

import { isJidGroup, getContentType, extractMessageContent } from '@whiskeysockets/baileys'
import config from './config.js'
import { appLogger } from './logger.js'
import { chatNoEscopo } from './escopo.js'

// Parte "user" de um jid (numero/identificador), sem o servidor — fallback de
// autor/rotulo quando nao ha pushName em DM.
const usuarioDoJid = (jid) => (jid ? String(jid).split('@')[0] : null)

// Tipos de conteudo que NAO sao conversa (ruido de protocolo/cripto/sistema).
const TIPOS_IGNORADOS = new Set([
  'protocolMessage',
  'reactionMessage',
  'senderKeyDistributionMessage',
  'pollUpdateMessage',
  'pollCreationMessage',
])

// messageTimestamp pode vir como number ou Long (protobufjs). Normaliza p/ segundos.
export function normalizarTs(ts) {
  if (ts == null) return Math.floor(Date.now() / 1000)
  if (typeof ts === 'number') return ts
  if (typeof ts?.toNumber === 'function') return ts.toNumber()
  const n = Number(ts)
  return Number.isFinite(n) ? n : Math.floor(Date.now() / 1000)
}

// Extrai o texto de uma WAMessage, desembrulhando efemeras/view-once antes.
// Retorna o texto (trim) ou null se nao houver conteudo textual util.
export function extrairTexto(message) {
  const conteudo = extractMessageContent(message)
  if (!conteudo) return null
  const tipo = getContentType(conteudo)
  if (!tipo || TIPOS_IGNORADOS.has(tipo)) return null
  const texto =
    conteudo.conversation ??
    conteudo.extendedTextMessage?.text ??
    conteudo.imageMessage?.caption ??
    conteudo.videoMessage?.caption ??
    conteudo.documentMessage?.caption ??
    null
  return texto && texto.trim() ? texto.trim() : null
}

// Cache do nome (subject) do grupo — groupMetadata faz round-trip de rede e tem
// rate limit; nunca chamar por mensagem.
const cacheSubject = new Map() // jid -> { subject, em }

export async function assuntoGrupo(sock, jid) {
  const agora = Date.now()
  const cache = cacheSubject.get(jid)
  if (cache && agora - cache.em < config.GROUP_META_TTL_MS) {
    return cache.subject
  }
  try {
    const md = await sock.groupMetadata(jid)
    const subject = md?.subject || jid
    cacheSubject.set(jid, { subject, em: agora })
    return subject
  } catch (e) {
    appLogger.warn({ jid, erro: e?.message }, 'falha ao obter nome do grupo; usando jid')
    const subject = cache?.subject || jid
    cacheSubject.set(jid, { subject, em: agora })
    return subject
  }
}

// Invalida o cache de nome quando um grupo e renomeado/atualizado durante o
// uptime (senao o TTL manteria o nome antigo por ate GROUP_META_TTL_MS).
export function escutarAtualizacoesDeGrupo(sock) {
  const invalidar = (updates) => {
    for (const u of updates ?? []) {
      if (u?.id) cacheSubject.delete(u.id)
    }
  }
  sock.ev.on('groups.update', invalidar)
  sock.ev.on('groups.upsert', invalidar)
}

// Cria o callback do evento 'messages.upsert' para um socket especifico.
// `aoVivo` (opcional) recebe cada mensagem em escopo ANTES da extracao de
// texto — e o gancho do backfill, que so precisa da chave como ancora (uma
// mensagem sem texto util serve de posicao no chat). Injetado como callback
// para nao criar import circular com backfill.js.
export function criarHandler(sock, buffer, aoVivo = null) {
  return async ({ messages, type }) => {
    // 'notify' = mensagens novas em tempo real.
    // 'append' = backlog que o servidor REENTREGA no reconnect (mensagens de
    //   grupo que chegaram enquanto o agente esteve offline, marcadas
    //   offline=true). Processamos AMBOS para nao perder mensagens em downtime.
    // O historico do PAREAMENTO vem por outro evento (messaging-history.set),
    // que NAO tratamos — entao processar 'append' aqui NAO traz o historico
    // inteiro, so a fila offline (servidor reentrega 1 lote de ate ~100 msgs).
    // Dedup por hash no pipeline cobre qualquer reentrega. LIMITE: downtime
    // longo / >100 msgs nao volta — a defesa real e uptime (servico NSSM).
    if (type !== 'notify' && type !== 'append') return

    for (const m of messages) {
      try {
        if (!m.message) continue // stubs de sistema/recibos
        if (m.key?.fromMe) continue // nao ingerir as proprias mensagens
        if (m.messageStubType != null) continue // eventos de sistema do grupo

        const jid = m.key?.remoteJid
        if (!chatNoEscopo(jid)) continue // ESCOPO: grupos e/ou DM (ver config.ESCOPO)

        if (aoVivo) {
          try {
            aoVivo(sock, jid, m.key, normalizarTs(m.messageTimestamp))
          } catch (e) {
            appLogger.error({ jid, erro: e?.message }, 'falha no gancho de backfill')
          }
        }

        const texto = extrairTexto(m.message)
        if (!texto) continue // sem texto util (midia pura/sticker/etc.)

        const ts = normalizarTs(m.messageTimestamp)
        // Em DM nao ha participant (so existe em grupo); cai para pushName ou o
        // numero do contato. Em grupo, participant garante o autor por mensagem.
        const autor = m.pushName || m.key?.participant || usuarioDoJid(jid) || 'desconhecido'
        // Rotulo do chat (chat_nome no pipeline): nome do grupo via groupMetadata;
        // em DM nao ha metadata de grupo — usa o nome do contato (pushName) ou o jid.
        const subject = isJidGroup(jid)
          ? await assuntoGrupo(sock, jid)
          : m.pushName || jid

        await buffer.append(jid, { id: m.key?.id, ts, autor, texto, subject })
      } catch (e) {
        appLogger.error({ erro: e?.message }, 'falha ao processar mensagem')
      }
    }
  }
}
