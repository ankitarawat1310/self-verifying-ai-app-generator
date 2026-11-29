"""Run endpoints: submit, list, get, cancel, live events (SSE), bundle download. Every run belongs to the
signed-in user; nobody else, admins included, can read its request, trace or bundle."""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field, field_validator

from . import ratelimit
from .auth import current_user

router = APIRouter(prefix="/runs", tags=["runs"])

FINISHED = {"succeeded", "failed", "blocked", "cancelled", "timed_out"}


class RunCreate(BaseModel):
    request: str = Field(min_length=10, max_length=2000, description="Plain-English description of the app")
    generation_model: str | None = Field(default=None, min_length=1, max_length=200)
    repair_model: str | None = Field(default=None, min_length=1, max_length=200)
    fallback_model: str | None = Field(default=None, min_length=1, max_length=200)
    plant_bug: bool = Field(default=False, description="Demo only: plant a bug so the repair loop runs")
    critic: bool = Field(default=False, description="Tier 2: an LLM reviews the passing code (advice only)")

    @field_validator("request")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = v.strip()
        if len(v) < 10:
            raise ValueError("describe the app in at least 10 characters")
        return v


class RunOut(BaseModel):
    id: uuid.UUID
    request: str
    status: str
    contract_sha256: str | None = None
    build_hash: str | None = None
    error: str | None = None
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    attempts: int = 0
    repair_rounds: int | None = None
    cancel_requested: bool = False
    has_bundle: bool = False
    generation_model: str | None = None
    repair_model: str | None = None
    fallback_model: str | None = None


def _db(request: Request):
    return request.app.state.db


def _row_to_out(row: dict) -> RunOut:
    return RunOut(**{k: row.get(k) for k in RunOut.model_fields if k not in {"has_bundle", "generation_model", "repair_model", "fallback_model"}},
                  generation_model=(row.get("options") or {}).get("generation_model"),
                  repair_model=(row.get("options") or {}).get("repair_model"),
                  fallback_model=(row.get("options") or {}).get("fallback_model"),
                  has_bundle=bool(row.get("bundle_path")) and row.get("status") == "succeeded")


def _get_run(request: Request, run_id: uuid.UUID, user: dict) -> dict:
    with _db(request).pool.connection() as conn:
        row = conn.execute("SELECT * FROM runs WHERE id = %s AND user_id = %s", (run_id, user["id"])).fetchone()
    if not row:
        raise HTTPException(404, "Run not found")
    return row


def _repair_catalog():
    repair_default = os.environ.get("REPAIR_MODEL", "svaga-repair-seed-v2")
    repair_models = []
    repair_error = None
    try:
        response = httpx.get(os.environ.get("SVAGA_REPAIR_URL", "http://localhost:8100").rstrip("/") + "/models", timeout=15)
        response.raise_for_status()
        repair_models = response.json()["models"]
        repair_default = response.json()["default"]
    except (httpx.HTTPError, ValueError, KeyError):
        repair_error = "Cannot load enabled Python repair models. Check the repair service."
    return repair_default, repair_models, repair_error


def _server_models(base: str) -> list[str]:
    """Chat models one OpenAI-compatible server offers. Ollama also lists embedding-only models; those are dropped."""
    from svaga_orch.llm import provider_api_key

    r = httpx.get(f"{base}/models", headers={"Authorization": "Bearer " + provider_api_key(base)}, timeout=10)
    r.raise_for_status()
    models = sorted({m["id"] for m in r.json()["data"]})
    if base.endswith(":11434/v1"):
        completion_models = []
        with httpx.Client(timeout=10) as client:
            for name in models:
                info = client.post(base[:-3] + "/api/show", json={"model": name})
                info.raise_for_status()
                if "completion" in info.json().get("capabilities", []):
                    completion_models.append(name)
        models = completion_models
    return models


def _listed(name: str, models: list[str]) -> str | None:
    return name if name in models else (name + ":latest" if name + ":latest" in models else None)


