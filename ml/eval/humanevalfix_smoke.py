"""Send N HumanEvalFix (Python) bugs through the repair API and check the fixes by running each task's tests.

Week-1 purpose: prove the repair API works end to end with the base model. Week 3 reuses this script
with --limit 164 for the final numbers.

Usage:
    pip install -e "ml[eval]"
    uvicorn repair_service.app:app --port 8100     # in another terminal, from ml/repair_api
    python ml/eval/humanevalfix_smoke.py --limit 10 --repair-url http://localhost:8100
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import httpx

from svaga_contracts import FailureEvidence, RepairRequest

SOLUTION = "solution.py"


def buggy_program(row: dict) -> str:
    return f"{row.get('import') or ''}\n{row['declaration']}{row['buggy_solution']}"


def test_program(row: dict, solution: str) -> str:
    test = row["test"]
    call = f"check({row['entry_point']})"
    if call not in test:
        test += f"\n{call}\n"
    return f"{solution}\n\n{row.get('test_setup') or ''}\n{test}"


def run_tests(program: str, timeout: int = 20) -> tuple[bool, str]:
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "run.py"
        path.write_text(program)
        try:
            r = subprocess.run([sys.executable, str(path)], capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return False, "timeout"
        return r.returncode == 0, (r.stdout + r.stderr)[-3000:]


def main() -> None:
    from datasets import load_dataset

    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=10)
    ap.add_argument("--repair-url", default="http://localhost:8100")
    ap.add_argument("--out", default="humanevalfix_smoke.json")
    ap.add_argument("--label", default=None, help="model name recorded in the output")
    ap.add_argument("--revision", default=None, help="dataset commit; default: the Hub's current one, recorded")
    args = ap.parse_args()

    from huggingface_hub import HfApi

    revision = args.revision or HfApi().dataset_info("bigcode/humanevalpack").sha  # pinned and recorded (DMP)
    rows = load_dataset("bigcode/humanevalpack", "python", split="test", revision=revision)
    rows = rows.select(range(min(args.limit, len(rows))))
    results = []
    for row in rows:
        buggy = buggy_program(row)
        ok_before, log = run_tests(test_program(row, buggy))
        req = RepairRequest(
            run_id="humanevalfix-smoke", contract_sha256="n/a", snapshot_hash=row["task_id"], language="python",
            permitted_paths=[SOLUTION], files={SOLUTION: buggy},
            context_files={"task.md": row.get("instruction") or row.get("docstring") or ""},
            failure=FailureEvidence(check="unit_tests", failing_tests=[row["task_id"]], log_excerpt=log),
            remaining_budget=0,
        )
        try:
            r = httpx.post(f"{args.repair_url}/repair", json=req.model_dump(mode="json"), timeout=900)
            r.raise_for_status()
            fixed = r.json()["files"].get(SOLUTION, buggy)
            passed, _ = run_tests(test_program(row, fixed))
            err = None
        except httpx.HTTPError as e:
            passed, err = False, str(e)[:300]
        results.append({"task_id": row["task_id"], "failed_before": not ok_before, "passed_after": passed, "error": err})
        print(results[-1])

    n = len(results)
    fixed = sum(r["passed_after"] for r in results)
    health = httpx.get(f"{args.repair_url}/health", timeout=30).json()
    summary = {"label": args.label or health.get("model"), "served_model": health.get("model"),
               "dataset": "bigcode/humanevalpack (python, HumanEvalFix)", "dataset_revision": revision,
               "n": n, "fixed": fixed, "pass_at_1": round(fixed / n, 3) if n else 0.0,
               "errors": sum(bool(r["error"]) for r in results), "results": results}
    Path(args.out).write_text(json.dumps(summary, indent=2))
    print(f"\nfixed {fixed}/{n}  ->  {args.out}")


if __name__ == "__main__":
    main()
