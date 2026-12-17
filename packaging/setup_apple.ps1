# Instala o componente da Apple que o Ponte usa para falar com o iPhone pelo cabo
# (servico "Apple Mobile Device" + driver USB), sempre da fonte oficial:
#   1) app "Apple Devices" da Microsoft Store (via winget, sem precisar abrir a Store)
#   2) se nao der: iTunes (instalador oficial da Apple, via winget)
#   3) se nao houver winget: abre a pagina do Apple Devices na Microsoft Store
# Uso: powershell -ExecutionPolicy Bypass -File setup_apple.ps1 [-Quiet]
# Saida: 0 = componente presente/instalado | 1 = precisa de acao do usuario
param([switch]$Quiet)
$ErrorActionPreference = "SilentlyContinue"
$Host.UI.RawUI.WindowTitle = "Ponte - componente da Apple"

function Say($msg) { if (-not $Quiet) { Write-Host $msg } }

function Test-Apple {
    try {
        $c = New-Object Net.Sockets.TcpClient
        $t = $c.ConnectAsync("127.0.0.1", 27015)
        $ok = $t.Wait(1500) -and $c.Connected
        $c.Close()
        if ($ok) { return "running" }
    } catch {}
    if (Get-AppxPackage -Name "AppleInc.*") { return "installed" }
    if (Get-Service | Where-Object { $_.DisplayName -like "*Apple Mobile Device*" }) { return "installed" }
    return "missing"
}

$state = Test-Apple
if ($state -ne "missing") {
    Say "Componente da Apple encontrado ($state)."
    if ($state -eq "installed") {
        # Instalado mas parado: tenta iniciar o servico classico (iTunes). No Apple Devices
        # ele sobe sozinho quando o iPhone e conectado.
        Get-Service | Where-Object { $_.DisplayName -like "*Apple Mobile Device*" } | Start-Service
    }
    exit 0
}

$winget = Get-Command winget -ErrorAction SilentlyContinue
if ($winget) {
    Say "Instalando o Apple Devices (Microsoft Store)..."
    winget install --id 9NP83LWLPZ9K --source msstore --accept-package-agreements --accept-source-agreements --silent
    if ((Test-Apple) -ne "missing") { Say "Apple Devices instalado."; exit 0 }

    Say "Tentando o iTunes (instalador oficial da Apple)..."
    winget install --id Apple.iTunes -e --accept-package-agreements --accept-source-agreements --silent
    if ((Test-Apple) -ne "missing") { Say "iTunes instalado."; exit 0 }
}

Say "Nao foi possivel instalar automaticamente. Abrindo a Microsoft Store..."
Start-Process "ms-windows-store://pdp/?ProductId=9NP83LWLPZ9K"
exit 1
