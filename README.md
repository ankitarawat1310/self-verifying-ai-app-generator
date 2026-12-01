# SVAGA 5.0

**Self-Verifying Agent-Generated Applications** turns a plain-English request into a small full-stack application built with React, FastAPI, PostgreSQL, and Docker Compose. The pipeline builds the app, runs executable checks, attempts bounded repairs when appropriate, and packages a downloadable ZIP only after the verification gate passes.

The SVAGA platform is a separate Next.js web application with a FastAPI API. It provides sign-in, model selection, a live Thinking panel, run history, administration, bundle downloads, and optional temporary previews of successful apps.

## Scope and verification

SVAGA targets small data-management applications: for example, an inventory tracker with validated create, read, update, and delete operations. Payments, third-party API integrations, real-time features, file uploads, and mobile apps are outside the current generation scope.

A successful run means that the generated application passed the implemented checks for that build. It is not a guarantee of general correctness, security, or production readiness.

```mermaid
flowchart TD
    Request[App request] --> Architect[Architect and app contract]
    Architect --> Tests[Test writer]
    Tests --> Builders[Database, backend, and frontend builders]
    Builders --> Gate[Verification gate]
    Gate -->|Pass| Package[Optional critic review, then ZIP bundle]
    Gate -->|Fail| Triage[Failure triage]
    Triage -->|App defect, budget available| Repair[Localized repair]
    Repair --> Gate
    Triage -->|Test defect, budget available| TestFix[Test correction]
    TestFix --> Gate
    Triage -->|Infrastructure issue or exhausted budget| Blocked[Blocked run with evidence]
```

The gate checks backend build, frontend build, database migration, contract conformance, API tests, and browser smoke tests. The default pipeline allows two repair rounds and one test-correction round. The optional Tier 2 critic provides advisory findings after the gate passes; it does not decide whether the app passes.

Run artifacts include events, recorded model calls, failure evidence, and snapshots. Successful bundles contain the generated app, tests, Docker Compose configuration, a file-hash manifest, and a verification report.

## Models and routing

| Role | Project configuration |
| --- | --- |
| App generation | `svaga-qwen3-coder:30b`, created from `qwen3-coder:30b` with the checked-in 16K-context Modelfile |
| Localized Python repair | `svaga-repair-seed-v2`, the selected fine-tuned Seed-Coder-8B model, served through the repair API |
| TypeScript repair and fallback | Generation/base-model route; the Python repair model is not a TypeScript specialist |
| Optional hybrid planning | A separate planner endpoint for the architect, test writer, and failure judge; builders stay on the generation endpoint |

Ollama exposes an OpenAI-compatible API. Using that local endpoint does **not** require an OpenAI account or API key. OpenAI-hosted generation or planning is optional and requires separate credentials and model access. See [OpenAI integration notes](docs/openai-generation.md).

The selected repair model and evaluation evidence are recorded in [winner.json](docs/ml/winner.json). Training uses function-pair data; the preparation, training, and evaluation tooling lives under `ml/`. See the [training-format decision](docs/ml/training-format-decision.md), [gold dataset manifest](docs/ml/gold_manifest.json), and [held-out evaluation notes](docs/ml/heldout.md). Recorded evaluation results apply to their named datasets and configurations, not every generated application.

Model weights are distributed separately and are excluded from Git. A Hugging Face model repository stores the weights; uploading a GGUF there does not start an inference server. Obtain the team's repair GGUF and accompanying `Modelfile` before enabling the fine-tuned repair route.

## Repository layout

