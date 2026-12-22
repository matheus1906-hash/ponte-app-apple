# Baixa o componente que o Ponte usa para falar com o Android pelo cabo: o ADB, do pacote oficial
# "platform-tools" do Google. O Ponte nao redistribui o arquivo; os termos de uso sao os do Google:
# https://developer.android.com/studio/terms
# Uso:   powershell -ExecutionPolicy Bypass -File setup_android.ps1 [-Quiet] [-Remove]
# Saida: 0 = componente presente/instalado (ou removido) | 1 = nao foi possivel
param([switch]$Quiet, [switch]$Remove, [string]$Dest = "$env:LOCALAPPDATA\Ponte\adb")
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"  # a barra de progresso deixa o download varias vezes mais lento
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

# Para atualizar: troque a versao e o SHA-256 juntos (o indice oficial e o repository2-3.xml).
$Version = "37.0.3"
$Sha256 = "89d108360a3bf2924d3bea837239edaccc22fd6ff5befd3787c4348a9fe4f09d"
$Url = "https://dl.google.com/android/repository/platform-tools_r$Version-win.zip"
$Files = "adb.exe", "AdbWinApi.dll", "AdbWinUsbApi.dll", "NOTICE.txt", "source.properties"

function Say($msg) { if (-not $Quiet) { Write-Host $msg } }

function Stop-OwnAdb {
    # So o servidor desta pasta: o do Android Studio, por exemplo, continua rodando.
    $exe = Join-Path $Dest "adb.exe"
    Get-Process adb -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $exe } | ForEach-Object {
        Stop-Process -Id $_.Id -Force
        $_.WaitForExit(5000) | Out-Null
    }
}

$tmp = $null
try {
    if ($Remove) {
        Stop-OwnAdb
        foreach ($f in $Files) { Remove-Item -LiteralPath (Join-Path $Dest $f) -Force -ErrorAction SilentlyContinue }
        if ((Test-Path $Dest) -and -not (Get-ChildItem $Dest -Force)) { Remove-Item -LiteralPath $Dest }
        exit 0
    }
    $props = Join-Path $Dest "source.properties"
    if ((Test-Path (Join-Path $Dest "adb.exe")) -and (Test-Path $props) -and
        (Select-String -LiteralPath $props -SimpleMatch "Pkg.Revision=$Version" -Quiet)) {
        Say "Componente do Android encontrado ($Version)."
        exit 0
    }
    $tmp = Join-Path ([IO.Path]::GetTempPath()) ("ponte-adb-" + [Guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory $tmp | Out-Null
    $zip = Join-Path $tmp "platform-tools.zip"
    Say "Baixando o componente do Android (Google, 8 MB)..."
    Invoke-WebRequest -UseBasicParsing $Url -OutFile $zip -TimeoutSec 300
    if ((Get-FileHash $zip -Algorithm SHA256).Hash -ne $Sha256) { throw "O arquivo baixado nao confere com o original." }
    Expand-Archive $zip $tmp
    Stop-OwnAdb
    New-Item -ItemType Directory -Force $Dest | Out-Null
    # source.properties e o ultimo: sem ele, uma copia interrompida e refeita na proxima vez.
    Remove-Item -LiteralPath $props -Force -ErrorAction SilentlyContinue
    foreach ($f in $Files) { Copy-Item (Join-Path $tmp "platform-tools\$f") $Dest -Force }
    Say "Componente do Android instalado."
    exit 0
} catch {
    Say "Nao foi possivel instalar o componente do Android: $($_.Exception.Message)"
    Say "Confira a internet e tente de novo pelo Ponte, na aba Android da tela inicial."
    if (-not $Quiet) { Start-Sleep 8 }
    exit 1
} finally {
    if ($tmp) { Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue }
}