def _generation_catalog():
    """Models from SVAGA_LLM_BASE_URL, plus the planner model and a hybrid option when SVAGA_PLANNER_MODEL is set.
    One server failing (a rejected OpenAI key, Ollama not running) still leaves the other server's models."""
    from svaga_orch.llm import LLMError, explain_http_error, hybrid_name, main_base_url, planner_settings

    main = main_base_url()
    default = os.environ.get("SVAGA_LLM_MODEL", "qwen3-coder:30b")
    planner = planner_settings()
    servers = [main] + ([planner[1]] if planner and planner[1] != main else [])
    listed: dict[str, list[str]] = {}
    errors = []
    for base in servers:
        try:
            listed[base] = _server_models(base)
        except LLMError as e:
            listed[base] = []
            errors.append(str(e))
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
            listed[base] = []
            errors.append(explain_http_error(base, e) if isinstance(e, httpx.HTTPError) else f"{base} sent an unexpected model list.")
    models = list(listed[main])
    if planner and planner[1] != main and planner[0] in listed[planner[1]]:
        models.append(planner[0])  # only the planner model from the second server, not its whole list
    enabled = os.environ.get("SVAGA_ENABLED_GENERATION_MODELS", "")
    if enabled:
        allowed = {name.strip() for name in enabled.split(",") if name.strip()}
        models = [name for name in models if name in allowed]
    labels = {}
    if planner:
        builder = _listed(default, listed[main])
        if builder and planner[0] in listed[planner[1]]:
            hybrid = hybrid_name(planner[0], builder)
            models.insert(0, hybrid)
            labels[hybrid] = f"Hybrid: {planner[0]} plans and judges, {builder} builds"
            default = hybrid
        elif not errors:
            errors.append(f"Hybrid needs {planner[0]} at {planner[1]} and {default} at {main}; one of them is not listed.")
    if not models:
        raise HTTPException(503, " ".join(errors) or "No generation models left. Check SVAGA_LLM_MODEL and SVAGA_ENABLED_GENERATION_MODELS.")
    return default, models, labels, " ".join(errors) or None


def _load_model_catalog() -> dict:
    with ThreadPoolExecutor(max_workers=2) as pool:
        repair = pool.submit(_repair_catalog)
        default, models, labels, generation_error = _generation_catalog()
        repair_default, repair_models, repair_error = repair.result()
    repair_names = {name for m in [*repair_models, repair_default] for name in (m, m + ":latest")}
    models = [m for m in models if m not in repair_names]
    return {"models": models, "default": default, "labels": labels, "generation_error": generation_error,
            "repair_models": repair_models, "repair_default": repair_default, "repair_error": repair_error}


_catalog_lock = threading.Lock()
_catalog_cache = None


def model_catalog() -> dict:
    global _catalog_cache
    names = ("SVAGA_LLM_MODEL", "SVAGA_LLM_BASE_URL", "SVAGA_ENABLED_GENERATION_MODELS",
             "SVAGA_PLANNER_MODEL", "SVAGA_PLANNER_BASE_URL",
             "REPAIR_MODEL", "SVAGA_REPAIR_URL", "OPENAI_API_KEY", "SVAGA_LLM_API_KEY")
    key = tuple(os.environ.get(n, "") for n in names)
    with _catalog_lock:
        if _catalog_cache and _catalog_cache[0] == key and time.monotonic() < _catalog_cache[1]:
            return _catalog_cache[2]
        value = _load_model_catalog()
        ttl = 5 if value.get("repair_error") or value.get("generation_error") else 60
        _catalog_cache = (key, time.monotonic() + ttl, value)
        return value


@router.get("/models")
def list_models(user: dict = Depends(current_user)):
    return model_catalog()


