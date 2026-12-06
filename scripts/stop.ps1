# Gracefully stop the Zayona backend (falls back to killing it after 10 s).
$pidFile = Join-Path $PWD "data\zayona.pid"
$tokenFile = Join-Path $PWD "data\zayona.token"
if (-not (Test-Path $pidFile)) { Write-Host "Zayona is not running (no PID file)."; exit 0 }
$id = Get-Content $pidFile
if (-not (Get-Process -Id $id -ErrorAction SilentlyContinue)) {
  Write-Host "Process $id was not running."; Remove-Item $pidFile; exit 0
}
if (Test-Path $tokenFile) {
  try {
    Invoke-RestMethod -Method Post "http://127.0.0.1:8765/admin/shutdown" `
      -Headers @{ "X-Zayona-Token" = (Get-Content $tokenFile -Raw).Trim() } -TimeoutSec 5 | Out-Null
  } catch { Write-Host "Graceful request failed: $($_.Exception.Message)" }
}
for ($i = 0; $i -lt 20 -and (Get-Process -Id $id -ErrorAction SilentlyContinue); $i++) { Start-Sleep -Milliseconds 500 }
if (Get-Process -Id $id -ErrorAction SilentlyContinue) {
  Stop-Process -Id $id -Force
  Write-Host "Zayona did not exit in time; force-stopped (PID $id)."
} else {
  Write-Host "Stopped Zayona cleanly (PID $id)."
}
Remove-Item $pidFile -ErrorAction SilentlyContinue
