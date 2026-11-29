param([ValidateSet('database','repair','api','web')][string]$Service)
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
# All Python imports resolve to THIS copy, even if the caller has an old PYTHONPATH.
$env:PYTHONPATH = "$PSScriptRoot\contracts;$PSScriptRoot\orchestrator;$PSScriptRoot\platform\api;$PSScriptRoot\ml\repair_api"
if (!$Service) { throw 'Choose -Service database, repair, api, or web. Run each in its own terminal.' }
switch ($Service) {
    'database' { docker compose -p svaga5-e2e -f docker-compose.dev.yml up -d postgres }
    'repair' { & .\.venv\Scripts\python.exe -m uvicorn repair_service.app:app --host 127.0.0.1 --port 8100 --env-file .env }
    'api' { & .\.venv\Scripts\python.exe -m uvicorn svaga_platform.main:app --host 127.0.0.1 --port 8000 --env-file .env }
    'web' {
        $env:NEXT_PUBLIC_API_URL = 'http://localhost:8000'
        Set-Location platform/web
        npm.cmd run dev
    }
}
if ($LASTEXITCODE -ne 0) { throw "$Service exited with code $LASTEXITCODE" }
