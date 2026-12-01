# Databricks notebook source
# MAGIC %md
# MAGIC # 01 Bronze load: SWE-smith-py sample
# MAGIC
# MAGIC Week 1 (MVP): load a small sample of SWE-smith-py into a bronze Delta table and record the exact
# MAGIC dataset revision, so every later step can point at the same data.
# MAGIC
# MAGIC Owner: AR. Runs on Databricks (Free Edition, serverless). Import this file into the workspace as a notebook.

# COMMAND ----------

# MAGIC %pip install -q datasets==3.* huggingface_hub
# MAGIC %restart_python

# COMMAND ----------

import json
from datetime import UTC, datetime

from datasets import load_dataset
from huggingface_hub import HfApi

DATASET = "SWE-bench/SWE-smith-py"
dbutils.widgets.text("sample_size", "200")  # noqa: F821  0 = the full dataset (week 2)
SAMPLE_SIZE = int(dbutils.widgets.get("sample_size"))  # noqa: F821
CATALOG = "svaga"
SCHEMA = "bronze"
TABLE = f"{CATALOG}.{SCHEMA}." + ("swe_smith_py" if SAMPLE_SIZE == 0 else "swe_smith_py_sample")

# Pin: record the commit sha of the dataset at load time. Every later notebook reads it from the manifest.
info = HfApi().dataset_info(DATASET)
REVISION = "77cab9055d42ab4a5c25c89a8f937096db13558e"  # pinned (docs/ml/data-pins.md); was: info.sha
print("dataset", DATASET, "revision", REVISION)

# COMMAND ----------

# Streaming avoids downloading all ~5 GB for a 200-row sample.
stream = load_dataset(DATASET, split="train", streaming=True, revision=REVISION)
rows = []
for i, r in enumerate(stream):
    if SAMPLE_SIZE and i >= SAMPLE_SIZE:
        break
    rows.append(
        {
            "instance_id": r["instance_id"],
            "repo": r["repo"],
            "patch": r["patch"],
            "fail_to_pass": json.dumps(r["FAIL_TO_PASS"]),
            "pass_to_pass_count": len(r["PASS_TO_PASS"]),
            "problem_statement": r["problem_statement"],
            "image_name": r["image_name"],
        }
    )
print(len(rows), "rows")

# COMMAND ----------

spark.sql(f"CREATE CATALOG IF NOT EXISTS {CATALOG}")  # noqa: F821
spark.sql(f"CREATE SCHEMA IF NOT EXISTS {CATALOG}.{SCHEMA}")  # noqa: F821
df = spark.createDataFrame(rows)  # noqa: F821
df.write.mode("overwrite").option("overwriteSchema", "true").saveAsTable(TABLE)
display(spark.table(TABLE).limit(5))  # noqa: F821

# COMMAND ----------

manifest = {
    "dataset": DATASET,
    "revision": REVISION,
    "license": "MIT",
    "table": TABLE,
    "rows": len(rows),
    "loaded_at": datetime.now(UTC).isoformat(),
}
spark.createDataFrame([{"manifest": json.dumps(manifest)}]).write.mode("append").saveAsTable(  # noqa: F821
    f"{CATALOG}.{SCHEMA}.manifests"
)
print(json.dumps(manifest, indent=2))
