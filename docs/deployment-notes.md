# SVAGA deployment: notes and restart checklist

Owner: Kapil Reddy Sanikommu (KSS). Written 30 Nov 2026.

## 1. What is deployed

| Part | Where | Notes |
| --- | --- | --- |
| Platform (API, workers, repair API, web, Postgres, Caddy) | DigitalOcean VM `<VM-IP>`, Docker Compose, code in `/root/svaga` | Public URL: `https://<VM-IP-dashed>.sslip.io` (sslip.io wildcard DNS + Caddy / Let's Encrypt, no domain purchased) |
| Models | RunPod GPU pod, Ollama | `svaga-qwen3-coder:30b` (generation), `svaga-repair-seed-v2` (fine-tuned Seed-Coder-8B, Q8_0 GGUF) |
| Model files | Pod folder `/workspace` | `/workspace/ollama` (models), `/workspace/seed/` (Modelfile + GGUF), `/workspace/Modelfile.qwen`, `/workspace/ollama.log` |
| Data pipeline | Databricks Free Edition | Notebooks `ml/databricks/01..05`; reproduces the frozen gold dataset exactly |

How the VM reaches the models: `SVAGA_LLM_BASE_URL` in `/root/svaga/deploy/.env` (Ollama's OpenAI-compatible `/v1` endpoint). The repair service uses the same URL by default.

## 2. Settings in `/root/svaga/deploy/.env` (values without secrets)

```
SVAGA_DOMAIN=<VM-IP-dashed>.sslip.io
SVAGA_ALLOW_SIGNUP=0
SVAGA_LLM_BASE_URL=http://<pod-ip>:<pod-port>/v1     # changes whenever the pod restarts
SVAGA_LLM_MODEL=svaga-qwen3-coder:30b
REPAIR_MODEL=svaga-repair-seed-v2
SVAGA_PREVIEW=0
# also set: POSTGRES_PASSWORD, SVAGA_JWT_SECRET, SVAGA_ADMIN_EMAIL, SVAGA_ADMIN_PASSWORD (secrets, not recorded here)
```

## 3. Deviations from the delivered code (tell the team)

- `platform/web/app/runs/page.tsx` and `platform/web/app/runs/[id]/page.tsx` were missing from the code zip (never committed to git). Replacement pages were written from the existing components and API client; the web app builds with them. Replace them with the team's originals if they exist.
- `ml/databricks/01_bronze_load.py` needed three changes to run on Databricks serverless: pinned dataset revision, direct parquet download (`hf_hub_download` + pyarrow) instead of `datasets`, and chunked Spark writes.

## 4. Verified results (30 Nov 2026)

- Pipeline: gold manifest sha256 `078d45d0...386db`; train/val/test hashes match the frozen values.
- Run 1 (Inventory tracker, planted bug): contract check failed 3/11, triage "app defect", `svaga-repair-seed-v2` patched `routes.py`, full gate passed, 35-file bundle, 1 repair round, about 4m18s.
- Run 2 (normal, no planted bug): all checks passed at the first gate, 2m26s start to finish.
- Run 3 (normal): the browser (UI smoke) test failed, the failure judge ruled the test wrong (not the app), the test writer corrected it, the gate passed.
- Run 4 (planted bug): same repair path as run 1, passed.
- Downloaded bundle run on a laptop with `docker compose up --build`: add, edit, delete, validation (negative quantity rejected), data persists.

## 5. Restart checklist (demo day, about 10-15 minutes)

Do this at least a day before, not on the morning.

1. **Start the pod.** RunPod, Pods, Start. If it says no GPU is available, wait and retry, or pick another GPU. Do not click Terminate at any time: it deletes `/workspace` (the models).
2. **Open the pod terminal** (Connect, web terminal) and reinstall Ollama if the command is missing (the pod's system disk is erased on stop):
   ```
   which ollama || (curl -fsSL https://ollama.com/install.sh | sh)
   ```
3. **Start Ollama with the models on the persistent disk**, listening on all addresses:
   ```
   export OLLAMA_MODELS=/workspace/ollama
   export OLLAMA_HOST=0.0.0.0:11434
   nohup ollama serve > /workspace/ollama.log 2>&1 &
   sleep 5
   ollama list
   ```
   `ollama list` must show `svaga-qwen3-coder:30b` and `svaga-repair-seed-v2`. If one is missing, recreate it:
   ```
   ollama create svaga-qwen3-coder:30b -f /workspace/Modelfile.qwen
   cd /workspace/seed && ollama create svaga-repair-seed-v2 -f Modelfile
   ```
   (If you started Ollama differently the first time, use the same command as then.)
4. **Find the new public address.** In RunPod, Pod, Connect, Direct TCP Ports: the one that maps to port 11434, shown as `IP:PORT`.
5. **Test it from your laptop** (PowerShell): `curl http://IP:PORT/v1/models` should list both models.
6. **Update the VM.** SSH in (`ssh root@<VM-IP>`), then:
   ```
   cd /root/svaga
   sed -i 's|^SVAGA_LLM_BASE_URL=.*|SVAGA_LLM_BASE_URL=http://IP:PORT/v1|' deploy/.env
   docker compose -f deploy/docker-compose.yml --env-file deploy/.env up -d api repair
   ```
   Replace `IP:PORT` with the new address.
7. **Check in the browser:** sign in, open New run: both model lists must fill (no red message). Run one Inventory tracker with "Demo: plant a bug" (about 4 minutes).
8. **After the demo:** stop the pod (Stop, never Terminate).

## 6. Cost and shutdown

- GPU pod: about $2.21 per hour while running. Stop it when not in use.
- VM: small hourly charge, billed even when powered off until the droplet is destroyed.
- Keep the downloaded app bundle and the screen recording as a backup if the live demo fails.
