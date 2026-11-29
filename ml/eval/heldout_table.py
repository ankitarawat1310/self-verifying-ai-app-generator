"""One table of the held-out benchmarks: each candidate fine-tuned against its own base model, same quantization
and chat template, on the SWE-smith test sample (fixed function identical to the reference by syntax tree) and
HumanEvalFix (the task's tests pass after the repair).

    python ml/eval/heldout_table.py --swe results/heldout/swe --hef results/heldout/hef --out docs/ml/heldout.md
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

PAIRS = [("seed-coder-8b", "seed"), ("qwen2.5-coder-7b", "qwen"), ("granite-3.3-8b", "granite"),
         ("llama-3.1-8b", "llama"), ("deepseek-coder-6.7b", "deepseek")]


def pct(x) -> str:
    return "-" if x is None else f"{100 * x:.1f}%"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--swe", type=Path, required=True, help="repair_eval output folder (one subfolder per label)")
    ap.add_argument("--hef", type=Path, required=True, help="folder of HumanEvalFix JSON files, one per label")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    swe = {p.parent.name: json.loads(p.read_text()) for p in args.swe.glob("*/summary.json")}
    hef = {p.stem: json.loads(p.read_text()) for p in args.hef.glob("*.json")}
    ns = {s["n"] for s in swe.values()} | {h["n"] for h in hef.values()}
    lines = ["| Model | SWE-smith test, base | fine-tuned | change | HumanEvalFix, base | fine-tuned | change |",
             "| --- | --- | --- | --- | --- | --- | --- |"]
    for key, word in PAIRS:
        sb, sf = swe.get(f"svaga-base-{word}", {}), swe.get(f"svaga-repair-{word}", {})
        hb, hf = hef.get(f"svaga-base-{word}", {}), hef.get(f"svaga-repair-{word}", {})
        a, b = sb.get("ast_exact_rate"), sf.get("ast_exact_rate")
        c, d = hb.get("pass_at_1"), hf.get("pass_at_1")
        delta = lambda x, y: "-" if x is None or y is None else f"{100 * (y - x):+.1f} pts"  # noqa: E731
        lines.append(f"| {key} | {pct(a)} | {pct(b)} | {delta(a, b)} | {pct(c)} | {pct(d)} | {delta(c, d)} |")
    note = (f"\nSamples: {sorted(ns)} examples. SWE-smith: the fixed function equals the reference (syntax tree). "
            "HumanEvalFix: the task's own tests pass after the repair.\n")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text("# Held-out benchmarks\n\n" + "\n".join(lines) + "\n" + note, encoding="utf-8")
    print("\n".join(lines) + note)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
