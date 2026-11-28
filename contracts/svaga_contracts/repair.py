"""Repair API: the request the orchestrator sends and the response the repair service returns.

The same schema is used whether the repair model is the base model (MVP) or the fine-tuned
winner (week 3), so swapping models is a configuration change.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator


class FailureEvidence(BaseModel):
    failing_tests: list[str] = Field(default_factory=list, description="pytest node ids that failed")
    log_excerpt: str = Field(default="", max_length=8000, description="Assertion messages and tracebacks")
    check: str = Field(description="Gate check that failed, e.g. api_tests or ui_smoke")


class RepairRequest(BaseModel):
    run_id: str
    contract_sha256: str
    snapshot_hash: str = Field(description="build hash of the failing app snapshot")
    language: Literal["python", "typescript"]
    permitted_paths: list[str] = Field(min_length=1, description="Only these files may be changed")
    files: dict[str, str] = Field(description="Current content of the permitted files")
    context_files: dict[str, str] = Field(
        default_factory=dict, description="Read-only context, e.g. the contract and the failing tests"
    )
    failure: FailureEvidence
    remaining_budget: int = Field(ge=0, description="Repair rounds left after this one")

    @model_validator(mode="after")
    def _files_are_permitted(self) -> RepairRequest:
        extra = set(self.files) - set(self.permitted_paths)
        if extra:
            raise ValueError(f"files outside permitted_paths: {sorted(extra)}")
        return self


class RepairResponse(BaseModel):
    changed_files: list[str]
    files: dict[str, str] = Field(description="New full content of each changed file")
    rationale: str = Field(max_length=2000)
    model: str
    tokens: int | None = None

    @model_validator(mode="after")
    def _changed_list_matches(self) -> RepairResponse:
        if set(self.changed_files) != set(self.files):
            raise ValueError("changed_files must list exactly the files returned")
        return self

    def check_permitted(self, request: RepairRequest) -> list[str]:
        """Return the changed paths that the request did not permit (empty list means OK)."""
        return sorted(set(self.changed_files) - set(request.permitted_paths))
