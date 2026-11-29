"""Training-format check without Databricks: token lengths of both formats for each candidate model.

Same rule as notebook 02 (plan: decide by Nov 17): if most trajectories fit within 8K tokens for every
model, use trajectories; otherwise use function pairs.

    pip install transformers datasets sentencepiece
    huggingface-cli login     # Llama is gated
    python -m svaga_ml.token_check --gold data/swe_smith_gold --trajectories 300 --trajectories-split tool --out docs/ml/token_check.md
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .models import CANDIDATES, TRAIN_MAX_TOKENS


def trajectory_text(row: dict) -> str:
    msgs = row.get("messages")
    if isinstance(msgs, str):
        try:
            msgs = json.loads(msgs)
        except json.JSONDecodeError:
            return msgs
    parts = []
    for m in msgs or []:
        content = m.get("content")
        if isinstance(content, list):
            content = " ".join(c.get("text", "") for c in content if isinstance(c, dict))
        parts.append(f"{m.get('role', '')}: {content or ''}")
    return "\n".join(parts)


def percentile(sorted_vals: list[int], q: float) -> int:
    return sorted_vals[min(len(sorted_vals) - 1, int(q * len(sorted_vals)))] if sorted_vals else 0


def table(rows: list[dict]) -> str:
    lines = [f"| Model | Context | Format | n | p50 | p90 | max | fits 8K % | fits max_len {TRAIN_MAX_TOKENS} % "
             "| fits context % |",
             "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for r in rows:
        lines.append(f"| {r['model']} | {r['context']} | {r['format']} | {r['n']} | {r['p50']} | {r['p90']} | "
                     f"{r['max']} | {r['fits_8k_pct']} | {r['fits_max_len_pct']} | {r['fits_context_pct']} |")
    return "\n".join(lines)


def decide(rows: list[dict], threshold: float = 50.0) -> str:
    traj = [r for r in rows if r["format"] == "trajectories"]
    if traj and all(r["fits_8k_pct"] >= threshold for r in traj):
        return "trajectories"
    return "function_pairs"


def measure(texts: dict[str, list[str]], tokenizer_for) -> list[dict]:
    rows = []
    for c in CANDIDATES:
        try:
            tok = tokenizer_for(c.hf_id)
        except Exception as e:  # gated model without access: report and continue
            print(f"skip {c.key}: {e}")
            continue
        for fmt, items in texts.items():
            if not items:
                continue
            lengths = sorted(len(tok(t, add_special_tokens=False)["input_ids"]) for t in items)
            limit = min(8_192, c.context)  # the plan's format rule is about 8K
            rows.append({"model": c.key, "context": c.context, "format": fmt, "n": len(lengths),
                         "p50": percentile(lengths, 0.5), "p90": percentile(lengths, 0.9), "max": lengths[-1],
                         "fits_8k_pct": round(100 * sum(n <= limit for n in lengths) / len(lengths), 1),
                         "fits_max_len_pct": round(100 * sum(n <= TRAIN_MAX_TOKENS for n in lengths) / len(lengths), 1),
                         "fits_context_pct": round(100 * sum(n <= c.context for n in lengths) / len(lengths), 1)})
    return rows


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m svaga_ml.token_check")
    ap.add_argument("--gold", type=Path, help="gold folder from svaga_ml.etl (function pairs)")
    ap.add_argument("--trajectories", type=int, default=300, help="how many SWE-smith trajectories to sample")
    ap.add_argument("--trajectories-dataset", default="SWE-bench/SWE-smith-trajectories")
    ap.add_argument("--trajectories-split", default="tool",
                    help="dataset split; the Hub set has tool, xml and ticks, not train")
    ap.add_argument("--out", type=Path, default=None, help="write the markdown table and decision here")
    args = ap.parse_args(argv)

    texts: dict[str, list[str]] = {"trajectories": [], "function_pairs": []}
    if args.trajectories:
        from datasets import load_dataset

        stream = load_dataset(args.trajectories_dataset, split=args.trajectories_split, streaming=True)
        texts["trajectories"] = [trajectory_text(r) for r in stream.take(args.trajectories)]
    if args.gold:
        for f in sorted(args.gold.glob("gold_*.jsonl")):
            for line in f.read_text(encoding="utf-8").splitlines():
                ex = json.loads(line)
                texts["function_pairs"].append(ex["system"] + "\n" + ex["prompt"] + "\n" + ex["target"])

    from transformers import AutoTokenizer

    rows = measure(texts, AutoTokenizer.from_pretrained)
    md = table(rows) + f"\n\nDecision by the plan's rule: **{decide(rows)}**\n"
    print(md)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(md, encoding="utf-8")
        args.out.with_suffix(".json").write_text(json.dumps(rows, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
