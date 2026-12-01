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

## Local setup on Windows

Run the following PowerShell commands from the repository root.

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

Open **http://localhost:3000** and sign in with your configured admin account. Select the generation and repair models, describe a small app, and choose **Generate and verify**.

Check the services with:

```powershell
Invoke-RestMethod http://localhost:8000/health
Invoke-RestMethod http://localhost:8100/models
```

The platform health response covers the API, database, and worker liveness. It does not prove that model inference works. The repair `/models` endpoint confirms that enabled models are visible to the repair service; a successful generation and a planted-bug repair run exercise the complete path.

### Try the recorded fixture without model inference

With dependencies installed and Docker running, this CLI command exercises the inventory fixture and a deliberately planted bug:

```powershell
.\.venv\Scripts\python.exe -m svaga_orch run "Inventory tracker: items with name and quantity; list, add, edit, delete" --fixture inventory --plant-bug --gate docker --out runs/fixture-docker
```

Use a fresh output directory for another attempt. The fixture uses recorded responses, not live model inference; initial Docker image downloads still require network access. A successful run writes `bundle.zip` and `events.jsonl` into the output directory.

For a fixture-backed web demonstration, set `SVAGA_LLM_FIXTURE=inventory` in `.env` and restart the API. Remove it and restart again before evaluating real models. The CLI reads its process environment; unlike the startup scripts, it does not automatically load `.env`.

## Deployment

The checked-in [deployment Compose file](deploy/docker-compose.yml) describes a Linux GPU host running PostgreSQL, the API/workers, repair API, Ollama, web UI, and Caddy. It requires Docker access for the verification gate and NVIDIA GPU support for its Ollama service. It is not a ready-made CPU-only deployment.

On that host, start by copying the deployment environment template:

```bash
cp deploy/.env.example deploy/.env
```

Before launching, configure the domain, secrets, administrator account, and model routing in `deploy/.env`. The deployment template includes optional OpenAI hybrid settings. For Ollama-only operation, clear `SVAGA_PLANNER_MODEL`, `SVAGA_PLANNER_BASE_URL`, and `OPENAI_API_KEY`, and restrict `SVAGA_ENABLED_GENERATION_MODELS` to `svaga-qwen3-coder:30b`.

```bash
docker compose -f deploy/docker-compose.yml --env-file deploy/.env up -d --build
```

Provision both model names inside the model server before submitting runs; starting the containers does not download or import the weights. The Compose file mounts `ollama/` at `/modelfiles` and `deploy/models/` at `/models` for this purpose. Public HTTPS requires a hostname resolving to the server and reachable ports 80 and 443. The platform health endpoint is `https://<your-domain>/api/health`.

The team's [deployment and restart notes](docs/deployment-notes.md) document a separate DigitalOcean platform VM with Ollama hosted on RunPod. For separate model hosting, configure **both** `SVAGA_LLM_BASE_URL` and `REPAIR_LLM_BASE_URL`; the checked-in Compose file defaults the repair endpoint to its internal Ollama service. Running without that bundled GPU service requires an adapted Compose configuration. Protect remote model access with a private connection or authenticated transport.

An AWS platform VM can use the same separation of platform and model hosting, but an SSH-forwarded laptop Ollama endpoint remains dependent on the laptop and tunnel. Public website access alone does not remove that dependency. See [deployment details](deploy/README.md) for the container layout and isolation boundaries.

### Previews, persistence, and isolation

- Live previews are temporary and start only from successful bundles. Their databases are discarded when previews stop.
- Preview ports bind to loopback by default. A remote preview needs an explicit tunnel or appropriately secured routing; forwarding only the platform port does not forward preview ports.
- Preserve the platform PostgreSQL data and `/srv/svaga-runs` when moving or rebuilding the deployment. Model files and platform data are separate backups.
- The API mounts the host Docker socket to run generated-app containers. This gives the trusted platform powerful access to the host; use a dedicated host and keep generated code inside the gate containers.
- The Docker gate uses internal runtime networks, non-root containers, and throwaway databases. These controls do not make the entire platform a security boundary against arbitrary hostile code. The local gate is for trusted development and CI only.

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

## Troubleshooting

| Symptom | Check |
| --- | --- |
| Model list is empty or Ollama cannot be reached | Verify the endpoint from the machine/container making the request, `ollama list`, and the model allowlists. `localhost` inside a container refers to that container. |
| A run remains queued | Check `SVAGA_START_WORKER`, the health endpoint's `workers_alive` field, and API logs. |
| Live preview is disabled | Set `SVAGA_PREVIEW=1` and restart/recreate the API service. |
| Preview URL refuses the connection | Confirm the preview is still running and its assigned port is reachable through the intended tunnel or routing. |
| Docker rejects Compose override tags | Update Docker Compose to a version supporting `!reset` and `!override`. |
| Generation or verification fails | Inspect the Thinking panel, run events, saved model responses, and gate evidence; a healthy platform does not guarantee a successful generation. |
