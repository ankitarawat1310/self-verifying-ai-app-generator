"""QLoRA fine-tune of one candidate repair model on the frozen gold split (plan: 5 training runs).

Every run uses the same config file, data subset and seed, and logs to MLflow (Databricks tracking when
MLFLOW_TRACKING_URI=databricks): gold manifest hash, base checkpoint revision, adapter config, seed, GPU hours.

    pip install -e "ml[train]" -e ml/repair_api -e contracts
    python ml/training/train_repair.py --model qwen2.5-coder-7b --gold data/swe_smith_gold \
        --config ml/training/configs/repair_qlora.json --out adapters/qwen2.5-coder-7b

Pause and continue: --stop-after-epoch 1 trains one epoch, writes a full checkpoint and adapters/<model>/
adapter-epoch1, and stops; running the same command again continues into epoch 2 from that checkpoint.
progress.json in the output folder records epoch times, the pinned base revision and the MLflow run.

Set the config's max_len from qlora_smoke.py on the training GPU (the longest length that fits), and use the
same value for ALL five models (equal settings keep the comparison fair). The process is capped at
vram_fraction of the card, so a run that does not fit fails instead of spilling into system RAM on Windows.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # ml/ for svaga_ml

from svaga_ml.models import by_key  # noqa: E402
from svaga_ml.qlora import cap_gpu_memory, load_4bit, prepare  # noqa: E402
from svaga_ml.sft import collate, encode, supports_system_role  # noqa: E402


def load_jsonl(path: Path, limit: int | None, seed: int, balanced: bool = False) -> list[dict]:
    rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
    rows.sort(key=lambda r: r["instance_id"])  # same subset for every model
    random.Random(seed).shuffle(rows)
    if balanced and limit:
        return balanced_sample(rows, limit, seed)
    return rows[:limit] if limit else rows


def balanced_sample(rows: list[dict], limit: int, seed: int) -> list[dict]:
    """Take the same number of examples from every bug type (SWE-smith strategy); a type with fewer examples
    gives all it has and the rest is shared by the others. Without this, func_basic is about 60% of the gold
    data, while SVAGA's failures look more like removed conditions, removed assignments and changed operators.
    Still one dataset and the same subset for every model."""
    groups: dict[str, list[dict]] = {}
    for r in rows:
        groups.setdefault(r.get("strategy", "?"), []).append(r)
    chosen: list[dict] = []
    remaining = dict(groups)
    while remaining and len(chosen) < limit:
        share = max(1, (limit - len(chosen)) // len(remaining))
        for key in sorted(remaining):
            take = remaining[key][:share]
            chosen.extend(take[: limit - len(chosen)])
            remaining[key] = remaining[key][len(take):]
        remaining = {k: v for k, v in remaining.items() if v}
    random.Random(seed).shuffle(chosen)
    return chosen[:limit]


def latest_checkpoint(folder: Path) -> Path | None:
    """The newest Trainer checkpoint in folder (checkpoint-<step>), or None."""
    cks = [p for p in folder.glob("checkpoint-*") if p.name.split("-")[-1].isdigit()]
    return max(cks, key=lambda p: int(p.name.split("-")[-1])) if cks else None


def read_progress(out: Path) -> dict:
    f = out / "progress.json"
    return json.loads(f.read_text()) if f.exists() else {}


def write_progress(out: Path, progress: dict) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / "progress.json").write_text(json.dumps(progress, indent=2) + "\n")


def epoch_callback(out: Path, progress: dict, stop_after: int | None, save_adapter):
    """Times each epoch, keeps an adapter snapshot per epoch, and pauses after `stop_after` epochs with a full
    checkpoint (optimizer and scheduler included) so the next run continues exactly where this one stopped."""
    from transformers import TrainerCallback

    class EpochCallback(TrainerCallback):
        def on_epoch_begin(self, args, state, control, **kw):
            self.t0 = time.time()

        def on_epoch_end(self, args, state, control, **kw):
            epoch = round(state.epoch)
            secs = time.time() - getattr(self, "t0", time.time())
            progress.setdefault("epoch_seconds", {})[str(epoch)] = round(secs)
            progress["epochs_completed"] = epoch
            save_adapter(out / f"adapter-epoch{epoch}")
            if stop_after is not None and epoch >= stop_after and epoch < progress["epochs_planned"]:
                control.should_save = True  # full checkpoint at the epoch boundary
                control.should_training_stop = True
                progress["status"] = f"paused after epoch {epoch}"
            write_progress(out, progress)
            print(f"epoch {epoch} took {secs / 3600:.2f} h", flush=True)
            return control

    return EpochCallback()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True, help="candidate key, e.g. qwen2.5-coder-7b (see svaga_ml.models)")
    ap.add_argument("--revision", default=None, help="base checkpoint commit; default: the Hub's current commit, recorded")
    ap.add_argument("--gold", type=Path, required=True)
    ap.add_argument("--config", type=Path, default=Path(__file__).parent / "configs" / "repair_qlora.json")
    ap.add_argument("--seed", type=int, default=None, help="defaults to the config's first seed")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--stop-after-epoch", type=int, default=None,
                    help="pause after this many epochs (checkpointed); run again to continue")
    ap.add_argument("--max-steps", type=int, default=-1, help="smoke test: stop early")
    ap.add_argument("--experiment", default="/Shared/svaga/repair-finetunes")
    ap.add_argument("--init-adapter", type=Path, default=None,
                    help="continue training an existing LoRA adapter (e.g. adapters/seed-coder-8b/adapter-epoch1) "
                         "instead of starting a new one; the base model and revision must be the adapter's")
    args = ap.parse_args()

    import mlflow
    import torch
    from datasets import Dataset
    from peft import LoraConfig, get_peft_model
    from transformers import AutoTokenizer, Trainer, TrainingArguments

    cand = by_key(args.model)
    cfg = json.loads(args.config.read_text())
    progress = read_progress(args.out)
    if progress.get("status") == "finished":
        print(f"{cand.key}: already finished ({args.out / 'adapter'})")
        return
    if progress and progress.get("config") != cfg:
        raise SystemExit("the config changed since this run started; use a new --out folder")
    seed = progress.get("seed", args.seed if args.seed is not None else cfg["seeds"][0])
    revision = progress.get("base_revision") or args.revision
    if revision is None:
        from huggingface_hub import HfApi

        revision = HfApi().model_info(cand.hf_id).sha  # pin and record (DMP: base checkpoint revision)
    manifest = json.loads((args.gold / "gold_manifest.json").read_text())
    if progress and progress.get("gold_manifest_sha256") != manifest["manifest_sha256"]:
        raise SystemExit("the gold data changed since this run started; use a new --out folder")
    max_len = min(cfg["max_len"], cand.context)
    torch.manual_seed(seed)

    tok = AutoTokenizer.from_pretrained(cand.hf_id, revision=revision)
    if tok.pad_token_id is None:
        tok.pad_token = tok.eos_token
    sys_role = supports_system_role(tok)

    def encoded(split: str, limit: int) -> tuple[list[dict], int]:
        # Training data is balanced by bug type; validation keeps the natural mix (an unbiased loss).
        rows = load_jsonl(args.gold / f"gold_{split}.jsonl", limit, seed,
                          balanced=split == "train" and cfg.get("sampling") == "balanced_by_strategy")
        if split == "train":
            from collections import Counter

            progress_counts.update(Counter(r.get("strategy", "?") for r in rows))
        enc = [e for e in (encode(tok, r, max_len, sys_role) for r in rows) if e is not None]
        return enc, len(rows) - len(enc)

    progress_counts: dict[str, int] = {}
    train, train_skipped = encoded("train", cfg["train_subset"])
    print("training examples by bug type:", dict(sorted(progress_counts.items(), key=lambda kv: -kv[1])))
    val, val_skipped = encoded("val", cfg["val_subset"])
    print(f"{cand.key}: {len(train)} train ({train_skipped} too long), {len(val)} val ({val_skipped} too long)")

    cap_gpu_memory(cfg.get("vram_fraction", 0.95))  # fail on out-of-memory instead of spilling to system RAM
    model, load_info = load_4bit(cand.hf_id, revision)
    model = prepare(model, upcast=cfg.get("upcast_fp32", False))
    lora = LoraConfig(r=cfg["lora_r"], lora_alpha=cfg["lora_alpha"], lora_dropout=cfg["lora_dropout"],
                      target_modules=cfg["target_modules"], task_type="CAUSAL_LM")
    if args.init_adapter:
        from peft import PeftModel

        # Seed v2: keep what the SWE-smith fine-tune learned and train the same adapter further on SVAGA bugs.
        model = PeftModel.from_pretrained(model, str(args.init_adapter), is_trainable=True)
    else:
        model = get_peft_model(model, lora)

    def collator(batch):
        out = collate(batch, tok.pad_token_id)
        return {k: torch.tensor(v) for k, v in out.items()}

    def save_adapter(folder: Path) -> None:
        model.save_pretrained(str(folder))
        tok.save_pretrained(str(folder))

    # The schedule always spans the configured epochs (cosine over 2 epochs), even when pausing after epoch 1,
    # so continuing later gives exactly the run that would have happened without the pause.
    targs = TrainingArguments(
        output_dir=str(args.out / "checkpoints"), num_train_epochs=cfg["epochs"], max_steps=args.max_steps,
        per_device_train_batch_size=cfg["per_device_batch_size"], per_device_eval_batch_size=1,
        gradient_accumulation_steps=cfg["gradient_accumulation_steps"], learning_rate=cfg["learning_rate"],
        lr_scheduler_type=cfg["lr_scheduler"], warmup_steps=cfg["warmup_ratio"], weight_decay=cfg["weight_decay"],
        max_grad_norm=cfg["max_grad_norm"], bf16=True, logging_steps=10, eval_strategy="steps",
        eval_steps=cfg["eval_steps"], save_steps=cfg["save_steps"], save_total_limit=2, seed=seed,
        gradient_checkpointing=True, report_to=["mlflow"], run_name=f"{cand.key}-seed{seed}",
        remove_unused_columns=False,
    )
    if not progress:
        progress = {"candidate": cand.key, "base_model": cand.hf_id, "base_revision": revision, "seed": seed,
                    "init_adapter": str(args.init_adapter) if args.init_adapter else None,
                    "gold_manifest_sha256": manifest["manifest_sha256"], "config": cfg,
                    "epochs_planned": cfg["epochs"], "epochs_completed": 0, "status": "running",
                    "train_strategies": progress_counts}
    progress["status"] = "running"
    write_progress(args.out, progress)
    resume = latest_checkpoint(args.out / "checkpoints")

    mlflow.set_experiment(args.experiment)
    # Reuse the MLflow run only when continuing from a checkpoint; a run that crashed before its first
    # checkpoint starts over, and its params (example counts etc.) may differ, which MLflow refuses to overwrite.
    run_id = progress.get("mlflow_run_id") if resume else None
    with (mlflow.start_run(run_id=run_id) if run_id else mlflow.start_run(run_name=f"{cand.key}-seed{seed}")):
        progress["mlflow_run_id"] = mlflow.active_run().info.run_id
        write_progress(args.out, progress)
        if resume is None:
            mlflow.log_params({
                "candidate": cand.key, "base_model": cand.hf_id, "base_revision": revision,
                "gold_manifest_sha256": manifest["manifest_sha256"], "format": manifest["format"], "seed": seed,
                "max_len": max_len, "train_examples": len(train), "val_examples": len(val),
                "train_skipped_too_long": train_skipped, "system_role": sys_role,
                "init_adapter": str(args.init_adapter) if args.init_adapter else "none",
                "gpu": torch.cuda.get_device_name(0), **{k: str(v) for k, v in load_info.items()},
            })
            mlflow.log_dict(cfg, "config.json")
            mlflow.log_dict(manifest, "gold_manifest.json")
            mlflow.log_dict(progress_counts, "train_strategies.json")
        trainer = Trainer(model=model, args=targs, train_dataset=Dataset.from_list(train),
                          eval_dataset=Dataset.from_list(val), data_collator=collator,
                          callbacks=[epoch_callback(args.out, progress, args.stop_after_epoch, save_adapter)])
        start = time.time()
        print(f"{cand.key}: {'continuing from ' + resume.name if resume else 'starting'}", flush=True)
        trainer.train(resume_from_checkpoint=str(resume) if resume else None)
        progress["gpu_hours"] = round(progress.get("gpu_hours", 0) + (time.time() - start) / 3600, 3)
        metrics = trainer.evaluate()
        done = progress["epochs_completed"]
        mlflow.log_metrics({f"eval_loss_epoch{done}": metrics.get("eval_loss", 0.0), "gpu_hours": progress["gpu_hours"],
                            "peak_gpu_gb": round(torch.cuda.max_memory_allocated() / 2**30, 2)})
        save_adapter(args.out / "adapter")  # always the latest completed epoch
        finished = done >= progress["epochs_planned"] or args.max_steps > 0
        progress.update(status="finished" if finished else progress["status"], eval_loss=metrics.get("eval_loss"))
        write_progress(args.out, progress)
        (args.out / "run.json").write_text(json.dumps({
            k: progress.get(k) for k in ("candidate", "base_model", "base_revision", "seed", "gold_manifest_sha256",
                                         "gpu_hours", "eval_loss", "mlflow_run_id", "epochs_completed", "status")
        }, indent=2))
        if finished:
            mlflow.log_artifacts(str(args.out / "adapter"), artifact_path="adapter")
    per_epoch = progress.get("epoch_seconds", {})
    print(f"{cand.key}: {progress['status']}, epochs {done}/{progress['epochs_planned']}, "
          f"{progress['gpu_hours']:.2f} GPU hours so far")
    if not finished and per_epoch:
        last = list(per_epoch.values())[-1]
        print(f"the next epoch should take about {last / 3600:.1f} h; run the same command to continue")


if __name__ == "__main__":
    main()
