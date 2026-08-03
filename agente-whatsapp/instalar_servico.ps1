# Registra o agente de WhatsApp como servico NSSM `ambi-whatsapp`.
# Espelha as convencoes do ambi-mcp-server (log rotativo, auto-start).
#
# PRE-REQUISITO: parear ANTES em foreground (npm run parear / node index.js),
# escanear o QR e confirmar "WhatsApp conectado". So entao instalar o servico —
# headless o agente nao consegue exibir QR (em modo servico, QR = erro fatal).
#
# RODE COMO ADMINISTRADOR:
#   Start-Process powershell -Verb RunAs
#   & C:\ambi\agente-whatsapp\instalar_servico.ps1
#
#Requires -RunAsAdministrator

$ErrorActionPreference = "Stop"

$nssm   = "C:\ambi\nssm\nssm.exe"
$svc    = "ambi-whatsapp"
$dir    = "C:\ambi\agente-whatsapp"
$script = "C:\ambi\agente-whatsapp\index.js"
$log    = "C:\ambi\logs\agente-whatsapp.log"
$sessao = "C:\ambi\sessions\creds.json"

$node = (Get-Command node -ErrorAction SilentlyContinue).Source
if (-not $node)              { throw "node.exe nao encontrado no PATH" }
if (-not (Test-Path $script)) { throw "index.js nao encontrado: $script" }
if (-not (Test-Path $nssm))   { throw "nssm.exe nao encontrado: $nssm" }

# Token obrigatorio no .env (senao o agente sobe e morre no boot).
$envFile = Join-Path $dir ".env"
if (-not (Test-Path $envFile)) { throw ".env nao encontrado em $envFile" }
$temToken = Select-String -Path $envFile -Pattern '^\s*PIPELINE_BEARER_TOKEN=\S' -Quiet
if (-not $temToken) { throw "PIPELINE_BEARER_TOKEN vazio no .env - copie o token de C:\ambi\pipeline\.env" }

# Sessao deve existir (pareamento feito). Sem isso, o servico headless so loga
# fatal pedindo pareamento. Avisar, nao bloquear (permite reinstalar config).
if (-not (Test-Path $sessao)) {
    Write-Warning "Sessao nao encontrada ($sessao). Pareie em foreground ANTES de iniciar: cd $dir; node index.js"
}

$existe = Get-Service $svc -ErrorAction SilentlyContinue
if ($existe) {
    Write-Host "Servico ja existe - parando para reconfigurar..."
    & $nssm stop $svc | Out-Null
} else {
    Write-Host "Instalando servico $svc..."
    & $nssm install $svc $node $script | Out-Null
}

# Configuracao (idempotente) no padrao ambi-mcp-server.
& $nssm set $svc AppDirectory   $dir                 | Out-Null
& $nssm set $svc AppParameters  $script              | Out-Null
& $nssm set $svc AppStdout      $log                 | Out-Null
& $nssm set $svc AppStderr      $log                 | Out-Null
& $nssm set $svc AppRotateFiles 1                    | Out-Null
& $nssm set $svc AppRotateBytes 10485760             | Out-Null
& $nssm set $svc Start          SERVICE_AUTO_START   | Out-Null
& $nssm set $svc DisplayName    $svc                 | Out-Null
& $nssm set $svc Description    "AMBI agente de WhatsApp (Baileys) - ingere grupos no pipeline 8010" | Out-Null
# Parada graciosa: envia Ctrl+C (console) e espera o flush dos buffers antes de matar.
& $nssm set $svc AppStopMethodConsole 8000           | Out-Null

Write-Host "Iniciando $svc..."
& $nssm start $svc | Out-Null
Start-Sleep -Seconds 3

Write-Host "`n--- Status ---"
Get-Service $svc | Format-Table -AutoSize
Write-Host "Acompanhe o log: Get-Content $log -Wait -Tail 30"