| Path | Purpose |
| --- | --- |
| `contracts/` | Shared schemas for app contracts, events, repairs, and bundle manifests |
| `orchestrator/` | LangGraph pipeline, generation agents, verification, repair, packaging, and evaluation commands |
| `platform/api/` | Authentication, runs, leased job queue, workers, SSE events, administration, and previews |
| `platform/web/` | Next.js platform UI |
| `ml/repair_api/` | FastAPI service for the deployed Python repair models |
| `ml/databricks/`, `ml/pipeline/` | Dataset preparation and reproducible data processing |
| `ml/training/`, `ml/eval/` | Fine-tuning and evaluation tooling |
| `ollama/` | Generation-model configuration |
| `deploy/` | Container images, deployment Compose file, environment template, and Caddy configuration |
| `sandbox/` | Isolation notes and independent bundle verification |
| `docs/` | Runbooks, deployment notes, model decisions, and implementation notes |
| `legacy/` | Earlier project implementations retained for reference |

## Deployment: set up and run the platform

The steps below run the platform on a Windows machine and exercise its core functionality. Run the PowerShell commands from the repository root.

### Prerequisites

- Python 3.11 or newer and Node.js 20 or newer.
- Docker Desktop with Linux containers and Docker Compose supporting `!reset` and `!override`.
- Ollama for local inference, or separately configured reachable model endpoints.
- Enough memory and disk space for the chosen models, their context windows, and Docker workloads. Model file size alone is not the runtime memory requirement.

The [Windows runbook](docs/runbook-windows.md) includes WSL guidance for machines where native Python libraries are blocked.

### Install dependencies and configure the platform

```powershell
.\setup-platform.ps1
```

This creates `.venv`, installs the runtime packages with `requirements-runtime.txt` constraints, installs web dependencies, and copies `.env.example` to `.env` if it does not already exist.

Edit `.env` before starting services:

- Set `SVAGA_JWT_SECRET` to a long random secret and choose `SVAGA_ADMIN_EMAIL` and `SVAGA_ADMIN_PASSWORD`.
- Check `SVAGA_DATABASE_URL` against the development PostgreSQL configuration.
- Keep `SVAGA_START_WORKER=1` and `SVAGA_GATE_RUNNER=docker` for normal generation.
- Configure the model endpoints and names below. Set `SVAGA_ALLOW_SIGNUP=0` if only provisioned accounts should have access.
- Set `SVAGA_PREVIEW=1` only when you want temporary previews; it is disabled by default.

Generate a session secret locally with:

```powershell
.\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(48))"
```

Do not commit `.env`, tokens, passwords, or model weights.

### Prepare the models

For the generation model:

```powershell
ollama pull qwen3-coder:30b
ollama create svaga-qwen3-coder:30b -f ollama/Modelfile.qwen3-coder-16k
```

For Python repair, place the team's `Modelfile` and GGUF in the same local folder. Ensure the `FROM` filename inside the Modelfile matches the GGUF filename. From that folder, run:

```powershell
ollama create svaga-repair-seed-v2 -f Modelfile
ollama list
```

The local configuration in `.env` should include:

```dotenv
SVAGA_LLM_BASE_URL=http://localhost:11434/v1
SVAGA_LLM_MODEL=svaga-qwen3-coder:30b
SVAGA_REPAIR_URL=http://localhost:8100
REPAIR_LLM_BASE_URL=http://localhost:11434/v1
REPAIR_MODEL=svaga-repair-seed-v2
REPAIR_MODELS=svaga-repair-seed-v2
```

`REPAIR_MODELS` is an allowlist: installing another model in Ollama does not automatically enable it in the UI. For local-only operation, leave `SVAGA_PLANNER_MODEL` unset or empty.

### Start the platform

Run each command in its own PowerShell terminal from the repository root. The database command returns after starting PostgreSQL; keep the repair, API, and web terminals open.

```powershell
.\start-platform.ps1 -Service database
```

```powershell
.\start-platform.ps1 -Service repair
```

```powershell
.\start-platform.ps1 -Service api
```

```powershell
.\start-platform.ps1 -Service web
```

Open **http://localhost:3000** and sign in with the administrator email and password configured in `.env`.

Check the services with:

```powershell
Invoke-RestMethod http://localhost:8000/health
Invoke-RestMethod http://localhost:8100/models
```

