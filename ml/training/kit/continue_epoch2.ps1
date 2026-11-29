# Continue the chosen models from their epoch-1 checkpoint through epoch 2 (same schedule, same data order).
#   .\ml\training\kit\continue_epoch2.ps1                       # all five
#   .\ml\training\kit\continue_epoch2.ps1 -Models granite-3.3-8b
param(
    [string[]]$Models = @("qwen2.5-coder-7b", "deepseek-coder-6.7b", "granite-3.3-8b", "llama-3.1-8b", "seed-coder-8b"),
    [string]$Gold = "data\swe_smith_gold",
    [string]$Out = "adapters"
)
foreach ($m in $Models) {
    $log = Join-Path $Out "$m\train.log"
    Write-Host "=== $m : epoch 2 ==="
    $pref = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    $env:PYTHONUNBUFFERED = "1"  # show loss lines as they happen, not in delayed chunks
    python ml\training\train_repair.py --model $m --gold $Gold --out (Join-Path $Out $m) --stop-after-epoch 2 2>&1 |
        ForEach-Object { if ($_ -is [System.Management.Automation.ErrorRecord]) { $_.Exception.Message } else { "$_" } } |
        Where-Object { $_.Trim() -ne "" } | Tee-Object -FilePath $log -Append
    $code = $LASTEXITCODE
    if ($code -eq 0) { python ml\training\kit\export_run.py --out (Join-Path $Out $m) }  # mlflow_run.json for sending back
    $ErrorActionPreference = $pref
    if ($code -ne 0) { Write-Host "$m failed (exit $code); see $log." }
}
python ml\training\kit\status.py --out $Out