@router.post("", response_model=RunOut, status_code=201)
def create_run(body: RunCreate, request: Request, user: dict = Depends(current_user)) -> RunOut:
    selected = body.generation_model or os.environ.get("SVAGA_LLM_MODEL", "qwen3-coder:30b")
    repair_selected = body.repair_model or os.environ.get("REPAIR_MODEL", "svaga-repair-seed-v2")
    from svaga_orch.llm import parse_hybrid

    hybrid = parse_hybrid(selected)
    # A hybrid run repairs TypeScript with its builder model, as in the command-line hybrid batches.
    fallback_requested = body.fallback_model if body.fallback_model != selected or not hybrid else None
    fallback_selected = fallback_requested or (hybrid[1] if hybrid else selected)
    if body.generation_model or body.repair_model or body.fallback_model:
        catalog = model_catalog()
        if selected not in catalog["models"]:
            raise HTTPException(422, "Selected generation model is not available.")
        if fallback_requested and (fallback_selected not in catalog["models"] or parse_hybrid(fallback_selected)):
            raise HTTPException(422, "Selected fallback model is not available.")
        if body.repair_model and repair_selected not in catalog.get("repair_models", []):
            raise HTTPException(422, "Selected Python repair model is not available.")
    ratelimit.check_run_submission(_db(request), user["id"], request.app.state.settings)
    run_id = uuid.uuid4()
    with _db(request).pool.connection() as conn:
        row = conn.execute(
            "INSERT INTO runs (id, user_id, request, options) VALUES (%s, %s, %s, %s) RETURNING *",
            (run_id, user["id"], body.request, json.dumps({"plant_bug": body.plant_bug, "critic": body.critic, "generation_model": selected, "repair_model": repair_selected, "fallback_model": fallback_selected})),
        ).fetchone()
    return _row_to_out(row)


@router.get("", response_model=list[RunOut])
def list_runs(request: Request, limit: int = 50, user: dict = Depends(current_user)) -> list[RunOut]:
    with _db(request).pool.connection() as conn:
        rows = conn.execute(
            "SELECT * FROM runs WHERE user_id = %s ORDER BY created_at DESC LIMIT %s", (user["id"], max(1, min(limit, 200)))
        ).fetchall()
    return [_row_to_out(r) for r in rows]


@router.get("/{run_id}", response_model=RunOut)
def get_run(run_id: uuid.UUID, request: Request, user: dict = Depends(current_user)) -> RunOut:
    return _row_to_out(_get_run(request, run_id, user))


@router.post("/{run_id}/cancel", response_model=RunOut)
def cancel_run(run_id: uuid.UUID, request: Request, user: dict = Depends(current_user)) -> RunOut:
    """A queued run is cancelled at once; a running run stops at its next step."""
    row = _get_run(request, run_id, user)
    if row["status"] in FINISHED:
        raise HTTPException(409, f"Run already finished ({row['status']})")
    with _db(request).pool.connection() as conn:
        row = conn.execute(
            """UPDATE runs SET cancel_requested = true,
                   status = CASE WHEN status = 'queued' THEN 'cancelled' ELSE status END,
                   finished_at = CASE WHEN status = 'queued' THEN now() ELSE finished_at END,
                   error = CASE WHEN status = 'queued' THEN 'Cancelled by the user' ELSE error END
               WHERE id = %s RETURNING *""", (run_id,)).fetchone()
    return _row_to_out(row)


@router.delete("/{run_id}", status_code=204)
def delete_run(run_id: uuid.UUID, request: Request, user: dict = Depends(current_user)):
    """Delete a finished run, its trace and its bundle (plan DMP: a user can delete their runs and bundles)."""
    row = _get_run(request, run_id, user)
    if row["status"] not in FINISHED:
        raise HTTPException(409, "Cancel the run before deleting it")
    import shutil

    run_dir = request.app.state.settings.runs_dir / str(run_id)
    if run_dir.is_dir() and request.app.state.settings.runs_dir in run_dir.resolve().parents:
        shutil.rmtree(run_dir, ignore_errors=True)
    with _db(request).pool.connection() as conn:
        conn.execute("DELETE FROM runs WHERE id = %s", (run_id,))
    from fastapi import Response

    return Response(status_code=204)


