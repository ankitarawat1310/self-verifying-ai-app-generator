# Train every candidate for ONE epoch (checkpointed), one after another, on this GPU.
# Each model pauses at the end of epoch 1 with a full checkpoint and adapters\<model>\adapter-epoch1.
# Afterwards, decide on epoch 2 from adapters\<model>\progress.json (epoch_seconds) and run continue_epoch2.ps1.
#
#   .\ml\training\kit\train_epoch1_all.ps1
#   .\ml\training\kit\train_epoch1_all.ps1 -Models qwen2.5-coder-7b,llama-3.1-8b
param(
    [string[]]$Models = @("qwen2.5-coder-7b", "deepseek-coder-6.7b", "granite-3.3-8b", "llama-3.1-8b", "seed-coder-8b"),
    [string]$Gold = "data\swe_smith_gold",
    [string]$Out = "adapters"
)
$ErrorActionPreference = "Stop"
python ml\training\preflight.py --gold $Gold --out $Out --models $Models
if ($LASTEXITCODE -ne 0) { Write-Host "Preflight failed: fix the FAIL lines first."; exit 1 }

foreach ($m in $Models) {
    $log = Join-Path $Out "$m\train.log"
    New-Item -ItemType Directory -Force -Path (Join-Path $Out $m) | Out-Null
    Write-Host "=== $m : epoch 1 (log: $log) ==="
    # PyTorch writes a harmless "triton not found" note to stderr. With Stop, PowerShell
    # treats that native stderr (merged by 2>&1) as a terminating error and kills the run.
    $pref = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    $env:PYTHONUNBUFFERED = "1"  # show loss lines as they happen, not in delayed chunks
    python ml\training\train_repair.py --model $m --gold $Gold --out (Join-Path $Out $m) --stop-after-epoch 1 2>&1 |
        ForEach-Object { if ($_ -is [System.Management.Automation.ErrorRecord]) { $_.Exception.Message } else { "$_" } } |
        Where-Object { $_.Trim() -ne "" } | Tee-Object -FilePath $log -Append
    $code = $LASTEXITCODE
    if ($code -eq 0) { python ml\training\kit\export_run.py --out (Join-Path $Out $m) }  # mlflow_run.json for sending back
    $ErrorActionPreference = $pref
    if ($code -ne 0) { Write-Host "$m failed (exit $code); see $log. Continuing with the next model." }
}
python ml\training\kit\status.py --out $Out
