# Databricks notebook source
# MAGIC %md
# MAGIC # 02 Training-format check: trajectories vs function pairs
# MAGIC
# MAGIC Decides the training format (plan: decide by Nov 17). For each of the 5 candidate models, measure what
# MAGIC share of samples fits inside the model's context, for both formats:
# MAGIC - **Trajectories**: SWE-smith agent sessions (multi-turn).
# MAGIC - **Function pairs**: the repair prompt built from a SWE-smith-py bug patch (approximated here by the
# MAGIC   patch text plus the repair instructions; full function bodies come with week-2 extraction).
# MAGIC
# MAGIC Rule from the plan: if most trajectories fit every model (8K was CodeGemma's limit; it was replaced by Seed-Coder), use
# MAGIC trajectories; otherwise use function pairs. Record the result in docs/ml/training-format-decision.md.
# MAGIC
# MAGIC Gated models (Llama) need a Hugging Face token in a Databricks secret: scope `svaga`, key `hf_token`.

# COMMAND ----------

# MAGIC %pip install -q transformers==4.* datasets==3.* huggingface_hub sentencepiece
# MAGIC %restart_python

# COMMAND ----------

import json

import pandas as pd
from datasets import load_dataset
from huggingface_hub import login
from transformers import AutoTokenizer

try:
    login(token=dbutils.secrets.get("svaga", "hf_token"))  # noqa: F821
except Exception as e:  # ungated models still work without it
    print("no HF token secret:", e)

dbutils.widgets.text("trajectories_dataset", "SWE-bench/SWE-smith-trajectories")  # noqa: F821
dbutils.widgets.text("sample_size", "300")  # noqa: F821
TRAJ_DATASET = dbutils.widgets.get("trajectories_dataset")  # noqa: F821
N = int(dbutils.widgets.get("sample_size"))  # noqa: F821

MODELS = {
    "Qwen2.5-Coder-7B-Instruct": ("Qwen/Qwen2.5-Coder-7B-Instruct", 32_768),
    "DeepSeek-Coder-6.7B-Instruct": ("deepseek-ai/deepseek-coder-6.7b-instruct", 16_384),
    "Granite-3.3-8B-Instruct": ("ibm-granite/granite-3.3-8b-instruct", 131_072),
    "Llama-3.1-8B-Instruct": ("meta-llama/Llama-3.1-8B-Instruct", 131_072),
    "Seed-Coder-8B-Instruct": ("ByteDance-Seed/Seed-Coder-8B-Instruct", 32_768),
}
TRAIN_LIMITS = [4_096, 8_192, 16_384]  # what QLoRA on a 24 GB 4090 can realistically train at

# COMMAND ----------

def trajectory_text(row) -> str:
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


traj_rows = list(load_dataset(TRAJ_DATASET, split="train", streaming=True).take(N))
traj_texts = [trajectory_text(r) for r in traj_rows]
print(len(traj_texts), "trajectories; columns:", list(traj_rows[0].keys()) if traj_rows else [])

bronze = spark.table("svaga.bronze.swe_smith_py_sample").toPandas()  # noqa: F821
REPAIR_INSTRUCTIONS = "You are the repair agent of SVAGA. Fix the failing function. " * 8  # ~ prompt overhead
pair_texts = [REPAIR_INSTRUCTIONS + p + "\n" + p for p in bronze["patch"]]  # buggy context in + fixed out
print(len(pair_texts), "function-pair approximations")

# COMMAND ----------

rows = []
for name, (repo, ctx) in MODELS.items():
    try:
        tok = AutoTokenizer.from_pretrained(repo)
    except Exception as e:
        print(f"skip {name}: {e}")
        continue
    for fmt, texts in (("trajectories", traj_texts), ("function_pairs", pair_texts)):
        lengths = pd.Series([len(tok(t, add_special_tokens=False)["input_ids"]) for t in texts])
        row = {"model": name, "context": ctx, "format": fmt, "n": len(lengths),
               "p50": int(lengths.median()), "p90": int(lengths.quantile(0.9)), "max": int(lengths.max()),
               "fits_context_pct": round(100 * (lengths <= ctx).mean(), 1)}
        for lim in TRAIN_LIMITS:
            row[f"fits_{lim // 1024}k_pct"] = round(100 * (lengths <= min(lim, ctx)).mean(), 1)
        rows.append(row)

result = pd.DataFrame(rows)
display(result)  # noqa: F821
spark.createDataFrame(result).write.mode("overwrite").saveAsTable("svaga.bronze.format_check")  # noqa: F821

# COMMAND ----------

# MAGIC %md
# MAGIC Read the table: for each model, the `fits_8k_pct` of trajectories is the number that matters, because
# MAGIC The training GPU's memory caps training length; the smoke run sets it. Copy the table into
# MAGIC docs/ml/training-format-decision.md and write the decision there.
