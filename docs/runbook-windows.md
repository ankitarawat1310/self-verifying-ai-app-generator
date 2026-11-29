# Runbook: SVAGA 5.0 on a Windows team machine

Commands are PowerShell, run from the repository root.

## 1. Prerequisites (once per machine)

| Tool | Version | Check |
| --- | --- | --- |
| Docker Desktop (WSL 2 backend) | compose v2.24 or newer | `docker compose version` |
| Python | 3.11 or newer | `py -3.11 --version` |
| Node.js | 20 or newer | `node --version` |
| Ollama | current | `ollama --version` |
| Git | any | `git --version` |

```powershell
ollama pull qwen3-coder:30b      # base model for every agent in the MVP (~19 GB)
ollama create svaga-qwen3-coder:30b -f ollama/Modelfile.qwen3-coder-16k
```

`svaga-qwen3-coder:30b` is the same weights with a 16K context window. Ollama's default window (4096)
is smaller than the builder and repair prompts, and the model's native 256K context does not fit in a
16 GB GPU. Set it for both the agents and the repair service (already in `.env.example`):

```powershell
$env:SVAGA_LLM_MODEL = "svaga-qwen3-coder:30b"
$env:REPAIR_MODEL = "svaga-repair-seed-v2"   # the fine-tuned repair agent (Seed-Coder-8B v2, retrained on SVAGA bugs), see docs/ml/winner.json
```

### If Windows blocks native Python libraries (code integrity / App Control)

Some machines block unsigned native libraries. On the first team machine this blocked `xxhash` and
`ormsgpack` (imported by LangGraph) and `psycopg`'s native library. Symptoms: `ImportError` or
"DLL load failed ... blocked" when importing those packages.

- The CLI with the Docker gate (steps 3 and 4) can work around it, but only with machine-local stand-ins
  for `xxhash` and `ormsgpack`. Do not commit those stand-ins.
- The platform API and worker (step 5), the local gate and the test suite need `psycopg`, so they will
  not run on such a machine natively.
- Recommended: run the Python side inside WSL 2 (Ubuntu), which Docker Desktop already uses. Clone the
  repo there, follow sections 2 to 6 in a Linux shell, and turn on Docker Desktop's WSL integration so
  `docker` works inside WSL. Ollama stays on Windows; with WSL mirrored networking
  (`networkingMode=mirrored` in `%UserProfile%\.wslconfig`) it is reachable at `http://localhost:11434`.

## 2. Python environment

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e "contracts[test]" -e "platform/api[test]" -e orchestrator -e ml/repair_api -e ml
Copy-Item .env.example .env
```

## 3. First Docker gate run, no model needed (do this first)

Uses recorded agent responses, so it tests the Docker gate on its own. The first run downloads
the base images (postgres, python, node, nginx-unprivileged, Playwright, about 3 GB in total).

```powershell
python -m svaga_orch run "Inventory tracker: items with name and quantity; list, add, edit, delete" `
  --fixture inventory --plant-bug --gate docker --out runs\fixture-docker
```

Expected: the gate fails once on `api_tests`, the repair agent patches `routes.py`, the second gate passes,
and `runs\fixture-docker\bundle.zip` is written. Events are in `runs\fixture-docker\events.jsonl`.

## 4. Real model run (the MVP demo path)

```powershell
python -m svaga_orch run "Inventory tracker: items with name and quantity; list, add, edit, delete" `
  --plant-bug --gate docker --out runs\mvp
```

Every agent now calls `qwen3-coder:30b` through Ollama. If an agent's output is malformed it is retried
once with the error; a second failure stops the run with the reason in the last event.

## 4b. Batch runs (reliability, unattended)

One passing run is weak evidence. A batch runs several requests several times each and writes a summary:

```powershell
python -m svaga_orch batch --fullstack-bench 5 --repeats 3 --gate docker --out runs\batch-1
```

- `--fullstack-bench 5` takes the first 5 FullStack-Bench apps tagged Data Management + CRUD Operations
  (no games), fetched over plain HTTP from the Hugging Face rows API. `--fullstack-bench-ids 000003,000022`
  picks exact ones; `--requests file.txt` runs your own list (one request per line).
- Expect roughly 4 to 6 minutes per run with the local 30B model: 5 x 3 is about 1 to 1.5 hours.
- Outputs in `runs\batch-1`: `summary.md` (pass rate per request, repair success by language, first failing
  check, which pre-gate checks fired), `summary.json`, `results.jsonl` (written after every run, so an
  interrupted batch keeps its results) and one folder per run with events, saved answers and snapshots.
- These are SVAGA's own gate results, not FullStack-Bench scores: that benchmark's own frontend, backend and
  database tests are a separate evaluation step (week 3). Many FullStack-Bench apps ask for more than SVAGA's
  scope; the Architect leaves those parts out and says so in its rationale.

## 5. Platform (web UI with the Thinking panel)

Four terminals, each with the venv activated:

```powershell
# 1. Platform database
docker compose -f docker-compose.dev.yml up -d

# 2. Repair service (base model now; the fine-tuned winner in week 3)
cd ml\repair_api; uvicorn repair_service.app:app --port 8100 --env-file ..\..\.env

# 3. Platform API + worker
uvicorn svaga_platform.main:app --port 8000 --env-file .env

# 4. Web app
cd platform\web; npm ci; npm run dev
```

Before step 3, add an admin account and a session secret to `.env` (see `.env.example`):
`SVAGA_ADMIN_EMAIL`, `SVAGA_ADMIN_PASSWORD` and `SVAGA_JWT_SECRET`. Other users create their own accounts on
the sign-in page.

Open http://localhost:3000, sign in, keep the example request, tick "plant a bug", and press Generate and
verify. Run history, cancel, deleting a run and the admin page (usage and model metrics) are in the top bar.
Live preview of a finished app needs `SVAGA_PREVIEW=1` and Docker.

Offline demo without a model: add `SVAGA_LLM_FIXTURE=inventory` to `.env` before step 3. Every event
then shows the model as `scripted-fixture`, so nobody can mistake it for a real model run.

## 6. Run the tests

```powershell
$env:SVAGA_TEST_DATABASE_URL = "postgresql://svaga:svaga@localhost:5432/postgres"
pytest -q contracts/tests platform/api/tests orchestrator/tests ml/repair_api/tests ml/tests
```

The end-to-end pipeline test also needs `SVAGA_GATE_PG_ADMIN_URL` (same URL), Node, and Chrome
(`$env:PW_CHROMIUM_PATH` pointing at chrome.exe, or run `playwright install chromium`).

## 7. Run a generated app by hand

```powershell
Expand-Archive runs\mvp\bundle.zip -DestinationPath C:\temp\app
cd C:\temp\app\inventory-tracker
Copy-Item .env.example .env
docker compose up --build        # then open http://localhost:8080
```

## Troubleshooting

| Symptom | Cause and fix |
| --- | --- |
| `docker was not found on PATH` | Start Docker Desktop, open a new terminal |
| `!reset` error from compose | Docker Desktop too old: update to compose v2.24+ |
| `model call ... failed` | Ollama not running (`ollama serve`) or model not pulled |
| Gate fails on `frontend_build` with type errors | A model output problem: the UI patcher (week 2) handles these; for now check the event detail |
| An agent is "rejected" or a run fails during generation | Read `runs\<run>\llm\`: one JSON file per model call with the prompt, the answer and `finish_reason` (`length` means the answer was cut off) |
| Run stays `queued` in the UI | Platform API started with `SVAGA_START_WORKER=0`, or the worker crashed: check the API log |
