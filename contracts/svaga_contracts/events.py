"""Trace events. Every agent step emits one or more of these; the Thinking panel renders them."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

STAGES = (
    "queued",
    "architect",
    "test_writer",
    "db_builder",
    "backend_builder",
    "frontend_builder",
    "gate",
    "triage",
    "repair",
    "critic",
    "package",
    "done",
)
Stage = Literal[
    "queued",
    "architect",
    "test_writer",
    "db_builder",
    "backend_builder",
    "frontend_builder",
    "gate",
    "triage",
    "repair",
    "critic",
    "package",
    "done",
]

AGENTS = (
    "system",
    "architect",
    "test_writer",
    "database_agent",
    "backend_agent",
    "frontend_agent",
    "verifier",
    "repair_agent",
    "fault_localizer",
    "critic",
    "packager",
)

EventStatus = Literal["started", "progress", "succeeded", "failed", "blocked"]


def _now() -> datetime:
    return datetime.now(UTC)


class Event(BaseModel):
    """One step in a run, as shown in the Thinking panel.

    Required fields follow the project plan: run ID, stage, agent, status, timestamp, attempt,
    model and revision, artifact hash, token count and a short message.
    """

    schema_version: Literal["1"] = "1"
    run_id: str
    seq: int = Field(ge=0, description="Order of the event inside the run, assigned by the emitter")
    stage: Stage
    agent: str
    status: EventStatus
    ts: datetime = Field(default_factory=_now)
    attempt: int = Field(default=1, ge=1)
    model: str | None = Field(default=None, description="Model name and revision, e.g. qwen3-coder:30b")
    artifact_hash: str | None = Field(default=None, description="sha256 of the artifact this step produced")
    tokens: int | None = Field(default=None, ge=0)
    message: str = Field(max_length=500)
    rationale: str | None = Field(default=None, max_length=2000, description="Why the agent decided what it did")
    detail: dict[str, Any] = Field(default_factory=dict, description="Tool output, changed files, diffs, checks")
