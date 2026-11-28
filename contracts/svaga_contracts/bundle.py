"""Bundle manifest: what ships in the zip, tied to the build hash that passed the gate."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime

from pydantic import BaseModel, Field


class BundleFile(BaseModel):
    path: str
    sha256: str


class GateCheck(BaseModel):
    name: str
    passed: bool
    detail: str = ""


class BundleManifest(BaseModel):
    schema_version: str = "1"
    run_id: str
    app_name: str
    contract_sha256: str
    build_hash: str
    files: list[BundleFile]
    checks: list[GateCheck]
    passed: bool
    repair_rounds: int = 0
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


def compute_build_hash(files: dict[str, bytes]) -> tuple[str, list[BundleFile]]:
    """Hash every file, then hash the sorted (path, hash) list. Same files give the same build hash."""
    entries = [BundleFile(path=p, sha256=hashlib.sha256(files[p]).hexdigest()) for p in sorted(files)]
    joined = "\n".join(f"{e.path}:{e.sha256}" for e in entries)
    return hashlib.sha256(joined.encode()).hexdigest(), entries
