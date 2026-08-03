# monitorar_conexao.ps1 — roda a verificacao e ALERTA se houver problema.
#
# Feito para o Agendador de Tarefas do Windows. Reusa verificar_conexao.ps1
# (fonte unica da logica). Se o agente estiver DESCONECTADO/parado:
#   1) sempre registra um evento de Erro no Log de Eventos (Application);
#   2) envia e-mail SE os parametros SMTP forem informados (senao, ignora).
# Se estiver saudavel, nao faz nada (exit 0) — sem ruido.
#
# Uso (Agendador roda como SYSTEM):
#   powershell -NoProfile -ExecutionPolicy Bypass -File C:\ambi\agente-whatsapp\monitorar_conexao.ps1
# Com e-mail:
#   ... -File ...\monitorar_conexao.ps1 -SmtpServer smtp.interno -De ambi@grupoamb.ind.br -Para voce@grupoamb.ind.br

param(
  [switch]$TestAlert,        # forca o caminho de alerta (validacao ponta a ponta)
  [string]$SmtpServer = '',
  [int]$SmtpPort      = 25,
  [string]$De         = '',
  [string]$Para       = ''
)

$ErrorActionPreference = 'Continue'
$fonte  = 'AMBI-WhatsApp'
$script = Join-Path $PSScriptRoot 'verificar_conexao.ps1'

if ($TestAlert) {
  # Nao checa nada: so exercita o alerta p/ provar que Log de Eventos/e-mail funcionam.
  $rc = 1
  $saida = @('*** TESTE DE ALERTA (ignore) — confirma que o caminho de notificacao funciona. ***')
} else {
  # Roda a verificacao num processo filho e captura saida + codigo de saida.
  $saida = & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $script 2>&1
  $rc = $LASTEXITCODE
}

if ($rc -eq 0) { exit 0 }  # saudavel: nada a alertar

$prefixo = if ($TestAlert) { 'TESTE — ' } else { '' }
$corpo = "${prefixo}AMBI WhatsApp: agente possivelmente DESCONECTADO (precisa reparear).`r`n`r`n" +
         (($saida | ForEach-Object { [string]$_ }) -join "`r`n")

# 1) Log de Eventos do Windows (sempre). Cria a fonte na 1a vez (exige admin/SYSTEM).
try {
  if (-not [System.Diagnostics.EventLog]::SourceExists($fonte)) {
    New-EventLog -LogName Application -Source $fonte
  }
  Write-EventLog -LogName Application -Source $fonte -EntryType Error -EventId 1001 -Message $corpo
} catch {
  # Sem permissao p/ criar a fonte: registra na fonte generica p/ nao perder o alerta.
  try { Write-EventLog -LogName Application -Source 'Application' -EntryType Error -EventId 1001 -Message $corpo } catch { }
}

# 2) E-mail (opcional — so se configurado).
if ($SmtpServer -and $De -and $Para) {
  try {
    Send-MailMessage -SmtpServer $SmtpServer -Port $SmtpPort -From $De -To $Para `
      -Subject 'ALERTA: AMBI WhatsApp desconectado' -Body $corpo -Encoding UTF8
  } catch { }
}

exit 1
