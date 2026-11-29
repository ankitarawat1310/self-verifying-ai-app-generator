"""The snapshot repair experiment: every candidate repair model gets the same frozen failing apps.

1. freeze: collect snapshots from batch runs into a frozen set (content-hashed, so every model sees the
   identical inputs; plan DMP: "Frozen failing app snapshots ... identical for all 5 models").
2. replay: for one model (one repair client), send each frozen RepairRequest, apply the patch to a copy of
   the frozen app, run the full gate, and score it.
3. compare: one table across models: repair success, regressions, tokens and seconds per fix.

Scores per case:
- target_fixed: the check that failed now passes (what the repair was asked to do).
- regression: a check that passed before the repair fails after it.
- gate_passed: the whole app passes.
- rejected: the patch touched a file outside permitted_paths (counted as not fixed).
"""

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
import time
from collections import defaultdict
from pathlib import Path

from svaga_contracts import RepairRequest

from .gate import CHECK_ORDER
from .repair_client import RepairError

SET_VERSION = "1"


def _hash_dir(d: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(d.rglob("*")):
        if p.is_file():
            h.update(p.relative_to(d).as_posix().encode() + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()


def collect(roots: list[Path], language: str | None = "python") -> list[Path]:
    """Snapshot folders under the given run roots that have a frozen app and a repair request."""
    found = []
    for root in roots:
        for d in sorted(Path(root).rglob("snapshots/round-*")):
            req = d / "repair_request.json"
            if not ((d / "app").is_dir() and req.exists() and (d / "failure.json").exists()):
                continue
            if language and json.loads(req.read_text(encoding="utf-8")).get("language") != language:
                continue
            found.append(d)
    return found


def freeze(roots: list[Path], out: Path, language: str | None = "python") -> dict:
    """Copy the snapshots into one folder with a manifest of content hashes. Run once; never edit afterwards."""
    out = Path(out)
    cases_dir = out / "cases"
    cases = []
    for i, d in enumerate(collect(roots, language), 1):
        case_id = f"case-{i:04d}"
        target = cases_dir / case_id
        shutil.copytree(d, target, dirs_exist_ok=False, ignore=shutil.ignore_patterns("repair_response.json",
                                                                                         "outcome.json",
                                                                                         "repair_error.json"))
        failure = json.loads((target / "failure.json").read_text(encoding="utf-8"))
        cases.append({"id": case_id, "source": d.as_posix(), "failed_check": failure.get("failed_check"),
                      "sha256": _hash_dir(target)})
    manifest = {"version": SET_VERSION, "language": language, "cases": cases,
                "set_sha256": hashlib.sha256(json.dumps(cases, sort_keys=True).encode()).hexdigest()}
    out.mkdir(parents=True, exist_ok=True)
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def verify(set_dir: Path) -> list[str]:
    """Case ids whose content no longer matches the manifest (must be empty before a replay)."""
    manifest = json.loads((Path(set_dir) / "manifest.json").read_text(encoding="utf-8"))
    return [c["id"] for c in manifest["cases"] if _hash_dir(Path(set_dir) / "cases" / c["id"]) != c["sha256"]]


def _passed(checks: list[dict]) -> set[str]:
    return {c["name"] for c in checks if c.get("passed")}


def routes_to_base(req: RepairRequest) -> bool:
    """Same split as the pipeline: Python function units go to the repair model under test; TypeScript ranges and
    whole files go to the base model."""
    from .localize import _FUNC_KEY

    return req.language == "typescript" or not all(_FUNC_KEY.match(k) for k in req.files)


def replay_case(case_dir: Path, repair_client, gate_runner, ui_client=None, answers: Path | None = None) -> dict:
    failure = json.loads((case_dir / "failure.json").read_text(encoding="utf-8"))
    req = RepairRequest.model_validate_json((case_dir / "repair_request.json").read_text(encoding="utf-8"))
    row = {"case": case_dir.name, "failed_check": failure.get("failed_check"), "target_fixed": False,
           "regression": False, "gate_passed": False, "rejected": False, "error": None, "tokens": 0, "seconds": 0.0,
           "language": req.language, "units": list(req.files)}
    mut = case_dir / "mutation.json"
    if mut.exists():  # a mutant case: which SWE-smith strategy broke it, and did the localizer find it
        m = json.loads(mut.read_text(encoding="utf-8"))
        row.update(strategy=m["strategy"], localized=m["localized_to_broken_function"])
    client = repair_client
    if ui_client is not None and routes_to_base(req):
        client, row["routed_to"] = ui_client, "base"
    else:
        row["routed_to"] = "model under test"
    t0 = time.time()
    try:
        resp = client.repair(req)
    except RepairError as e:
        row.update(error=str(e)[:300], seconds=round(time.time() - t0, 1))
        return row
    if answers is not None:  # every answer is kept, so a failed repair can be read afterwards
        answers.mkdir(parents=True, exist_ok=True)
        (answers / f"{case_dir.name}.json").write_text(resp.model_dump_json(indent=1), encoding="utf-8")
    row["repair_seconds"] = round(time.time() - t0, 1)
    row["tokens"] = resp.tokens or 0
    row["model"] = resp.model
    if resp.check_permitted(req):
        row.update(rejected=True, seconds=round(time.time() - t0, 1))
        return row
    with tempfile.TemporaryDirectory(prefix="svaga-replay-") as tmp:
        app = Path(tmp) / "app"
        shutil.copytree(case_dir / "app", app)
        from .localize import SpliceError, apply_repair

        try:
            new_files = apply_repair(lambda rel: (app / rel).read_text(encoding="utf-8"), resp.files,
                                     list(req.files))
        except SpliceError as e:
            row.update(error=f"splice: {e}"[:300], seconds=round(time.time() - t0, 1))
            return row
        for rel, src in new_files.items():
            (app / rel).parent.mkdir(parents=True, exist_ok=True)
            (app / rel).write_text(src, encoding="utf-8")
        result = gate_runner.run(app)
    after = {c.name: c.passed for c in result.checks}
    before_passed = _passed(failure.get("checks", []))
    target = failure.get("failed_check")
    row.update(
        target_fixed=bool(after.get(target)),
        regression=any(after.get(c) is False for c in before_passed),
        gate_passed=result.passed,
        infra_error=result.infra_error,
        checks_after={c: after[c] for c in CHECK_ORDER if c in after},
        seconds=round(time.time() - t0, 1),
    )
    return row


def replay(set_dir: Path, label: str, repair_client, gate_runner, out: Path, ui_client=None) -> dict:
    set_dir = Path(set_dir)
    changed = verify(set_dir)
    if changed:
        raise RuntimeError(f"frozen snapshot set was modified: {changed}")
    manifest = json.loads((set_dir / "manifest.json").read_text(encoding="utf-8"))
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    rows = []
    with (out / "results.jsonl").open("w", encoding="utf-8") as f:
        for case in manifest["cases"]:
            row = {"label": label, **replay_case(set_dir / "cases" / case["id"], repair_client, gate_runner,
                                                 ui_client, out / "answers")}
            rows.append(row)
            f.write(json.dumps(row) + "\n")
            f.flush()
    summary = summarize(label, rows, manifest["set_sha256"])
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


def summarize(label: str, rows: list[dict], set_sha256: str | None = None) -> dict:
    n = len(rows)
    fixed = [r for r in rows if r["target_fixed"]]
    by_check: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for r in rows:
        by_check[r["failed_check"] or "?"][0] += 1
        by_check[r["failed_check"] or "?"][1] += int(r["target_fixed"])
    return {
        "label": label,
        "set_sha256": set_sha256,
        "cases": n,
        "target_fixed": len(fixed),
        "repair_success_rate": round(len(fixed) / n, 3) if n else None,
        "regressions": sum(r["regression"] for r in rows),
        "gate_passed": sum(r["gate_passed"] for r in rows),
        "rejected_patches": sum(r["rejected"] for r in rows),
        "errors": sum(bool(r["error"]) for r in rows),
        "tokens_per_fix": round(sum(r["tokens"] for r in rows) / len(fixed), 1) if fixed else None,
        "seconds_per_fix": round(sum(r["seconds"] for r in rows) / len(fixed), 1) if fixed else None,
        "by_failed_check": {k: {"cases": v[0], "fixed": v[1]} for k, v in sorted(by_check.items())},
        "by_strategy": {k: {"cases": sum(r.get("strategy") == k for r in rows),
                            "fixed": sum(bool(r["target_fixed"]) for r in rows if r.get("strategy") == k)}
                        for k in sorted({r["strategy"] for r in rows if r.get("strategy")})},
        "by_route": {route: {"cases": sum(r.get("routed_to") == route for r in rows),
                             "fixed": sum(bool(r["target_fixed"]) for r in rows if r.get("routed_to") == route),
                             "errors": sum(bool(r["error"]) for r in rows if r.get("routed_to") == route)}
                     for route in sorted({r.get("routed_to") for r in rows if r.get("routed_to")})},
    }


def compare(result_dirs: list[Path]) -> str:
    """Markdown table across models (one replay folder each). Refuses to mix different snapshot sets."""
    sums = [json.loads((Path(d) / "summary.json").read_text(encoding="utf-8")) for d in result_dirs]
    sets = {s["set_sha256"] for s in sums}
    if len(sets) > 1:
        raise ValueError(f"replays used different snapshot sets: {sets}")
    lines = ["| Model | Cases | Fixed | Success rate | Regressions | Whole gate passed | Rejected | Tokens per fix | Seconds per fix |",
             "| --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for s in sorted(sums, key=lambda s: -(s["repair_success_rate"] or 0)):
        lines.append(f"| {s['label']} | {s['cases']} | {s['target_fixed']} | {s['repair_success_rate']} | "
                     f"{s['regressions']} | {s['gate_passed']} | {s['rejected_patches']} | {s['tokens_per_fix']} | "
                     f"{s['seconds_per_fix']} |")
    return "\n".join(lines) + "\n"
