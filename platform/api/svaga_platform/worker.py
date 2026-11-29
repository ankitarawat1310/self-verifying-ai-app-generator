"""Background workers: claim queued runs from Postgres and run the pipeline.

Queue rules (plan, platform rules):
- Claiming uses FOR UPDATE SKIP LOCKED, so any number of workers (threads or processes) can share the queue.
- A claimed run holds a lease that its worker renews while it runs. If the platform stops, the lease runs out
  and the run is put back in the queue (up to SVAGA_MAX_ATTEMPTS), so jobs survive a restart.
- Cancel: a queued run is cancelled at once; a running one stops at its next trace event.
- Timeout: each run has a deadline (SVAGA_RUN_TIMEOUT_SECONDS); a run past it stops at its next trace event.
  A long model call or gate step finishes before the stop takes effect.
"""

from __future__ import annotations

import json
import logging
import os
import socket
import threading
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from svaga_contracts import Event

from .db import Database

log = logging.getLogger("svaga.worker")


@dataclass
class JobOutcome:
    status: str  # succeeded | blocked | failed
    bundle_path: str | None = None
    build_hash: str | None = None
    contract_sha256: str | None = None
    error: str | None = None
    repair_rounds: int | None = None


# pipeline(run_id, request, options, run_dir, sink) -> JobOutcome
PipelineFn = Callable[[str, str, dict, Path, Callable[[Event], None]], JobOutcome]

CLAIM_SQL = """
UPDATE runs SET status = 'running', started_at = COALESCE(started_at, now()), worker_id = %(worker)s,
    lease_until = now() + make_interval(secs => %(lease)s), attempts = attempts + 1,
    deadline = COALESCE(deadline, now() + make_interval(secs => %(timeout)s))
WHERE id = (
    SELECT id FROM runs WHERE status = 'queued' ORDER BY created_at FOR UPDATE SKIP LOCKED LIMIT 1
)
RETURNING id, request, options, attempts, deadline
"""

RENEW_SQL = """
UPDATE runs SET lease_until = now() + make_interval(secs => %(lease)s)
WHERE id = %(id)s AND worker_id = %(worker)s AND status = 'running'
RETURNING cancel_requested, deadline < now() AS timed_out
"""


class RunStopped(RuntimeError):
    """Raised from the event sink to stop a cancelled or timed-out run at its next step."""

    def __init__(self, status: str, message: str):
        super().__init__(message)
        self.status = status


def recover_expired(db: Database, max_attempts: int) -> int:
    """Runs whose worker stopped (lease expired): requeue them, or fail them after max_attempts.
    Returns how many were recovered. Safe to call from every worker."""
    with db.pool.connection() as conn:
        requeued = conn.execute(
            """UPDATE runs SET status = 'queued', worker_id = NULL, lease_until = NULL
               WHERE status = 'running' AND lease_until < now() AND attempts < %s RETURNING id""",
            (max_attempts,)).fetchall()
        for r in requeued:  # the run starts over, so its old trace is replaced by the new attempt's
            conn.execute("DELETE FROM events WHERE run_id = %s", (r["id"],))
        failed = conn.execute(
            """UPDATE runs SET status = 'failed', finished_at = now(),
                   error = 'The worker stopped during this run ' || attempts || ' times; giving up.'
               WHERE status = 'running' AND lease_until < now() AND attempts >= %s RETURNING id""",
            (max_attempts,)).fetchall()
    if requeued or failed:
        log.warning("recovered runs: %d requeued, %d failed", len(requeued), len(failed))
    return len(requeued) + len(failed)


def default_pipeline(run_id: str, request: str, options: dict, run_dir: Path, sink) -> JobOutcome:
    """Real pipeline from the orchestrator, configured by environment variables (see .env.example)."""
    import os

    from svaga_orch.emitter import Emitter, jsonl_sink
    from svaga_orch.gate import default_runner
    from svaga_orch.llm import RecordingLLM, llm_for_model
    from svaga_orch.pipeline import Deps, Options, run_pipeline
    from svaga_orch.repair_client import HttpRepairClient, InProcessRepairClient

    if os.environ.get("SVAGA_LLM_FIXTURE") == "inventory":
        # Offline demo and UI testing only: recorded responses, shown as model "scripted-fixture" in every event.
        from svaga_orch.fixtures.inventory import RESPONSES
        from svaga_orch.llm import ScriptedLLM

        llm = ScriptedLLM(RESPONSES)
    else:
        llm = llm_for_model(options.get("generation_model"))  # a "hybrid:" name splits agents across two models
    llm = RecordingLLM(llm, run_dir / "llm")  # every prompt and answer, for debugging
    fallback_llm = llm
    if options.get("fallback_model") and os.environ.get("SVAGA_LLM_FIXTURE") != "inventory":
        fallback_llm = RecordingLLM(llm_for_model(options["fallback_model"]), run_dir / "fallback_llm")
    base_repair = InProcessRepairClient(fallback_llm)  # base model: TypeScript repairs, and Python when no repair API is set
    repair = HttpRepairClient(model=options.get("repair_model")) if os.environ.get("SVAGA_REPAIR_URL") else base_repair
    em = Emitter(run_id, [sink, jsonl_sink(run_dir / "events.jsonl")])
    critic = bool(options.get("critic")) or os.environ.get("SVAGA_CRITIC") == "1"
    deps = Deps(llm=llm, emitter=em, gate_runner=default_runner(), repair_client=repair, ui_repair_client=base_repair,
                options=Options(plant_bug=bool(options.get("plant_bug")), critic=critic))
    r = run_pipeline(request, run_dir, deps)
    return JobOutcome(status=r.status, bundle_path=str(r.bundle_path) if r.bundle_path else None,
                      build_hash=r.build_hash, contract_sha256=r.contract_sha256, error=r.error,
                      repair_rounds=r.repair_rounds)


