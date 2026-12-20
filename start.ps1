# Starts Gemini Computer Use: a public https tunnel plus the MCP server.
#
#   powershell -ExecutionPolicy Bypass -File .\start.ps1             (window stays open; Ctrl+C stops)
#   powershell -ExecutionPolicy Bypass -File .\start.ps1 -Background (used at sign-in: hidden, restarts
#                                                                    whatever stops, logs to state\)
#
# Tunnel:
#   - If ngrok-domain.txt holds your free ngrok domain (e.g. abc-123.ngrok-free.app)
#     and ngrok has your authtoken, ngrok is used. The address never changes, so
#     the app in Gemini keeps working across restarts.
#   - Otherwise a Cloudflare quick tunnel is used. Its address changes on every
#     start; then remove the old custom app in Gemini and add the new address.
#
# Stop the background copy: Stop-ScheduledTask -TaskName "Gemini Computer Use"
# (or end its powershell.exe), then the tunnel and server stop with it.

param([switch]$Background)

$ErrorActionPreference = "Stop"
$base = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $base
$state = Join-Path $base "state"
New-Item -ItemType Directory -Force $state | Out-Null
$port = 8765
$python = Join-Path $base ".venv\Scripts\python.exe"
$tunnelLog = Join-Path $state "tunnel.log"
$domainFile = Join-Path $base "ngrok-domain.txt"
$ngrok = Join-Path $base "tools\ngrok\ngrok.exe"
$cloudflared = Join-Path $base "tools\cloudflared.exe"

function Write-Note($text) {
    $line = "{0} [start] {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $text
    Add-Content -Path (Join-Path $state "actions.log") -Value $line -Encoding utf8
    if (-not $Background) { Write-Host $text }
}

# The tunnel must reach the internet directly, not through a local HTTP proxy.
foreach ($v in "HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy") {
    Remove-Item "Env:$v" -ErrorAction SilentlyContinue
}
$env:NO_PROXY = "*"

# Starts the tunnel; returns @(process, public url).
function Start-Tunnel {
    Remove-Item $tunnelLog -ErrorAction SilentlyContinue
    if ((Test-Path $domainFile) -and (Test-Path $ngrok)) {
        $domain = (Get-Content $domainFile -Raw).Trim() -replace "^https?://", "" -replace "/.*$", ""
        $url = "https://$domain"
        $p = Start-Process -FilePath $ngrok -PassThru -WindowStyle Hidden -RedirectStandardOutput $tunnelLog `
            -ArgumentList "http", "$port", "--url", $url, "--log", "stdout", "--log-format", "logfmt"
        for ($i = 0; $i -lt 30; $i++) {
            Start-Sleep 1
            if ($p.HasExited) { break }
            if ((Test-Path $tunnelLog) -and (Select-String -Path $tunnelLog -Pattern "started tunnel" -Quiet)) { return @($p, $url) }
        }
        Stop-Process -Id $p.Id -ErrorAction SilentlyContinue
        throw "ngrok did not start. See $tunnelLog (is the authtoken set? is the domain right?)"
    }
    $p = Start-Process -FilePath $cloudflared -PassThru -WindowStyle Hidden -RedirectStandardError $tunnelLog `
        -ArgumentList "tunnel", "--no-autoupdate", "--url", "http://127.0.0.1:$port", "--http-host-header", "127.0.0.1:$port"
    for ($i = 0; $i -lt 60; $i++) {
        Start-Sleep 1
        if (Test-Path $tunnelLog) {
            $m = Select-String -Path $tunnelLog -Pattern "https://[a-z0-9-]+\.trycloudflare\.com" | Select-Object -First 1
            if ($m) { return @($p, $m.Matches[0].Value) }
        }
    }
    Stop-Process -Id $p.Id -ErrorAction SilentlyContinue
    throw "The tunnel did not start. See $tunnelLog"
}

function Start-Server($url) {
    $env:GCU_PUBLIC_URL = $url
    $env:GCU_PORT = "$port"
    $env:PYTHONUTF8 = "1"
    return Start-Process -FilePath $python -PassThru -WindowStyle Hidden -WorkingDirectory $base `
        -ArgumentList "-u", "-m", "gcu.server" `
        -RedirectStandardOutput (Join-Path $state "server.out.log") -RedirectStandardError (Join-Path $state "server.err.log")
}

$tunnel, $url = Start-Tunnel
Set-Content -Path (Join-Path $state "address.txt") -Value "$url/mcp" -Encoding utf8
Write-Note "tunnel up: $url/mcp"
if (-not $Background) {
    Write-Host ""
    Write-Host "Custom app address for Gemini:  $url/mcp" -ForegroundColor Green
    Write-Host "Pause control any time: Ctrl+Alt+End, or move the mouse to the top-left corner."
    Write-Host "Ctrl+C stops."
    Write-Host ""
}
$server = Start-Server $url

try {
    # Keep both running; restart whichever stops.
    while ($true) {
        Start-Sleep 5
        if ($tunnel.HasExited) {
            Write-Note "tunnel stopped (exit $($tunnel.ExitCode)); restarting"
            Start-Sleep 5
            try {
                $tunnel, $newUrl = Start-Tunnel
                if ($newUrl -ne $url) {
                    # Quick-tunnel address changed: the server must use the new one.
                    $url = $newUrl
                    Set-Content -Path (Join-Path $state "address.txt") -Value "$url/mcp" -Encoding utf8
                    Write-Note "NEW ADDRESS $url/mcp (re-add the app in Gemini)"
                    Stop-Process -Id $server.Id -ErrorAction SilentlyContinue
                }
            } catch {
                Write-Note "tunnel restart failed: $($_.Exception.Message)"
            }
        }
        if ($server.HasExited) {
            Write-Note "server stopped (exit $($server.ExitCode)); restarting"
            Start-Sleep 3
            $server = Start-Server $url
        }
    }
} finally {
    Stop-Process -Id $server.Id -ErrorAction SilentlyContinue
    Stop-Process -Id $tunnel.Id -ErrorAction SilentlyContinue
}
