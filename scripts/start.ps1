# Start the Zayona backend in the background (127.0.0.1 only). Run from the repo root.
$ErrorActionPreference = "Stop"
$pidFile = Join-Path $PWD "data\zayona.pid"
New-Item -ItemType Directory -Force (Split-Path $pidFile) | Out-Null

if (Test-Path $pidFile) {
  $old = Get-Content $pidFile
  if (Get-Process -Id $old -ErrorAction SilentlyContinue) {
    Write-Host "Zayona already running (PID $old)."; exit 0
  }
  Remove-Item $pidFile
}

$py = if (Test-Path ".venv\Scripts\python.exe") { ".venv\Scripts\python.exe" } else { "python" }
$p = Start-Process $py -ArgumentList "-m","zayona" -WindowStyle Hidden -PassThru `
  -RedirectStandardError "data\zayona.stderr.log"
$p.Id | Out-File -Encoding ascii $pidFile

Start-Sleep -Seconds 3
try {
  $h = Invoke-RestMethod "http://127.0.0.1:8765/health" -TimeoutSec 5
  Write-Host "Zayona is up (PID $($p.Id)). Status: $($h.status)"
  if (-not $h.ollama.available) { Write-Host "Warning: $($h.ollama.error)" }
} catch {
  Write-Host "Backend did not respond. See data\zayona.stderr.log and data\logs\zayona.log"
  exit 1
}
