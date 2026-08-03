// Cliente HTTP para o pipeline de ingestao (POST /ingest).
//
// Monta o documento da janela de conversa (texto concatenado + metadados
// ESCALARES), envia com o bearer do .env, com timeout e retry exponencial nos
// erros transitorios. NUNCA loga o conteudo da mensagem (body.texto/linhas) —
// apenas metadados escalares e tamanhos.
//
// Retorno de `enviar`:
//   'ok'         -> pipeline aceitou (ingerido ou duplicado) -> remover da fila
//   'permanente' -> rejeicao definitiva (400/422) -> descartar a janela
//   'falha'      -> transitorio esgotado (rede/5xx/401) -> manter na fila p/ dreno

import config from './config.js'
import { appLogger } from './logger.js'

const dormir = (ms) => new Promise((r) => setTimeout(r, ms))

// Coercao defensiva para escalar (o pipeline so aceita str/int/float/bool nos
// metadados; nao depender de disciplina manual em montarPayload).
const escalar = (v) =>
  v == null || ['string', 'number', 'boolean'].includes(typeof v) ? v : String(v)

const tsISO = (segundos) => new Date((Number(segundos) || 0) * 1000).toISOString()

function montarPayload(closed) {
  const linhas = closed.linhas ?? []
  const texto = linhas
    .map((l) => `[${tsISO(l.ts)}] ${l.autor || 'desconhecido'}: ${l.texto}`)
    .join('\n')
  const autores = [...new Set(linhas.map((l) => l.autor).filter(Boolean))]
  const tsFim = linhas.length ? linhas[linhas.length - 1].ts : closed.tsInicio
  return {
    texto,
    fonte: 'whatsapp',
    origem_id: escalar(closed.origemId),
    metadados: {
      chat_jid: escalar(closed.jid),
      chat_nome: escalar(closed.subject || closed.jid),
      n_mensagens: linhas.length,
      ts_inicio: tsISO(closed.tsInicio),
      ts_fim: tsISO(tsFim),
      participantes: escalar(autores.join(', ')),
    },
  }
}

function backoffRetry(tentativa) {
  const d = Math.min(config.RETRY_BASE_MS * 2 ** (tentativa - 1), config.RETRY_TETO_MS)
  return d + Math.floor(Math.random() * 500) // jitter
}

async function postUmaVez(payload) {
  const ctrl = new AbortController()
  const t = setTimeout(() => ctrl.abort(), config.HTTP_TIMEOUT_MS)
  try {
    return await fetch(config.PIPELINE_URL, {
      method: 'POST',
      headers: {
        'content-type': 'application/json',
        authorization: `Bearer ${config.PIPELINE_BEARER_TOKEN}`,
      },
      body: JSON.stringify(payload),
      signal: ctrl.signal,
    })
  } finally {
    clearTimeout(t)
  }
}

export async function enviar(closed) {
  const payload = montarPayload(closed)
  const nLinhas = (closed.linhas ?? []).length

  for (let tentativa = 1; tentativa <= config.RETRY_MAX; tentativa++) {
    try {
      const r = await postUmaVez(payload)

      if (r.ok) {
        const j = await r.json().catch(() => ({}))
        appLogger.info(
          { origem_id: payload.origem_id, status: j.status, chunks: j.chunks },
          'janela ingerida no pipeline'
        )
        return 'ok'
      }
      if (r.status === 400 || r.status === 422) {
        // Rejeicao definitiva (ex.: texto nao gerou chunk). Descartar a janela.
        // NAO logar o body (contem o texto da conversa) — so escalares.
        appLogger.error(
          { origem_id: payload.origem_id, status: r.status, n_linhas: nLinhas },
          'pipeline rejeitou definitivamente; descartando janela'
        )
        return 'permanente'
      }
      if (r.status === 401) {
        // 401 = token errado/rotacionado: erro de CONFIGURACAO, nao da janela.
        // DECISAO DELIBERADA: retornar 'falha' (mantem na outbox), NAO
        // 'permanente'. Descartar perderia a conversa; preferimos preservar
        // (filosofia at-least-once do projeto) — o operador corrige o token e a
        // janela flui no proximo dreno. O custo (re-tentar no loopback a cada
        // dreno) e irrisorio e o boot ja valida token nao-vazio.
        appLogger.fatal(
          { status: 401 },
          'pipeline recusou o token (401) — corrija PIPELINE_BEARER_TOKEN. Janela preservada na fila.'
        )
        return 'falha'
      }
      appLogger.warn(
        { origem_id: payload.origem_id, status: r.status, tentativa },
        'erro transitorio do pipeline; vai tentar de novo'
      )
    } catch (erro) {
      appLogger.warn(
        { origem_id: payload.origem_id, erro: erro?.message, tentativa },
        'falha de rede ao enviar ao pipeline; vai tentar de novo'
      )
    }
    if (tentativa < config.RETRY_MAX) await dormir(backoffRetry(tentativa))
  }
  return 'falha'
}
