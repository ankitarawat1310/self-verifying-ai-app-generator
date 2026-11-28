"""Repair API service: uvicorn repair_service.app:app --port 8100

Environment:
- REPAIR_LLM_BASE_URL: OpenAI-compatible endpoint (default Ollama, http://localhost:11434/v1)
- REPAIR_MODEL: deployed fine-tuned model name (default svaga-repair-seed-v2).
"""

from __future__ import annotations

import os

import httpx
from fastapi import FastAPI, HTTPException

from svaga_contracts import RepairRequest, RepairResponse

from .core import RepairParseError, repair

BASE_URL = os.environ.get("REPAIR_LLM_BASE_URL", "http://localhost:11434/v1").rstrip("/")
MODEL = os.environ.get("REPAIR_MODEL", "svaga-repair-seed-v2")
API_KEY = os.environ.get("REPAIR_LLM_API_KEY", "ollama")

app = FastAPI(title="SVAGA repair API", version="0.1.0")


def ollama_chat(system: str, user: str, model: str = MODEL) -> tuple[str, str, int | None]:
    r = httpx.post(
        f"{BASE_URL}/chat/completions",
        json={
            "model": model,
            "temperature": 0.1,
            "max_tokens": 8192,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        },
        headers={"Authorization": f"Bearer {API_KEY}"},
        timeout=900,
    )
    r.raise_for_status()
    data = r.json()
    return data["choices"][0]["message"]["content"] or "", data.get("model", model), (data.get("usage") or {}).get("total_tokens")


@app.get("/health")
def health():
    return {"status": "ok", "model": MODEL, "base_url": BASE_URL}


def allowed_models() -> list[str]:
    return list(dict.fromkeys(x.strip() for x in os.environ.get("REPAIR_MODELS", MODEL).split(",") if x.strip()))


@app.get("/models")
def models():
    r = httpx.get(f"{BASE_URL}/models", headers={"Authorization": f"Bearer {API_KEY}"}, timeout=10)
    r.raise_for_status()
    installed = {m["id"] for m in r.json()["data"]}
    available = [m for m in allowed_models() if m in installed or m + ":latest" in installed]
    return {"models": available, "default": MODEL}


@app.post("/repair", response_model=RepairResponse)
def repair_endpoint(req: RepairRequest, model: str | None = None) -> RepairResponse:
    selected = model or MODEL
    if selected not in allowed_models():
        raise HTTPException(422, "Repair model is not enabled on this service")
    try:
        resp = repair(req, lambda system, user: ollama_chat(system, user, selected))
    except httpx.HTTPError as e:
        raise HTTPException(502, f"model call failed: {e}") from e
    except RepairParseError as e:
        raise HTTPException(422, str(e)) from e
    bad = resp.check_permitted(req)
    if bad:
        # Reject here as well as in the orchestrator: the service never returns protected-file edits.
        raise HTTPException(422, f"repair touched protected files: {bad}")
    return resp
