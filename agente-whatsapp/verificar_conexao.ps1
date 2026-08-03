# verificar_conexao.ps1 - diagnostico rapido do agente de WhatsApp.
#
# Diz, em um comando, se o agente esta CONECTADO ou PRECISA DE ATENCAO. Cobre 3
# modos de falha:
#   (a) servico parado/Paused;
#   (b) sessao invalida/deslogada (fatal, level 60 - precisa reparear);
#   (c) conexao instavel que NAO se recupera (reconecta em loop e/ou nao alcanca
#       o pipeline, tudo em level 40 - o processo geralmente esta travado e
#       precisa de restart). Este (c) foi o caso que passava batido antes.
# NAO exige admin: so le o estado do servico e o log.
#
# Codigo de saida: 0 = saudavel | 1 = problema (util p/ Agendador de Tarefas).
#
# Uso:
#   powershell -ExecutionPolicy Bypass -File C:\ambi\agente-whatsapp\verificar_conexao.ps1
#   (opcional) -Linhas 1000   -> quantas linhas finais do log inspecionar

param([int]$Linhas = 500)

$ErrorActionPreference = 'Stop'
$log = 'C:\ambi\logs\agente-whatsapp.log'

function Epoch([long]$ms) { [DateTimeOffset]::FromUnixTimeMilliseconds($ms).LocalDateTime }

# 1) Estado do servico (sinal mais forte de "parou").
$svc = Get-Service ambi-whatsapp -ErrorAction SilentlyContinue
$estado = if ($svc) { [string]$svc.Status } else { 'AUSENTE' }

# 2) Varre as ultimas N linhas: ultima conexao/fatal + contadores de instabilidade.
$ultConect = $null; $ultFatal = $null
$nConect = 0; $nQueda = 0; $nPipe = 0
if (Test-Path $log) {
  foreach ($linha in Get-Content $log -Tail $Linhas) {
    try { $o = $linha | ConvertFrom-Json } catch { continue }
    switch -Regex ($o.msg) {
      '^WhatsApp conectado\.'                       { $ultConect = $o; $nConect++ }
      'conexao fechada|reconectando|stream errored' { $nQueda++ }
      'falha de rede ao enviar ao pipeline'         { $nPipe++ }
    }
    if ($o.level -eq 60) { $ultFatal = $o }
  }
}

# 3) Veredito.
$problema = $false; $motivo = ''
if ($estado -ne 'Running') {
  $problema = $true; $motivo = "servico $estado"
} elseif ($ultFatal -and (-not $ultConect -or $ultFatal.time -gt $ultConect.time)) {
  $problema = $true; $motivo = "fatal apos ultima conexao (deslogado?): $($ultFatal.msg)"
} elseif ($nConect -eq 0 -and ($nQueda -ge 5 -or $nPipe -ge 20)) {
  # Instavel e sem NENHUMA conexao bem-sucedida na janela: processo travado.
  $problema = $true
  $motivo = "conexao instavel sem recuperar (quedas/reconexoes: $nQueda, falha->pipeline: $nPipe, conexoes OK: 0) - provavel restart"
}

Write-Output "Servico ambi-whatsapp : $estado"
if ($ultConect) { Write-Output "Ultima conexao        : $(Epoch $ultConect.time)" }
else            { Write-Output "Ultima conexao        : (nenhuma nas ultimas $Linhas linhas)" }
Write-Output "Instabilidade (jan.)  : quedas/reconexoes $nQueda | falha->pipeline $nPipe | conexoes OK $nConect"
if ($ultFatal)  { Write-Output "Ultimo fatal          : $(Epoch $ultFatal.time)  ->  $($ultFatal.msg)" }

if ($problema) {
  Write-Output "STATUS: PROBLEMA  ($motivo)"
  Write-Output "Acao: se deslogado -> reparear (docs/runbook-whatsapp.md); se instavel/parado -> reiniciar o servico ambi-whatsapp."
  exit 1
}
Write-Output "STATUS: OK (conectado)"
exit 0