@router.get("/{run_id}/events")
async def stream_events(run_id: uuid.UUID, request: Request, after: int = -1, user: dict = Depends(current_user)):
    """Server-sent events. Each message is one trace event (schema contracts/schemas/event.v1.json).
    Reconnect with ?after=<last seq> to resume. The stream closes after the run finishes."""
    _get_run(request, run_id, user)
    db = _db(request)

    def fetch(last: int):
        with db.pool.connection() as conn:
            events = conn.execute(
                "SELECT seq, payload FROM events WHERE run_id = %s AND seq > %s ORDER BY seq", (run_id, last)
            ).fetchall()
            status = conn.execute("SELECT status FROM runs WHERE id = %s", (run_id,)).fetchone()["status"]
        return events, status

    async def gen():
        last = after
        idle = 0.0
        while True:
            if await request.is_disconnected():
                return
            events, status = await asyncio.to_thread(fetch, last)
            for e in events:
                last = e["seq"]
                payload = e["payload"] if isinstance(e["payload"], str) else json.dumps(e["payload"])
                yield f"id: {last}\nevent: trace\ndata: {payload}\n\n"
            if status in FINISHED and not events:
                yield f"event: end\ndata: {json.dumps({'status': status})}\n\n"
                return
            idle = 0.0 if events else idle + 0.5
            if idle >= 15:
                yield ": keep-alive\n\n"
                idle = 0.0
            await asyncio.sleep(0.5)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/{run_id}/bundle")
def download_bundle(run_id: uuid.UUID, request: Request, user: dict = Depends(current_user)):
    row = _get_run(request, run_id, user)
    if row["status"] != "succeeded" or not row["bundle_path"]:
        raise HTTPException(409, "No bundle: only runs that passed the gate produce one")
    path = Path(row["bundle_path"])
    runs_dir = request.app.state.settings.runs_dir
    if not path.is_file() or runs_dir not in path.resolve().parents:
        raise HTTPException(404, "Bundle file missing")
    return FileResponse(path, media_type="application/zip", filename=f"svaga-{str(run_id)[:8]}.zip")


# ---- live preview ---------------------------------------------------------------------------------

class PreviewOut(BaseModel):
    status: str
    url: str | None = None
    expires_in_seconds: int | None = None
    error: str | None = None


def _preview_out(p) -> PreviewOut:
    import time

    if p is None:
        return PreviewOut(status="none")
    return PreviewOut(status=p.status, url=p.url if p.status == "running" else None,
                      expires_in_seconds=max(0, int(p.expires_at - time.time())) if p.status == "running" else None,
                      error=p.error)


def _previews(request: Request):
    mgr = getattr(request.app.state, "previews", None)
    if mgr is None:
        raise HTTPException(503, "Live preview is turned off on this server (SVAGA_PREVIEW=1 turns it on)")
    return mgr


@router.post("/{run_id}/preview", response_model=PreviewOut, status_code=202)
def start_preview(run_id: uuid.UUID, request: Request, user: dict = Depends(current_user)) -> PreviewOut:
    row = _get_run(request, run_id, user)
    if row["status"] != "succeeded" or not row["bundle_path"]:
        raise HTTPException(409, "Only a run that passed the gate can be previewed")
    try:
        return _preview_out(_previews(request).start(str(run_id), Path(row["bundle_path"])))
    except RuntimeError as e:
        raise HTTPException(429, str(e)) from e


@router.get("/{run_id}/preview", response_model=PreviewOut)
def get_preview(run_id: uuid.UUID, request: Request, user: dict = Depends(current_user)) -> PreviewOut:
    _get_run(request, run_id, user)
    return _preview_out(_previews(request).get(str(run_id)))


@router.delete("/{run_id}/preview", response_model=PreviewOut)
def stop_preview(run_id: uuid.UUID, request: Request, user: dict = Depends(current_user)) -> PreviewOut:
    _get_run(request, run_id, user)
    return _preview_out(_previews(request).stop(str(run_id)))
