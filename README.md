# SVAGA 5.0

Self-Verifying Agent-Generated Applications. A plain-English request goes in; a deployable
full-stack app (React + FastAPI + Postgres + docker-compose) that passed its own tests comes out.
Every agent step is shown live in the Thinking panel.

This is a fresh start (SVAGA 5.0). It does not reuse code from SVAGA 3.0, 4.0 or App Forge.

## Repo layout

| Folder | What lives there | Owner |
| --- | --- | --- |
| `contracts/` | Shared, versioned schemas: events, app contract, repair API, bundle manifest | All (frozen as v1 after the MVP) |
| `orchestrator/` | LangGraph pipeline: Architect, Test writer, builders, gate, repair, packaging | AK |
| `sandbox/` | Isolation notes and the fresh-machine bundle test | AR |
| `deploy/` | Platform images, compose with Caddy HTTPS | KSS |
| `platform/api/` | Platform FastAPI: accounts, runs, leased job queue, SSE events, admin, preview, bundle download | AR |
| `platform/web/` | Next.js UI: sign-in, submit, run page with Thinking panel, history, admin | AR |
| `ml/` | Databricks notebooks, training, evaluation, repair API service | AR |
| `docs/` | Interfaces, runbooks, ML decisions | All |
| `legacy/` | Earlier versions (Demo 1 and Demo 2), kept with their full commit and pull request history | All |

## Quick start (Windows, for the MVP demo)

See `docs/runbook-windows.md`. Short version:

1. Install Docker Desktop, Python 3.11+, Node 20+, Ollama.
2. `ollama pull qwen3-coder:30b`
3. Create a venv and install the Python packages in editable mode:
   `pip install -e contracts -e orchestrator -e platform/api -e ml/repair_api -e ml`
4. Generate an app from the command line:
   `python -m svaga_orch run "Inventory tracker: items with name and quantity; list, add, edit, delete" --out runs/demo --plant-bug`
5. Or start the platform (`docs/runbook-windows.md`) and use the web UI.

## Build status

The full architecture from the project plan is built and tested: see `docs/build-status.md` for what
was verified where and what still has to run on our machines (data, training, evaluation, deployment).

## Week 1 status

The week 1 MVP from the project plan: one request goes through contract, blind tests, three builders,
the gate, one repair round and packaging into a zip. See `docs/week1-status.md` for what was verified
where.
