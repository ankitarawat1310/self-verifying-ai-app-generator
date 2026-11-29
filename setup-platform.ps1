param([string]$Python = "python")
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
if (!(Test-Path '.venv\Scripts\python.exe')) {
    & $Python -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw 'Python 3.11+ is required. Pass -Python with its executable path.' }
}
& .\.venv\Scripts\python.exe -m pip install -c requirements-runtime.txt -e "contracts[test]" -e orchestrator -e "platform/api[test]" -e ml/repair_api
if ($LASTEXITCODE -ne 0) { throw 'Python dependency installation failed' }
Push-Location platform/web
try {
    npm.cmd ci
    if ($LASTEXITCODE -ne 0) { throw 'Frontend dependency installation failed' }
} finally { Pop-Location }
if (!(Test-Path .env)) { Copy-Item .env.example .env }
Write-Host 'Setup complete. Configure .env (see .env.example and docs/runbook-windows.md), then run start-platform.ps1.'
