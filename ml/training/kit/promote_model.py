"""Register a retrained repair adapter as a new version of "svaga-repair" and point "champion" at it, with the
evidence that justified the switch. Used for Seed v2 (retrained on SVAGA's own bugs, build_svaga_set.py).

register_winner.py chose v1 among five models by the planted mutation set alone. v2 is chosen by a different rule,
recorded here: better on held-out SVAGA bugs (the generator's real failures), and no real drop on the planted set
or the SWE-smith test. The evidence files are logged with the version so the decision can be checked later.

    python ml/training/kit/promote_model.py --adapter-dir adapters/seed-coder-8b-v2 --served-as svaga-repair-seed-v2 \
        --evidence results/svaga_v2/seed-v2/summary.json results/svaga_v2/seed-v2-sql/summary.json \
                   results/heldout/seed-v2-swe/summary.json runs/mut2-seed-v2/summary.json \
                   runs/pregate-replay/seed-v2-b12/summary.json
"""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

RULE = ("held-out SVAGA bugs first (natural pre-gate failures and planted SQL bugs from batch 12-A, never trained "
        "on); then no real drop on the planted SWE-smith-style mutation set or the SWE-smith test")


def metrics_from(evidence: list[Path]) -> dict[str, float]:
    out: dict[str, float] = {}
    for f in evidence:
        s = json.loads(f.read_text(encoding="utf-8"))
        label = str(s.get("label", f.parent.name)).replace(".", "_")
        for k in ("check_pass_rate", "ast_exact_rate", "target_fixed", "cases", "fixed", "repair_success_rate"):
            if isinstance(s.get(k), (int, float)):
                out[f"{label}__{k}"] = float(s[k])
    return out


def promote(client, adapter_dir: Path, served_as: str, evidence: list[Path], name: str = "svaga-repair") -> dict:
    run_info = json.loads((adapter_dir / "run.json").read_text(encoding="utf-8"))
    rid = run_info["mlflow_run_id"]
    client.get_run(rid)  # fails clearly if the training run is not in this MLflow store
    for f in evidence:
        client.log_artifact(rid, str(f), artifact_path=f"promotion_evidence/{f.parent.name}")
    for k, v in metrics_from(evidence).items():
        client.log_metric(rid, k, v)
    client.set_tag(rid, "selected_as_repair_agent", "true")
    client.set_tag(rid, "selection_rule", RULE)
    client.set_tag(rid, "served_as", served_as)
    try:
        client.create_registered_model(name, description="SVAGA repair agent: LoRA adapter")
    except Exception:  # noqa: BLE001 - already registered
        pass
    mv = client.create_model_version(name, f"runs:/{rid}/adapter", rid,
                                     tags={"candidate": run_info["candidate"], "served_as": served_as})
    client.set_registered_model_alias(name, "champion", mv.version)
    return {"name": name, "version": mv.version, "alias": "champion", "run_id": rid, "served_as": served_as}


def update_winner(path: Path, record: dict, evidence: list[Path], adapter_dir: Path) -> None:
    """docs/ml/winner.json: the new champion on top, the previous selection kept under "previous"."""
    old = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    run_info = json.loads((adapter_dir / "run.json").read_text(encoding="utf-8"))
    new = {"winner": run_info["candidate"], "served_as": record["served_as"],
           "selected_at": datetime.now(UTC).isoformat(), "rule": RULE,
           "registered": {k: record[k] for k in ("name", "version", "alias", "run_id")},
           "adapter": str(adapter_dir / "adapter"), "init_adapter": run_info.get("init_adapter"),
           "evidence": {str(f): json.loads(f.read_text(encoding="utf-8")) for f in evidence},
           "previous": old}
    path.write_text(json.dumps(new, indent=2) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--adapter-dir", type=Path, required=True, help="training output folder (run.json, adapter/)")
    ap.add_argument("--served-as", required=True, help="Ollama model name, e.g. svaga-repair-seed-v2")
    ap.add_argument("--evidence", type=Path, nargs="+", required=True, help="summary.json files behind the decision")
    ap.add_argument("--winner-json", type=Path, default=Path("docs/ml/winner.json"))
    args = ap.parse_args(argv)
    from mlflow.tracking import MlflowClient

    record = promote(MlflowClient(), args.adapter_dir, args.served_as, args.evidence)
    update_winner(args.winner_json, record, args.evidence, args.adapter_dir)
    print(f"{record['name']} version {record['version']} is now 'champion' ({record['served_as']}); "
          f"{args.winner_json} updated")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
