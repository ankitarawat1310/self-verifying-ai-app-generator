"""Pick the repair model on the validation split and freeze the choice (plan: winner picked on validation,
frozen before any final test run). Rank: repair success, then fewer regressions, then less compute.

    python -m svaga_ml.select_winner --results results/val --runs adapters --out docs/ml/winner.json [--register]
"""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path


def success(s: dict) -> float:
    return s.get("pass_at_1") if s.get("pass_at_1") is not None else (s.get("ast_exact_rate") or 0.0)


def rank(summaries: list[dict], gpu_hours: dict[str, float]) -> list[dict]:
    if len({s["n"] for s in summaries}) > 1:
        raise ValueError("models were scored on different numbers of examples; rerun on the same split")
    rows = [{**s, "success": success(s), "gpu_hours": gpu_hours.get(s["label"])} for s in summaries]
    return sorted(rows, key=lambda r: (-r["success"], r.get("regression_cases") or 0,
                                       r["gpu_hours"] if r["gpu_hours"] is not None else float("inf")))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m svaga_ml.select_winner")
    ap.add_argument("--results", type=Path, required=True, help="folder with one subfolder per model label")
    ap.add_argument("--runs", type=Path, default=None, help="adapters folder (run.json with gpu_hours per model)")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--register", action="store_true", help="register the winner's adapter in the MLflow registry")
    args = ap.parse_args(argv)
    summaries = [json.loads(p.read_text()) for p in sorted(args.results.glob("*/summary.json"))]
    runs = {}
    if args.runs:
        for p in args.runs.glob("*/run.json"):
            r = json.loads(p.read_text())
            runs[r["candidate"] + "-ft"] = r
            runs[r["candidate"]] = r
    ranked = rank(summaries, {k: v.get("gpu_hours") for k, v in runs.items()})
    winner = ranked[0]
    record = {"winner": winner["label"], "selected_at": datetime.now(UTC).isoformat(), "rule":
              "highest repair success on validation, then fewer regressions, then fewer GPU hours", "ranking": ranked,
              "run": runs.get(winner["label"])}
    if args.register and record["run"] and record["run"].get("mlflow_run_id"):
        import mlflow

        mv = mlflow.register_model(f"runs:/{record['run']['mlflow_run_id']}/adapter", "svaga-repair")
        record["registry"] = {"name": "svaga-repair", "version": mv.version}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    print(f"winner: {winner['label']} (success {winner['success']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