class Worker:
    def __init__(self, db: Database, runs_dir: Path, pipeline: PipelineFn, poll_seconds: float = 1.0,
                 *, lease_seconds: int = 60, run_timeout_seconds: int = 3600, max_attempts: int = 2,
                 worker_id: str | None = None):
        self.db = db
        self.runs_dir = runs_dir
        self.pipeline = pipeline
        self.poll_seconds = poll_seconds
        self.lease_seconds = lease_seconds
        self.run_timeout_seconds = run_timeout_seconds
        self.max_attempts = max_attempts
        self.worker_id = worker_id or f"{socket.gethostname()}-{os.getpid()}-{id(self) % 10000}"
        self.current_run: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def alive(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def start(self) -> None:
        recover_expired(self.db, self.max_attempts)
        self._thread = threading.Thread(target=self._loop, name=f"svaga-worker-{self.worker_id}", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                recover_expired(self.db, self.max_attempts)
                if not self.run_once():
                    self._stop.wait(self.poll_seconds)
            except Exception:  # keep the worker alive; the failure is recorded on the run
                log.exception("worker loop error")
                self._stop.wait(self.poll_seconds)

    # The heartbeat renews the lease and reads cancel / deadline flags; the sink acts on them.
    def _heartbeat(self, run_id: str, flags: dict, done: threading.Event) -> None:
        while not done.wait(max(1.0, self.lease_seconds / 3)):
            self._renew(run_id, flags)

    def _renew(self, run_id: str, flags: dict) -> None:
        try:
            with self.db.pool.connection() as conn:
                row = conn.execute(RENEW_SQL, {"lease": self.lease_seconds, "id": run_id,
                                               "worker": self.worker_id}).fetchone()
        except Exception:
            log.exception("lease renewal failed for %s", run_id)
            return
        if row is None:
            flags["lost"] = True
        else:
            flags["cancel"] = flags.get("cancel") or row["cancel_requested"]
            flags["timeout"] = flags.get("timeout") or bool(row["timed_out"])

    def _sink(self, run_id: str, flags: dict | None = None, deadline: datetime | None = None):
        flags = flags if flags is not None else {}

        def write(event: Event) -> None:
            if deadline is not None and datetime.now(UTC) > deadline:
                flags["timeout"] = True
            if flags.get("cancel"):
                raise RunStopped("cancelled", "Cancelled by the user")
            if flags.get("timeout"):
                raise RunStopped("timed_out", f"Stopped: the run took longer than {self.run_timeout_seconds} s")
            with self.db.pool.connection() as conn:
                conn.execute(
                    "INSERT INTO events (run_id, seq, payload) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                    (run_id, event.seq, event.model_dump_json()),
                )
                sha = event.detail.get("contract_sha256")
                if sha:
                    conn.execute("UPDATE runs SET contract_sha256 = %s WHERE id = %s AND contract_sha256 IS NULL",
                                 (sha, run_id))

        return write

    def run_once(self) -> bool:
        """Claim and run one job. Returns False when the queue is empty."""
        with self.db.pool.connection() as conn:
            row = conn.execute(CLAIM_SQL, {"worker": self.worker_id, "lease": self.lease_seconds,
                                           "timeout": self.run_timeout_seconds}).fetchone()
        if not row:
            return False
        run_id = str(row["id"])
        self.current_run = run_id
        options = row["options"] if isinstance(row["options"], dict) else json.loads(row["options"] or "{}")
        run_dir = self.runs_dir / run_id
        flags: dict = {}
        done = threading.Event()
        beat = threading.Thread(target=self._heartbeat, args=(run_id, flags, done), daemon=True)
        beat.start()
        try:
            self._renew(run_id, flags)  # pick up a cancel that arrived between claim and start
            out = self.pipeline(run_id, row["request"], options, run_dir, self._sink(run_id, flags, row["deadline"]))
        except RunStopped as e:
            out = JobOutcome(status=e.status, error=str(e))
        except Exception as e:
            out = JobOutcome(status="failed", error=f"{type(e).__name__}: {e}\n{traceback.format_exc()[-1500:]}")
        finally:
            done.set()
            self.current_run = None
        if flags.get("cancel"):
            out = JobOutcome(status="cancelled", error="Cancelled by the user")
        elif flags.get("timeout") and out.status not in ("succeeded",):
            out = JobOutcome(status="timed_out", error=f"Stopped: longer than {self.run_timeout_seconds} s")
        if flags.get("lost"):
            log.warning("run %s: lease was taken over; not writing a result", run_id)
            return True
        with self.db.pool.connection() as conn:
            conn.execute(
                """UPDATE runs SET status = %s, bundle_path = %s, build_hash = %s,
                       contract_sha256 = COALESCE(%s, contract_sha256), error = %s, repair_rounds = %s,
                       finished_at = now(), lease_until = NULL
                   WHERE id = %s""",
                (out.status, out.bundle_path, out.build_hash, out.contract_sha256, out.error, out.repair_rounds,
                 run_id),
            )
        return True


class WorkerPool:
    """N workers in this process (SVAGA_WORKERS). More processes can run their own pools on the same queue."""

    def __init__(self, n: int, factory: Callable[[int], Worker]):
        self.workers = [factory(i) for i in range(max(1, n))]

    def start(self) -> None:
        for w in self.workers:
            w.start()

    def stop(self) -> None:
        for w in self.workers:
            w.stop()

    def run_once(self) -> bool:
        return self.workers[0].run_once()

    @property
    def alive(self) -> int:
        return sum(w.alive for w in self.workers)
