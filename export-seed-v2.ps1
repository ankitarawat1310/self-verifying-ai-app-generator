param(
    [string]$Python = "python",
    [string]$Adapter = (Join-Path $PSScriptRoot "adapters\seed-coder-8b-v2\adapter"),
    [Parameter(Mandatory=$true)][string]$LlamaCpp,
    [string]$ConvertPython = "",
    [string]$Quant = "int8"
)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$adapterPath = (Resolve-Path -LiteralPath $Adapter).Path
foreach ($name in @("adapter_config.json", "adapter_model.safetensors")) {
    if (!(Test-Path -LiteralPath (Join-Path $adapterPath $name))) { throw "Missing adapter file: $name" }
}
$config = Get-Content -Raw -LiteralPath (Join-Path $adapterPath "adapter_config.json") | ConvertFrom-Json
if ($config.base_model_name_or_path -ne "ByteDance-Seed/Seed-Coder-8B-Instruct") { throw "Unexpected base model" }
$record = Get-Content -Raw -LiteralPath (Join-Path (Split-Path $adapterPath) "run.json") | ConvertFrom-Json
if (!$record.base_revision) { throw "Training record must pin the base revision" }
$outDir = Join-Path $PSScriptRoot "exports\svaga-repair-seed-v2"
$exportArgs = @("ml/training/export_ollama.py", "--model", "seed-coder-8b", "--adapter", $adapterPath,
    "--revision", $record.base_revision, "--out", $outDir, "--llama-cpp", $LlamaCpp, "--quant", $Quant)
if ($ConvertPython) { $exportArgs += @("--convert-python", $ConvertPython) }
& $Python @exportArgs
if ($LASTEXITCODE -ne 0) { throw "Seed v2 export failed; model not registered" }
Write-Host "Export complete. Register with: ollama create svaga-repair-seed-v2 -f $outDir\Modelfile"
