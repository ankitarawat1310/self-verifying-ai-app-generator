"""Event emitter: numbers events, validates them against the v1 schema and sends them to sinks."""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from svaga_contracts import Event

Sink = Callable[[Event], None]


class Emitter:
    def __init__(self, run_id: str, sinks: list[Sink] | None = None):
        self.run_id = run_id
        self.sinks = list(sinks or [])
        self.events: list[Event] = []
        self._seq = 0
        self._lock = threading.Lock()
        self.contract_sha256: str | None = None

    def emit(
        self,
        stage: str,
        agent: str,
        status: str,
        message: str,
        *,
        attempt: int = 1,
        model: str | None = None,
        artifact_hash: str | None = None,
        tokens: int | None = None,
        rationale: str | None = None,
        detail: dict[str, Any] | None = None,
    ) -> Event:
        with self._lock:
            detail = dict(detail or {})
            if self.contract_sha256 and "contract_sha256" not in detail:
                detail["contract_sha256"] = self.contract_sha256
            event = Event(
                run_id=self.run_id,
                seq=self._seq,
                stage=stage,
                agent=agent,
                status=status,
                attempt=attempt,
                model=model,
                artifact_hash=artifact_hash,
                tokens=tokens,
                message=message[:500],
                rationale=(rationale or None) and rationale[:2000],
                detail=detail,
            )
            self._seq += 1
            self.events.append(event)
        for sink in self.sinks:
            sink(event)
        return event


def jsonl_sink(path: Path) -> Sink:
    path.parent.mkdir(parents=True, exist_ok=True)

    def write(event: Event) -> None:
        with path.open("a", encoding="utf-8") as f:
            f.write(event.model_dump_json() + "\n")

    return write


def print_sink(event: Event) -> None:
    line = f"[{event.seq:03d}] {event.stage:<16} {event.agent:<15} {event.status:<9} {event.message}"
    print(line, flush=True)
    if event.rationale:
        print(f"      why: {event.rationale}", flush=True)
