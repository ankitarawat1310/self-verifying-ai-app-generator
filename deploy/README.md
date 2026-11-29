# Deploying the SVAGA platform

One Linux GPU VM with Docker runs the platform: Postgres, the API with its workers, the repair API, the web app,
Caddy for HTTPS, and Ollama on the GPU for the local generation model and the fine-tuned repair model. GPT models
are reached over the OpenAI API.

```
cp deploy/.env.example deploy/.env      # set the domain, secrets and the OpenAI key
docker compose -f deploy/docker-compose.yml --env-file deploy/.env up -d --build
```

Then open `https://<SVAGA_DOMAIN>`, sign in with the admin account from `.env`, and submit a request.
`https://<SVAGA_DOMAIN>/api/docs` has the OpenAPI docs; `/api/health` and `/api/metrics` are for monitoring.

## What runs where

| Service | Image | Notes |
| --- | --- | --- |
| caddy | caddy:2 | HTTPS (automatic certificates), `/api/*` to the API, everything else to the web app |
| web | deploy/web.Dockerfile | Next.js, calls `/api` on the same origin, so the session cookie works for SSE and downloads |
| api | deploy/api.Dockerfile | Platform API and workers; runs the gate with Docker |
| repair | deploy/repair.Dockerfile | Repair API; serves the fine-tuned repair model (`REPAIR_MODEL`) through Ollama |
| ollama | ollama/ollama | Model server on the GPU; never published outside the VM |
| postgres | postgres:16 | Platform data only (users, runs, events); generated apps never get its credentials |

## Isolation, honestly

The API container mounts the host's Docker socket so its workers can build and run generated apps. Each app
runs in its own compose project on an internal network with no outbound access and nothing published (the
gate override), as a non-root user. But a process with the Docker socket can control the host's Docker
engine, so the API container itself must be trusted: never run generated code inside it, and keep the VM
for SVAGA only. A stronger setup (a separate gate VM, or rootless Docker) is listed as future work.

## Fresh-machine bundle test

`python sandbox/verify_bundle.py path/to/bundle.zip` checks a downloaded bundle on a clean machine: file hashes
against the manifest, `docker compose up`, the app's health and home page, the bundled tests, and teardown.
