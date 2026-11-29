"""Frozen failing-app snapshots for the 5-model repair experiment.

Every failed gate round writes runs/<run>/snapshots/round-<N>/:

    app/                  the app exactly as it failed (no build output, no node_modules)
    failure.json          which check failed, failing tests, error output, backend log, build hash
    repair_request.json   the exact RepairRequest sent to the repair agent (replay this for every model)
    repair_response.json  what the repair agent answered (absent if it was not asked)
    outcome.json          whether the next gate passed after that repair

These are evaluation cases only. They are never training data: training uses SWE-smith alone.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from .gate import GateResult
from .workspace import AppWorkspace


def snapshot_dir(run_dir: Path, gate_round: int) -> Path:
    return Path(run_dir) / "snapshots" / f"round-{gate_round}"


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, default=str) + "\n", encoding="utf-8")


def capture_failure(
    run_dir: Path, gate_round: int, ws: AppWorkspace, result: GateResult, *, run_id: str, contract_sha256: str
) -> Path:
    """Freeze the failing app and its evidence. Returns the snapshot folder."""
    d = snapshot_dir(run_dir, gate_round)
    app = d / "app"
    for rel, data in ws.shipped_files().items():
        target = app / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    failed = result.first_failed
    _write_json(
        d / "failure.json",
        {
            "run_id": run_id,
            "gate_round": gate_round,
            "captured_at": datetime.now(UTC).isoformat(),
            "build_hash": ws.build_hash(),
            "contract_sha256": contract_sha256,
            "failed_check": failed.name if failed else None,
            "infra_error": result.infra_error,
            "checks": [c.model_dump() for c in result.checks],
            "failures": [asdict(f) for f in result.failures],
            "logs": result.logs,
        },
    )
    return d


def record_repair(run_dir: Path, gate_round: int, request, response=None, error: str | None = None) -> None:
    d = snapshot_dir(run_dir, gate_round)
    _write_json(d / "repair_request.json", request.model_dump(mode="json"))
    if response is not None:
        _write_json(d / "repair_response.json", response.model_dump(mode="json"))
    if error:
        _write_json(d / "repair_error.json", {"error": error})


def record_outcome(run_dir: Path, gate_round: int, result: GateResult) -> None:
    """Called after the gate that follows a repair: did that repair fix what it was asked to fix?

    `target_fixed` scores the repair itself (the check that failed now passes), which is what the
    5-model experiment compares. `next_gate_passed` is whether the whole app then passed, which can be
    false because a later check (for example the browser test) failed for an unrelated reason.
    """
    d = snapshot_dir(run_dir, gate_round)
    if not d.exists():
        return
    before = json.loads((d / "failure.json").read_text(encoding="utf-8"))
    target = before.get("failed_check")
    after = {c.name: c.passed for c in result.checks}
    if target in after:
        status = "passed" if after[target] else "failed"
    else:
        status = "not_run"  # an earlier check failed first, so the target was not reached
    previously_failing = {f["nodeid"] for f in before.get("failures", [])}
    still_failing = sorted(previously_failing & {f.nodeid for f in result.failures})
    _write_json(
        d / "outcome.json",
        {
            "target_check": target,
            "target_check_after": status,
            "target_fixed": status == "passed",
            "previously_failing_still_failing": still_failing,
            "next_gate_passed": result.passed,
            "checks": [c.model_dump() for c in result.checks],
            "infra_error": result.infra_error,
        },
    )