The platform health response covers the API, database, and worker liveness. It does not prove that model inference works. The repair `/models` endpoint confirms that enabled models are visible to the repair service; a successful generation and a planted-bug repair run exercise the complete path.

### Generate and verify your first app

1. Open **New run** in the platform.
2. Select `svaga-qwen3-coder:30b` as the generation model and `svaga-repair-seed-v2` as the Python repair model.
3. Enter this example request:

   > Inventory tracker: items with name and quantity; list, add, edit, delete.

4. Leave **Demo: plant a bug** unchecked for the first run, then click **Generate and verify**.
5. Follow the Thinking panel as the pipeline creates the contract, writes tests, builds the application, and runs verification. If an eligible failure occurs, the pipeline attempts a repair within its configured budget.
6. When the run shows **succeeded**, click **Download app ZIP**. A failed or blocked run does not produce a verified downloadable app.
7. Open **History** to return to the run and review its results.

### Exercise the repair functionality

Create another run with the same request and model selections, this time checking **Demo: plant a bug** before submitting. This deliberately introduces a backend defect so the repair flow can be exercised. Review the Thinking panel for the failing check, repair attempt, and subsequent verification result. Confirm the final status and repair-round count rather than assuming the repair succeeded.

### Open a live preview

To enable previews, set `SVAGA_PREVIEW=1` in `.env`, then stop the API terminal with **Ctrl+C** and restart it:

```powershell
.\start-platform.ps1 -Service api
```

Open a successful run and click **Start preview**. Open the preview URL provided by the platform and try adding, editing, and deleting inventory items. Preview data is temporary and is removed when the preview stops. Download the ZIP for a separate installation with its own persistent data.

The preview uses a separate local port. These instructions assume the browser and platform are on the same machine; a remote server needs additional routing or port forwarding for that preview port.

### Try the recorded fixture without model inference

With dependencies installed and Docker running, this CLI command exercises the inventory fixture and a deliberately planted bug:

```powershell
.\.venv\Scripts\python.exe -m svaga_orch run "Inventory tracker: items with name and quantity; list, add, edit, delete" --fixture inventory --plant-bug --gate docker --out runs/fixture-docker
```

Use a fresh output directory for another attempt. The fixture uses recorded responses, not live model inference; initial Docker image downloads still require network access. A successful run writes `bundle.zip` and `events.jsonl` into the output directory.

For a fixture-backed web demonstration, set `SVAGA_LLM_FIXTURE=inventory` in `.env` and restart the API. Remove it and restart again before evaluating real models. The CLI reads its process environment; unlike the startup scripts, it does not automatically load `.env`.

## Verify a downloaded application

The ZIP contains its own setup instructions. To check a bundle independently on a machine with Python and Docker:

```powershell
python sandbox/verify_bundle.py path/to/bundle.zip
```

The verifier checks file hashes, builds and starts the app, checks its HTTP endpoints, runs the bundled tests, and tears down its test deployment, including its volumes.

## Development checks

The [CI workflow](.github/workflows/ci.yml) runs Ruff, Python tests, deployment Compose validation, TypeScript checking, and the web production build.

To prepare the full Python test environment after local setup:

```powershell
.\.venv\Scripts\python.exe -m pip install -e ml ruff
$env:SVAGA_TEST_DATABASE_URL = "postgresql://svaga:svaga@localhost:5432/postgres"
$env:SVAGA_GATE_PG_ADMIN_URL = "postgresql://svaga:svaga@localhost:5432/postgres"
.\.venv\Scripts\python.exe -m playwright install chromium
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe -m pytest -q contracts/tests platform/api/tests orchestrator/tests ml/repair_api/tests ml/tests
```

PostgreSQL, Node.js, and the web dependencies must be available for integration tests. The test database account must be able to create throwaway databases. Training and large-dataset evaluation have additional dependencies described in `ml/pyproject.toml` and the ML documentation.

For web checks, run from `platform/web`:

```powershell
npm run typecheck
npm run build
```
