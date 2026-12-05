# Stop the Zayona backend started by start.ps1.
$pidFile = Join-Path $PWD "data\zayona.pid"
if (-not (Test-Path $pidFile)) { Write-Host "Zayona is not running (no PID file)."; exit 0 }
$id = Get-Content $pidFile
if (Get-Process -Id $id -ErrorAction SilentlyContinue) {
  Stop-Process -Id $id
  Write-Host "Stopped Zayona (PID $id)."
} else {
  Write-Host "Process $id was not running."
}
Remove-Item $pidFile
