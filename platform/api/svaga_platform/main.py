"""Platform API entry point: uvicorn svaga_platform.main:app"""

from __future__ import annotations

import logging
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse

from . import admin, auth, runs
from .db import Database
from .settings import Settings, get_settings
from .worker import PipelineFn, Worker, WorkerPool, default_pipeline

log = logging.getLogger("svaga.api")


def create_app(settings: Settings | None = None, pipeline: PipelineFn | None = None) -> FastAPI:
    settings = settings or get_settings()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db = Database(settings.database_url)
        db.migrate()
        auth.bootstrap_admin(db, settings)
        app.state.db = db
        app.state.settings = settings
        app.state.started = time.time()
        settings.runs_dir.mkdir(parents=True, exist_ok=True)
        pool = WorkerPool(settings.workers, lambda i: Worker(
            db, settings.runs_dir, pipeline or default_pipeline, lease_seconds=settings.lease_seconds,
            run_timeout_seconds=settings.run_timeout_seconds, max_attempts=settings.max_attempts))
        app.state.worker = pool
        app.state.previews = None
        if settings.preview_enabled:
            from .preview import PreviewManager

            app.state.previews = PreviewManager(settings.runs_dir / "_previews", minutes=settings.preview_minutes,
                                                host=settings.preview_host)
        if settings.start_worker:
            pool.start()
        yield
        pool.stop()
        if app.state.previews:
            app.state.previews.stop_all()
        db.close()

    app = FastAPI(
        title="SVAGA platform API", version="0.2.0", lifespan=lifespan,
        description="Submit an app request, follow every agent step live, and download the verified bundle.",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.cors_origins),
        allow_credentials=True,
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["Content-Type", "Authorization"],
    )

    @app.middleware("http")
    async def access_log(request: Request, call_next):
        rid = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
        start = time.time()
        response = await call_next(request)
        response.headers["X-Request-ID"] = rid
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        if request.url.path not in ("/health", "/metrics"):
            log.info("%s %s %s %.0fms rid=%s", request.method, request.url.path, response.status_code,
                     (time.time() - start) * 1000, rid)
        return response

    @app.get("/health", tags=["ops"])
    def health():
        db_ok = False
        try:
            db_ok = app.state.db.ping()
        except Exception:
            log.exception("health: database check failed")
        workers = app.state.worker.alive if settings.start_worker else None
        ok = db_ok and (workers is None or workers > 0)
        return {"status": "ok" if ok else "degraded", "database": db_ok, "workers_alive": workers,
                "uptime_seconds": round(time.time() - app.state.started)}

    @app.get("/metrics", tags=["ops"], response_class=PlainTextResponse)
    def metrics():
        """Prometheus text format: run counts by status, queue depth, workers alive."""
        with app.state.db.pool.connection() as conn:
            rows = conn.execute("SELECT status, count(*) AS n FROM runs GROUP BY status").fetchall()
        lines = ["# HELP svaga_runs Runs by status", "# TYPE svaga_runs gauge"]
        lines += [f'svaga_runs{{status="{r["status"]}"}} {r["n"]}' for r in rows]
        alive = app.state.worker.alive if settings.start_worker else 0
        lines += ["# HELP svaga_workers_alive Worker threads running", "# TYPE svaga_workers_alive gauge",
                  f"svaga_workers_alive {alive}"]
        return "\n".join(lines) + "\n"

    app.include_router(auth.router)
    app.include_router(runs.router)
    app.include_router(admin.router)
    return app


app = create_app()
