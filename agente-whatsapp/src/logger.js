// Logging estruturado (pino). Dois loggers DISTINTOS por privacidade:
//
//  - appLogger: logs da aplicacao (nivel via LOG_LEVEL). NUNCA logamos texto de
//    mensagem; ainda assim, `redact` censura defensivamente qualquer campo
//    texto/linhas que escape por engano.
//  - baileysLogger: travado em 'warn' INDEPENDENTE do LOG_LEVEL. Em debug/trace
//    o Baileys despeja corpos de mensagem (inclusive de 1:1) no log — o que
//    vazaria conteudo sensivel. Por isso ele nunca herda um nivel verboso.
//
// Saida vai para stdout; sob NSSM o AppStdout/Stderr redireciona para
// C:\ambi\logs\agente-whatsapp.log (mesmo padrao dos demais servicos).

import pino from 'pino'
import config from './config.js'

export const appLogger = pino({
  level: config.LOG_LEVEL,
  redact: {
    paths: [
      // conteudo de mensagem (nunca deve vazar)
      'texto', 'linhas', '*.texto', '*.linhas', 'body.texto', 'body.linhas',
      // segredos (defesa em profundidade caso headers/config sejam logados)
      'authorization', '*.authorization', 'token', '*.token', 'PIPELINE_BEARER_TOKEN',
    ],
    censor: '[REDACTED]',
  },
})

// Logger do Baileys: filho, mas com nivel fixo 'warn' (nao herda LOG_LEVEL).
export const baileysLogger = appLogger.child({ comp: 'baileys' }, { level: 'warn' })
