"""Clients for the repair API. The orchestrator only depends on RepairRequest/RepairResponse,
so the base model (MVP) and the fine-tuned winner (week 3) are swapped by configuration."""

from __future__ import annotations

import os
from typing import Protocol

import httpx

from svaga_contracts import RepairRequest, RepairResponse

from .llm import LLM


class RepairClient(Protocol):
    def repair(self, req: RepairRequest) -> RepairResponse: ...


class RepairError(RuntimeError):
    pass


class HttpRepairClient:
    def __init__(self, url: str | None = None, timeout: float = 900, model: str | None = None):
        self.url = (url or os.environ.get("SVAGA_REPAIR_URL", "http://localhost:8100")).rstrip("/")
        self.timeout = timeout
        self.model = model

    def repair(self, req: RepairRequest) -> RepairResponse:
        try:
            r = httpx.post(f"{self.url}/repair", json=req.model_dump(mode="json"), params={"model": self.model} if self.model else None, timeout=self.timeout)
        except httpx.HTTPError as e:
            raise RepairError(f"repair API unreachable at {self.url}: {e}") from e
        if r.status_code != 200:
            raise RepairError(f"repair API returned {r.status_code}: {r.text[:500]}")
        return RepairResponse.model_validate(r.json())


class InProcessRepairClient:
    """Runs the repair service's prompt logic in this process with the given LLM (tests, CLI without a service)."""

    def __init__(self, llm: LLM):
        self.llm = llm
        self.model = getattr(llm, "model", None)

    def repair(self, req: RepairRequest) -> RepairResponse:
        try:
            from repair_service.core import RepairParseError, repair
        except ImportError as e:
            raise RepairError("install ml/repair_api (pip install -e ml/repair_api) or set SVAGA_REPAIR_URL") from e

        def chat(system: str, user: str):
            res = self.llm.chat(system, user, agent="repair_agent")
            return res.text, res.model, res.tokens

        try:
            return repair(req, chat)
        except RepairParseError as e:
            raise RepairError(str(e)) from e
