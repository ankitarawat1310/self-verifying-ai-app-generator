"""Write one model's MLflow run (params, tags, every metric value by step) into its adapter folder as
mlflow_run.json, so a run trained on another machine can be logged again on a central tracking
server (the local mlflow.db or Databricks) with import_runs.py. Runs after each model in the kit scripts.

    python ml/training/kit/export_run.py --out adapters/deepseek-coder-6.7b
"""

from __future__ import annotations

import argparse
import getpass
import json
import platform
from pathlib import Path


def export(out: Path) -> Path:
    from mlflow.tracking import MlflowClient

    progress = json.loads((out / "progress.json").read_text())
    run_id = progress["mlflow_run_id"]
    client = MlflowClient()
    run = client.get_run(run_id)
    metrics = {key: [{"value": m.value, "step": m.step, "timestamp": m.timestamp}
                     for m in client.get_metric_history(run_id, key)] for key in run.data.metrics}
    record = {
        "run_id": run_id, "run_name": run.info.run_name,
        "experiment": client.get_experiment(run.info.experiment_id).name,
        "start_time": run.info.start_time, "end_time": run.info.end_time, "status": run.info.status,
        "params": run.data.params,
        "tags": {k: v for k, v in run.data.tags.items() if not k.startswith("mlflow.")},
        "metrics": metrics,
        "machine": {"user": getpass.getuser(), "host": platform.node(), "os": platform.platform()},
        "progress": progress,
    }
    target = out / "mlflow_run.json"
    target.write_text(json.dumps(record, indent=1) + "\n")
    return target


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True, help="the model's adapter folder, e.g. adapters/granite-3.3-8b")
    target = export(ap.parse_args().out)
    print(f"MLflow run written to {target}")


if __name__ == "__main__":
    main()
