# Starts the finOps API (port 8000) and dashboard (port 5173) in the background.
# Safe to run repeatedly: a server that is already listening is left alone.
param([switch]$OpenBrowser)

$root = $PSScriptRoot
$logs = Join-Path $root "logs"
New-Item -ItemType Directory -Force $logs | Out-Null

function Test-Port($port) {
    [bool](Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue)
}

if (-not (Test-Port 8000)) {
    Start-Process -WindowStyle Hidden -FilePath "$root\backend\.venv\Scripts\uvicorn.exe" `
        -ArgumentList "finops.api:app", "--host", "127.0.0.1", "--port", "8000" `
        -WorkingDirectory "$root\backend" `
        -RedirectStandardOutput "$logs\api.out.log" -RedirectStandardError "$logs\api.err.log"
}
if (-not (Test-Port 5173)) {
    Start-Process -WindowStyle Hidden -FilePath "cmd.exe" `
        -ArgumentList "/c", "npm.cmd run dev -- --host 127.0.0.1" `
        -WorkingDirectory "$root\frontend" `
        -RedirectStandardOutput "$logs\ui.out.log" -RedirectStandardError "$logs\ui.err.log"
}

# Wait up to 30s for both to come up.
$deadline = (Get-Date).AddSeconds(30)
while ((Get-Date) -lt $deadline -and -not ((Test-Port 8000) -and (Test-Port 5173))) { Start-Sleep -Milliseconds 500 }

"API       http://127.0.0.1:8000  : " + $(if (Test-Port 8000) { "running" } else { "NOT running (see logs\api.err.log)" })
"Dashboard http://localhost:5173  : " + $(if (Test-Port 5173) { "running" } else { "NOT running (see logs\ui.err.log)" })
if ($OpenBrowser -and (Test-Port 5173)) { Start-Process "http://localhost:5173" }
