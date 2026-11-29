"""One table of where every candidate's training stands, with the time epoch 2 would take.

    python ml/training/kit/status.py --out adapters
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

KEYS = ("qwen2.5-coder-7b", "deepseek-coder-6.7b", "granite-3.3-8b", "llama-3.1-8b", "seed-coder-8b")


def rows(out: Path) -> list[dict]:
    result = []
    for key in KEYS:
        f = out / key / "progress.json"
        p = json.loads(f.read_text()) if f.exists() else {}
        secs = p.get("epoch_seconds", {})
        last = list(secs.values())[-1] if secs else None
        result.append({
            "model": key, "status": p.get("status", "not started"),
            "epochs": f"{p.get('epochs_completed', 0)}/{p.get('epochs_planned', '-')}",
            "epoch1_h": round(secs["1"] / 3600, 2) if "1" in secs else None,
            "next_epoch_h": round(last / 3600, 2) if last and p.get("status", "").startswith("paused") else None,
            "eval_loss": round(p["eval_loss"], 4) if p.get("eval_loss") is not None else None,
            "gpu_hours": p.get("gpu_hours"),
        })
    return result


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=Path("adapters"))
    r = rows(ap.parse_args().out)
    print("| Model | Status | Epochs | Epoch 1 (h) | Epoch 2 would take (h) | Eval loss | GPU hours |")
    print("| --- | --- | --- | --- | --- | --- | --- |")
    for x in r:
        print(f"| {x['model']} | {x['status']} | {x['epochs']} | {x['epoch1_h'] or '-'} | {x['next_epoch_h'] or '-'} "
              f"| {x['eval_loss'] or '-'} | {x['gpu_hours'] or '-'} |")
    total = sum(x["next_epoch_h"] or 0 for x in r)
    if total:
        print(f"\nEpoch 2 for every paused model: about {total:.1f} h on this GPU, one after another.")


if __name__ == "__main__":
    main()
