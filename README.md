# SVAGA 5.0

Self-Verifying Agent-Generated Applications. A plain-English request goes in; a deployable
full-stack app (React + FastAPI + Postgres + docker-compose) that passed its own tests comes out.
Every agent step is shown live in the Thinking panel.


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




