# Registra o MCP server como servico NSSM `ambi-mcp-server`.
# Espelha as convencoes do ambi-chromadb (log rotativo, auto-start).
#
# RODE COMO ADMINISTRADOR:
#   Start-Process powershell -Verb RunAs
#   & C:\ambi\mcp-server\instalar_servico.ps1
#
#Requires -RunAsAdministrator

$ErrorActionPreference = "Stop"

$nssm   = "C:\ambi\nssm\nssm.exe"
$svc    = "ambi-mcp-server"
$python = "C:\ambi\mcp-server\.venv\Scripts\python.exe"
$script = "C:\ambi\mcp-server\servidor.py"
$dir    = "C:\ambi\mcp-server"
$log    = "C:\ambi\logs\mcp-server.log"

if (-not (Test-Path $python)) { throw "venv python nao encontrado: $python" }
if (-not (Test-Path $script)) { throw "servidor.py nao encontrado: $script" }
if (-not (Test-Path $nssm))   { throw "nssm.exe nao encontrado: $nssm" }

# Token obrigatorio: aborta cedo se o .env nao tiver MCP_BEARER_TOKEN preenchido,
# senao o servico subiria e morreria no boot.
$envFile = Join-Path $dir ".env"
if (-not (Test-Path $envFile)) { throw ".env nao encontrado em $envFile" }
$temToken = Select-String -Path $envFile -Pattern '^\s*MCP_BEARER_TOKEN=\S' -Quiet
if (-not $temToken) { throw "MCP_BEARER_TOKEN vazio no .env - defina antes de instalar o servico" }

$existe = Get-Service $svc -ErrorAction SilentlyContinue
if ($existe) {
    Write-Host "Servico ja existe - parando para reconfigurar..."
    & $nssm stop $svc | Out-Null
} else {
    Write-Host "Instalando servico $svc..."
    & $nssm install $svc $python $script | Out-Null
}

# Configuracao (idempotente) no padrao ambi-chromadb.
& $nssm set $svc AppDirectory   $dir                 | Out-Null
& $nssm set $svc AppParameters  $script              | Out-Null
& $nssm set $svc AppStdout      $log                 | Out-Null
& $nssm set $svc AppStderr      $log                 | Out-Null
& $nssm set $svc AppRotateFiles 1                    | Out-Null
& $nssm set $svc AppRotateBytes 10485760             | Out-Null
& $nssm set $svc Start          SERVICE_AUTO_START   | Out-Null
& $nssm set $svc DisplayName    $svc                 | Out-Null
& $nssm set $svc Description    "AMBI MCP server (tools ERP) - porta 8011" | Out-Null

Write-Host "Iniciando $svc..."
& $nssm start $svc | Out-Null
Start-Sleep -Seconds 3

Write-Host "`n--- Status ---"
Get-Service $svc | Format-Table -AutoSize

Write-Host "--- Health (espera status ok) ---"
try {
    (Invoke-WebRequest -UseBasicParsing http://localhost:8011/health -TimeoutSec 5).Content
} catch {
    Write-Warning "Health falhou - confira C:\ambi\logs\mcp-server.log. Detalhe: $_"
}
