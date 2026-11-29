"""Log runs trained on other machines (adapters/<model>/mlflow_run.json, written by export_run.py) into
the current MLflow tracking server: the local mlflow.db, or Databricks with MLFLOW_TRACKING_URI=databricks.
Each imported run keeps its params, tags and every metric value by step, plus the original run id and the
machine it trained on. Runs already imported to the same server are skipped.

    python ml/training/kit/import_runs.py --from adapters
    python ml/training/kit/import_runs.py --from adapters --models llama-3.1-8b
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def chunks(items: list, n: int):
    for i in range(0, len(items), n):
        yield items[i:i + n]


def import_run(record: dict, experiment: str | None = None) -> str | None:
    """The new run id, or None when a run with this original id is already on the server."""
    import mlflow
    from mlflow.entities import Metric, Param
    from mlflow.tracking import MlflowClient

    client = MlflowClient()
    name = experiment or record["experiment"]
    exp = client.get_experiment_by_name(name)
    exp_id = exp.experiment_id if exp else client.create_experiment(name)
    found = client.search_runs([exp_id], f"tags.original_run_id = '{record['run_id']}'", max_results=1)
    if found:
        return None
    tags = {**record["tags"], "original_run_id": record["run_id"],
            "trained_on": f"{record['machine']['user']}@{record['machine']['host']}",
            "mlflow.runName": record["run_name"]}
    run = client.create_run(exp_id, start_time=record["start_time"], tags=tags, run_name=record["run_name"])
    rid = run.info.run_id
    params = [Param(k, str(v)) for k, v in record["params"].items()]
    metrics = [Metric(k, m["value"], m["timestamp"], m["step"]) for k, hist in record["metrics"].items() for m in hist]
    for batch in chunks(params, 100):
        client.log_batch(rid, params=batch)
    for batch in chunks(metrics, 1000):
        client.log_batch(rid, metrics=batch)
    client.set_terminated(rid, status=record.get("status") or "FINISHED", end_time=record.get("end_time"))
    _ = mlflow  # imported for the tracking URI from the environment
    return rid


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="src", type=Path, default=Path("adapters"))
    ap.add_argument("--models", nargs="*", default=None)
    ap.add_argument("--experiment", default=None, help="default: the experiment name the run was trained under")
    args = ap.parse_args()
    for f in sorted(args.src.glob("*/mlflow_run.json")):
        if args.models and f.parent.name not in args.models:
            continue
        record = json.loads(f.read_text())
        rid = import_run(record, args.experiment)
        print(f"{f.parent.name}: " + (f"imported as run {rid}" if rid else "already on this server, skipped"))


if __name__ == "__main__":
    main()
