"""QLoRA smoke run: the longest training sample the GPU can handle, and how fast it trains.

All 5 models train at one max_len (a fair comparison), and examples longer than it are dropped. This run
trains a few steps at each length on random tokens (no dataset; the loss means nothing) and records peak
memory and speed. Gold examples are about 1,350 tokens at the median and 2,300 at p90, so 2048-3072 is the
target.

A length only counts as fitting if it stays on the card: the process is capped at --vram-fraction of GPU
memory, so on Windows it fails with out-of-memory instead of quietly spilling into system RAM and crawling.

    pip install -e "ml[train]"
    python ml/training/qlora_smoke.py --model Qwen/Qwen2.5-Coder-7B-Instruct
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # ml/ for svaga_ml

from svaga_ml.qlora import cap_gpu_memory, is_oom, load_4bit, prepare  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="Qwen/Qwen2.5-Coder-7B-Instruct")
    ap.add_argument("--revision", default=None, help="pin from docs/ml/data-pins.md")
    ap.add_argument("--steps", type=int, default=20)
    ap.add_argument("--seq-lens", type=int, nargs="+", default=[1024, 2048, 3072, 4096])
    ap.add_argument("--lora-r", type=int, default=16)
    ap.add_argument("--vram-fraction", type=float, default=0.95, help="cap on the share of GPU memory to use")
    ap.add_argument("--upcast", action="store_true", help="peft's fp32 upcast of embeddings (uses more memory)")
    ap.add_argument("--experiment", default="/Shared/svaga/qlora-smoke")
    args = ap.parse_args()

    import mlflow
    import torch
    from peft import LoraConfig, get_peft_model

    assert torch.cuda.is_available(), "needs a CUDA GPU"
    total = cap_gpu_memory(args.vram_fraction)
    model, load_info = load_4bit(args.model, args.revision)
    model = prepare(model, upcast=args.upcast)
    lora = LoraConfig(r=args.lora_r, lora_alpha=2 * args.lora_r, lora_dropout=0.05, task_type="CAUSAL_LM",
                      target_modules="all-linear")
    model = get_peft_model(model, lora)
    model.config.use_cache = False
    # Training mode: Hugging Face skips gradient checkpointing in eval mode (the default after loading), and
    # without it every layer keeps its activations. The first two smoke runs measured that by mistake.
    model.train()
    opt = torch.optim.AdamW([p for p in model.parameters() if p.requires_grad], lr=1e-4)
    vocab = model.config.vocab_size
    gpu = {"gpu": torch.cuda.get_device_name(0), "vram_gb": round(total / 2**30, 2),
           "cap_gb": round(total * args.vram_fraction / 2**30, 2), "upcast": args.upcast,
           "allocated_before_training_gb": round(torch.cuda.memory_allocated() / 2**30, 2), **load_info}
    print(json.dumps(gpu), flush=True)

    mlflow.set_experiment(args.experiment)
    results = []
    with mlflow.start_run(run_name=f"smoke-{args.model.split('/')[-1]}"):
        mlflow.log_params({"model": args.model, "revision": args.revision or "unpinned", "lora_r": args.lora_r,
                           "steps": args.steps, **{k: str(v) for k, v in gpu.items()}})
        for seq in args.seq_lens:
            torch.cuda.empty_cache()
            torch.cuda.reset_peak_memory_stats()
            try:
                start = time.time()
                for step in range(args.steps):
                    ids = torch.randint(0, vocab, (1, seq), device="cuda")
                    loss = model(input_ids=ids, labels=ids).loss
                    loss.backward()
                    opt.step()
                    opt.zero_grad(set_to_none=True)
                    if step == 0 or (step + 1) % 10 == 0:
                        print(f"seq {seq} step {step + 1}/{args.steps} ({time.time() - start:.0f} s)", flush=True)
                torch.cuda.synchronize()
                secs = time.time() - start
                row = {"seq_len": seq, "fits": True, "peak_gb": round(torch.cuda.max_memory_allocated() / 2**30, 2),
                       "tokens_per_s": round(args.steps * seq / secs, 1), "sec_per_step": round(secs / args.steps, 2)}
            except Exception as exc:
                if not is_oom(exc):
                    raise
                row = {"seq_len": seq, "fits": False, "peak_gb": None, "tokens_per_s": None, "sec_per_step": None}
            results.append(row)
            print(json.dumps(row), flush=True)
            if row["fits"]:
                mlflow.log_metrics({f"peak_gb_{seq}": row["peak_gb"], f"tokens_per_s_{seq}": row["tokens_per_s"]})
            else:
                mlflow.log_metric(f"oom_{seq}", 1)
                # Longer lengths cannot fit either, and after a CUDA OOM this process may not allocate again.
                for longer in args.seq_lens[args.seq_lens.index(seq) + 1:]:
                    results.append({"seq_len": longer, "fits": False, "peak_gb": None, "tokens_per_s": None,
                                    "sec_per_step": None})
                    mlflow.log_metric(f"oom_{longer}", 1)
                break
        mlflow.log_dict({"gpu": gpu, "results": results}, "smoke_results.json")
    fitting = [r["seq_len"] for r in results if r["fits"]]
    print("\nCopy this table into docs/ml/training-format-decision.md:")
    print("| Model | Seq len | Fits | Peak GB | Tokens/s |\n| --- | --- | --- | --- | --- |")
    for r in results:
        print(f"| {args.model.split('/')[-1]} | {r['seq_len']} | {'yes' if r['fits'] else 'no'} | "
              f"{r['peak_gb'] or '-'} | {r['tokens_per_s'] or '-'} |")
    print(f"\nLongest length that fits: {max(fitting) if fitting else 'none'} "
          f"(GPU {gpu['gpu']}, {gpu['vram_gb']} GB, capped at {gpu['cap_gb']} GB)")


if __name__ == "__main__":
    main()
