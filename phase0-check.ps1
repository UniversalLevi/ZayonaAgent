<#
Zayona Agent - Phase 0 environment and feasibility check
Read-only by default: inspects hardware, tools, Ollama and (optionally) benchmarks a model.
Usage:
  .\phase0-check.ps1                          # inspect only
  .\phase0-check.ps1 -Model "qwen3.5:4b"      # also benchmark if the model is already installed
  .\phase0-check.ps1 -Model "qwen3.5:4b" -Pull  # download the model first (needs internet)
  Add -NumCtx 8192 to test the larger context.
Writes phase0-report.md in the current folder.
#>
param(
  [string]$Model = "",
  [switch]$Pull,
  [int]$NumCtx = 4096
)

$ErrorActionPreference = "Continue"
$report = New-Object System.Collections.Generic.List[string]
function Add-Line([string]$t) { $report.Add($t); Write-Host $t }
function Try-Cmd([string]$cmd, [string[]]$cmdArgs) {
  try { (& $cmd @cmdArgs 2>&1 | Out-String).Trim() } catch { "NOT FOUND or failed: $($_.Exception.Message)" }
}

Add-Line "# Zayona Phase 0 report ($(Get-Date -Format s))"
Add-Line "`n## System"
$os = Get-CimInstance Win32_OperatingSystem
$cpu = Get-CimInstance Win32_Processor
Add-Line "- OS: $($os.Caption) build $($os.BuildNumber)"
Add-Line "- CPU: $($cpu.Name)"
Add-Line "- RAM total: $([math]::Round($os.TotalVisibleMemorySize/1MB,1)) GB, free: $([math]::Round($os.FreePhysicalMemory/1MB,1)) GB"
$disk = Get-PSDrive -Name ($PWD.Drive.Name)
Add-Line "- Free disk on $($PWD.Drive.Name): $([math]::Round($disk.Free/1GB,1)) GB"

Add-Line "`n## GPU"
Add-Line '```'
Add-Line (Try-Cmd "nvidia-smi" @("--query-gpu=name,driver_version,memory.total,memory.used","--format=csv"))
Add-Line '```'

Add-Line "`n## Toolchain"
Add-Line "- Python: $(Try-Cmd 'python' @('--version'))"
Add-Line "- Node: $(Try-Cmd 'node' @('--version'))"
Add-Line "- npm: $(Try-Cmd 'npm' @('--version'))"
Add-Line "- Git: $(Try-Cmd 'git' @('--version'))"
Add-Line "- Ollama: $(Try-Cmd 'ollama' @('--version'))"

Add-Line "`n## Ollama API (127.0.0.1:11434)"
$base = "http://127.0.0.1:11434"
$apiUp = $false
try {
  $tags = Invoke-RestMethod "$base/api/tags" -TimeoutSec 5
  $apiUp = $true
  Add-Line "- API reachable. Installed models:"
  foreach ($m in $tags.models) { Add-Line "  - $($m.name) ($([math]::Round($m.size/1GB,2)) GB)" }
  if (-not $tags.models) { Add-Line "  - (none)" }
} catch {
  Add-Line "- API NOT reachable: $($_.Exception.Message)"
  Add-Line "  Start Ollama (open the app or run 'ollama serve') and re-run."
}

if ($apiUp -and $Model -ne "") {
  if ($Pull) {
    Add-Line "`n## Pulling $Model"
    & ollama pull $Model
  }
  $installed = (Invoke-RestMethod "$base/api/tags").models.name
  if ($installed -notcontains $Model) {
    Add-Line "`n- Model '$Model' is not installed. Verify the exact tag at ollama.com/library, then re-run with -Pull."
  } else {
    Add-Line "`n## Benchmark: $Model (num_ctx=$NumCtx)"
    $vramBefore = Try-Cmd "nvidia-smi" @("--query-gpu=memory.used","--format=csv,noheader")
    $body = @{
      model = $Model; stream = $false
      prompt = "Explain in about 200 words how a TCP three-way handshake works."
      options = @{ num_ctx = $NumCtx }
    } | ConvertTo-Json -Depth 4
    try {
      $r = Invoke-RestMethod "$base/api/generate" -Method Post -Body $body -ContentType "application/json" -TimeoutSec 600
      $tps = [math]::Round($r.eval_count / ($r.eval_duration/1e9), 1)
      Add-Line "- Load time: $([math]::Round($r.load_duration/1e9,2)) s"
      Add-Line "- Prompt tokens: $($r.prompt_eval_count)"
      Add-Line "- Generated tokens: $($r.eval_count) at $tps tokens/s"
      Add-Line "- VRAM used before: $vramBefore MiB"
      Add-Line "- VRAM used after:  $(Try-Cmd 'nvidia-smi' @('--query-gpu=memory.used','--format=csv,noheader')) MiB"
      Add-Line "- Ollama placement (GPU vs CPU split):"
      Add-Line '```'
      Add-Line (Try-Cmd "ollama" @("ps"))
      Add-Line '```'
    } catch {
      Add-Line "- Generation FAILED: $($_.Exception.Message)"
    }
  }
}

Add-Line "`n## Manual checks still needed"
Add-Line "- Offline test: disable Wi-Fi/Ethernet, re-run with -Model, confirm it still generates."
Add-Line "- Run once with -NumCtx 8192 and compare VRAM and speed."
Add-Line "- Watch Task Manager for RAM pressure during generation."

$report | Out-File -Encoding utf8 "phase0-report.md"
Write-Host "`nReport saved to phase0-report.md"