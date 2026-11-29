"""Freeze the repair-model choice and register the winner in MLflow.

The choice is made on the mutation set (runs/mutset-1: SVAGA's own passing apps, each with one SWE-smith-style
bug in a backend function), before any final test run: most target checks fixed, then most fixes among the
cases the localizer sent the broken function for, then fewer seconds per fix. The held-out SWE-smith test
split and HumanEvalFix are reported afterwards and do not change the choice.

    python ml/training/kit/register_winner.py --replays runs/mut-* --adapters adapters --out docs/ml/winner.json --register

Writes winner.json (ranking, rule, winner's run record). With --register it logs the winner's adapter to its
MLflow training run (found by the original run id kept on import), registers it as model "svaga-repair" and
points the alias "champion" at the new version.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # ml/ for svaga_ml

from svaga_ml.models import CANDIDATES  # noqa: E402

RULE = ("most target checks fixed on the mutation set; then most fixes where the localizer sent the broken "
        "function; then fewer seconds per fix")


def candidate_for(label: str) -> str | None:
    """svaga-repair-seed -> seed-coder-8b; base models (not fine-tuned) -> None."""
    if not label.startswith("svaga-repair-"):
        return None
    word = label.removeprefix("svaga-repair-")
    return next((c.key for c in CANDIDATES if c.key.split("-")[0].split(".")[0] == word), None)


def load_replay(folder: Path) -> dict:
    s = json.loads((folder / "summary.json").read_text())
    rows = [json.loads(x) for x in (folder / "results.jsonl").read_text().splitlines() if x.strip()]
    s["localized_cases"] = sum(bool(r.get("localized")) for r in rows)
    s["fixed_when_localized"] = sum(bool(r["target_fixed"]) for r in rows if r.get("localized"))
    s["candidate"] = candidate_for(s["label"])
    return s


def rank(replays: list[dict]) -> list[dict]:
    if len({r["set_sha256"] for r in replays}) > 1:
        raise SystemExit("the replays used different mutation sets; replay every model on the same set")
    return sorted(replays, key=lambda r: (-r["target_fixed"], -r["fixed_when_localized"],
                                          r.get("seconds_per_fix") or float("inf")))


def find_run(client, experiment: str, original_run_id: str):
    exp = client.get_experiment_by_name(experiment)
    if exp is None:
        return None
    try:
        return client.get_run(original_run_id)  # trained on this machine: the run id is local
    except Exception:
        pass
    found = client.search_runs([exp.experiment_id], f"tags.original_run_id = '{original_run_id}'", max_results=1)
    return found[0] if found else None


def register(record: dict, adapter: Path, experiment: str) -> dict:
    from mlflow.tracking import MlflowClient

    client = MlflowClient()
    run = find_run(client, experiment, record["run"]["mlflow_run_id"])
    if run is None:
        raise SystemExit("no MLflow run for the winner; run import_runs.py first")
    rid = run.info.run_id
    for f in sorted(p for p in adapter.rglob("*") if p.is_file()):
        client.log_artifact(rid, str(f), artifact_path="adapter" + ("/" + f.parent.relative_to(adapter).as_posix()
                                                                    if f.parent != adapter else ""))
    w = record["ranking"][0]
    for k in ("target_fixed", "cases", "fixed_when_localized", "localized_cases", "regressions"):
        client.log_metric(rid, f"mutset_{k}", float(w[k]))
    client.set_tag(rid, "selected_as_repair_agent", "true")
    client.set_tag(rid, "selection_rule", RULE)
    name = "svaga-repair"
    try:
        client.create_registered_model(name, description="SVAGA repair agent: LoRA adapter, selected on the mutation set")
    except Exception:
        pass  # already registered
    mv = client.create_model_version(name, f"runs:/{rid}/adapter", rid, tags={"candidate": record["winner"],
                                                                                 "mutset_sha256": w["set_sha256"]})
    client.set_registered_model_alias(name, "champion", mv.version)
    return {"name": name, "version": mv.version, "alias": "champion", "run_id": rid}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--replays", nargs="+", type=Path, required=True)
    ap.add_argument("--adapters", type=Path, default=Path("adapters"))
    ap.add_argument("--out", type=Path, default=Path("docs/ml/winner.json"))
    ap.add_argument("--experiment", default="/Shared/svaga/repair-finetunes")
    ap.add_argument("--register", action="store_true")
    args = ap.parse_args(argv)

    ranked = rank([load_replay(d) for d in args.replays if (d / "summary.json").exists()])
    tuned = [r for r in ranked if r["candidate"]]
    if not tuned:
        raise SystemExit("no fine-tuned model among the replays")
    best = tuned[0]
    run = json.loads((args.adapters / best["candidate"] / "run.json").read_text())
    record = {"winner": best["candidate"], "served_as": best["label"], "selected_at": datetime.now(UTC).isoformat(),
              "rule": RULE, "set_sha256": best["set_sha256"],
              "ranking": [{k: r.get(k) for k in ("label", "candidate", "target_fixed", "cases", "fixed_when_localized",
                                                  "localized_cases", "regressions", "errors", "seconds_per_fix",
                                                  "set_sha256", "by_strategy")} for r in ranked],
              "run": run}
    if args.register:
        record["registry"] = register(record, args.adapters / best["candidate"] / "adapter-epoch1", args.experiment)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    print(f"winner: {record['winner']} ({best['target_fixed']}/{best['cases']} on the mutation set)"
          + (f"; registered as {record['registry']['name']} v{record['registry']['version']} (champion)"
             if "registry" in record else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
