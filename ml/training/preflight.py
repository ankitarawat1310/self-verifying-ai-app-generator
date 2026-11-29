"""Check the machine before a long training run: GPU free, Ollama not holding it, disk space, access to every
candidate's weights, gold data and config in place. Prints one line per check and exits 1 if any fails.

    python ml/training/preflight.py --gold data/swe_smith_gold
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from svaga_ml.models import CANDIDATES  # noqa: E402

# The frozen gold split every candidate trains on (docs/ml/gold_manifest.json). Every machine's copy must match it
# exactly, or the five runs are not comparable.
EXPECTED_GOLD = "078d45d0c7f0e3a4fde4942b04b66a7766571b1492f916716e5e89f8250386db"


def split_sha256(path: Path) -> str:
    """Same hash as svaga_ml.etl.manifest: rows sorted by instance_id, each as sorted-key JSON, newline-joined."""
    rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
    return hashlib.sha256("\n".join(json.dumps(r, sort_keys=True) for r in
                                    sorted(rows, key=lambda r: r["instance_id"])).encode()).hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--gold", type=Path, default=Path("data/swe_smith_gold"))
    ap.add_argument("--config", type=Path, default=Path(__file__).parent / "configs" / "repair_qlora.json")
    ap.add_argument("--out", type=Path, default=Path("adapters"))
    ap.add_argument("--models", nargs="*", default=[c.key for c in CANDIDATES])
    args = ap.parse_args()
    ok = True

    def report(passed: bool, what: str) -> None:
        nonlocal ok
        ok = ok and passed
        print(f"{'PASS' if passed else 'FAIL'}  {what}")

    cfg = json.loads(args.config.read_text())
    report(True, f"config: max_len {cfg['max_len']}, {cfg['epochs']} epochs planned, {cfg['train_subset']} train examples")
    manifest = args.gold / "gold_manifest.json"
    if manifest.exists():
        m = json.loads(manifest.read_text())
        report(bool(m["source"].get("revision")), f"gold manifest {m['manifest_sha256'][:12]}, dataset revision "
               f"{(m['source'].get('revision') or 'NOT PINNED')[:12]}, train {m['splits']['train']['examples']}")
        report(m["manifest_sha256"] == EXPECTED_GOLD,
               "gold manifest is the team's frozen split" if m["manifest_sha256"] == EXPECTED_GOLD else
               f"gold manifest {m['manifest_sha256'][:12]} is not the team's ({EXPECTED_GOLD[:12]}): use the shared data")
        for split in ("train", "val"):
            f = args.gold / f"gold_{split}.jsonl"
            same = f.exists() and split_sha256(f) == m["splits"][split]["sha256"]
            report(same, f"gold_{split}.jsonl matches the manifest" if same else
                   f"gold_{split}.jsonl is missing or changed: unzip the shared data again")
    else:
        report(False, f"gold data missing: {manifest}")

    try:
        import torch

        free, total = torch.cuda.mem_get_info()
        report(free > 0.85 * total, f"GPU {torch.cuda.get_device_name(0)}: {free / 2**30:.1f} of "
               f"{total / 2**30:.1f} GB free (other programs must not hold it during training)")
    except Exception as e:
        report(False, f"GPU check failed: {e}")

    try:
        with urllib.request.urlopen("http://localhost:11434/api/ps", timeout=3) as r:
            loaded = [m["name"] for m in json.loads(r.read()).get("models", [])]
        report(not loaded, "Ollama holds no model on the GPU" if not loaded else
               f"Ollama has {loaded} loaded: run `ollama stop <name>` before training")
    except Exception:
        report(True, "Ollama not reachable (fine: it is not using the GPU)")

    args.out.mkdir(parents=True, exist_ok=True)
    free_gb = shutil.disk_usage(args.out).free / 2**30
    report(free_gb > 25, f"disk: {free_gb:.0f} GB free (each model needs about 16 GB for its download and 2 GB for checkpoints)")

    try:
        from huggingface_hub import HfApi

        api = HfApi()
        for c in CANDIDATES:
            if c.key not in args.models:
                continue
            try:
                info = api.model_info(c.hf_id)
                files = {s.rfilename for s in info.siblings or []}
                api.hf_hub_download(c.hf_id, "config.json", revision=info.sha)  # proves access to gated weights
                report(bool(files), f"{c.key}: access ok, revision {info.sha[:12]}")
            except Exception as e:
                report(False, f"{c.key}: no access to {c.hf_id} ({type(e).__name__}); request access or log in")
    except ImportError:
        report(False, "huggingface_hub not installed: pip install -r ml/training/kit/requirements-train.txt")
    print("READY" if ok else "NOT READY")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
