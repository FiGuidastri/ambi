// Predicado unico de ESCOPO de captura: decide quais chats o agente ingere,
// conforme WHATSAPP_ESCOPO (config.ESCOPO). Vive sozinho porque DUAS camadas
// precisam concordar exatamente sobre o mesmo criterio:
//   - conexao.js   -> shouldIgnoreJid (descarta no socket, ANTES de decriptar)
//   - mensagens.js -> filtro no handler de messages.upsert
// Se as camadas divergissem, ou um 1:1 seria decriptado para depois ser
// descartado (desperdicio), ou nem chegaria ao handler (mudanca silenciosa
// ineficaz). Centralizar evita esse descompasso.

import { isJidGroup, isPnUser, isLidUser } from '@whiskeysockets/baileys'
import config from './config.js'

// grupo   = @g.us
// privado = DM 1:1: @s.whatsapp.net (isPnUser) ou @lid (isLidUser, o novo
//           enderecamento do Baileys 7.x — muitas DMs ja chegam como @lid).
// status@broadcast, listas de transmissao (@broadcast) e canais (@newsletter)
// retornam false em QUALQUER escopo: nao sao conversa.
export function chatNoEscopo(jid) {
  if (!jid) return false
  if (isJidGroup(jid)) return config.ESCOPO === 'grupos' || config.ESCOPO === 'todos'
  if (isPnUser(jid) || isLidUser(jid)) {
    return config.ESCOPO === 'privado' || config.ESCOPO === 'todos'
  }
  return false
}
