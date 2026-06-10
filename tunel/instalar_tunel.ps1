# Registra o tunel reverso SSH como servico NSSM `ambi-tunel`.
# VM (localhost:8011, MCP server) -> VPS (127.0.0.1:18011), outbound na 22022.
# O NSSM reinicia o ssh.exe se a conexao cair (comportamento de autossh).
#
# RODE COMO ADMINISTRADOR, informando o usuario SSH do VPS:
#   & C:\ambi\tunel\instalar_tunel.ps1 -Usuario SEU_USUARIO_SSH
#
#Requires -RunAsAdministrator
param(
    [Parameter(Mandatory = $true)] [string] $Usuario,
    [string] $Host_ = "grupoamb.app.br",
    [int]    $PortaSsh = 22022,
    [int]    $PortaRemota = 18011,
    [int]    $PortaLocal = 8011
)

$ErrorActionPreference = "Stop"

$nssm  = "C:\ambi\nssm\nssm.exe"
$svc   = "ambi-tunel"
$ssh   = "C:\Windows\System32\OpenSSH\ssh.exe"
$chave = "C:\ambi\tunel\ambi-tunel_ed25519"
$kh    = "C:\ambi\tunel\known_hosts"
$log   = "C:\ambi\logs\tunel.log"

if (-not (Test-Path $ssh))   { throw "ssh.exe nao encontrado: $ssh" }
if (-not (Test-Path $chave)) { throw "chave privada nao encontrada: $chave" }
if (-not (Test-Path $nssm))  { throw "nssm.exe nao encontrado: $nssm" }

# Argumentos do ssh:
#  -N -T            sem comando remoto, sem TTY (so o forward)
#  -R 127.0.0.1:18011:localhost:8011   porta remota no loopback do VPS -> MCP local
#  ExitOnForwardFailure  se o forward falhar, o processo morre e o NSSM reinicia
#  ServerAlive*          detecta queda em ~90s e morre -> NSSM reinicia
#  UserKnownHostsFile    known_hosts proprio (servico roda como SYSTEM, sem perfil)
$argumentos = @(
    "-N", "-T",
    "-p", $PortaSsh,
    "-i", $chave,
    "-o", "ExitOnForwardFailure=yes",
    "-o", "ServerAliveInterval=30",
    "-o", "ServerAliveCountMax=3",
    "-o", "StrictHostKeyChecking=accept-new",
    "-o", "UserKnownHostsFile=$kh",
    # destino IPv4 explicito: "localhost" no ssh.exe do Windows pode resolver
    # para ::1 (IPv6), onde o uvicorn (0.0.0.0, so IPv4) nao escuta -> 502
    "-R", "127.0.0.1:${PortaRemota}:127.0.0.1:${PortaLocal}",
    "$Usuario@$Host_"
) -join " "

$existe = Get-Service $svc -ErrorAction SilentlyContinue
if ($existe) {
    Write-Host "Servico ja existe - parando para reconfigurar..."
    & $nssm stop $svc | Out-Null
} else {
    Write-Host "Instalando servico $svc..."
    & $nssm install $svc $ssh | Out-Null
}

& $nssm set $svc AppParameters   $argumentos          | Out-Null
& $nssm set $svc AppDirectory    "C:\ambi\tunel"      | Out-Null
& $nssm set $svc AppStdout       $log                 | Out-Null
& $nssm set $svc AppStderr       $log                 | Out-Null
& $nssm set $svc AppRotateFiles  1                    | Out-Null
& $nssm set $svc AppRotateBytes  10485760             | Out-Null
& $nssm set $svc Start           SERVICE_AUTO_START   | Out-Null
& $nssm set $svc DisplayName     $svc                 | Out-Null
& $nssm set $svc Description     "AMBI tunel reverso SSH VM->VPS (MCP 8011 -> VPS 18011)" | Out-Null
# Reinicio com atraso para nao marretar o VPS se a rede cair
& $nssm set $svc AppRestartDelay 5000                 | Out-Null

Write-Host "Iniciando $svc..."
& $nssm start $svc | Out-Null
Start-Sleep -Seconds 5

Write-Host "`n--- Status ---"
Get-Service $svc | Format-Table -AutoSize
Write-Host "--- Ultimas linhas do log ---"
if (Test-Path $log) { Get-Content $log -Tail 10 }
Write-Host "`nTeste no VPS (via PuTTY):  curl -s http://127.0.0.1:$PortaRemota/health"
