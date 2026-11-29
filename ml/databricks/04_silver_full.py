# Databricks notebook source
# MAGIC %md
# MAGIC # 04 Silver (full): single-function bug pairs from SWE-smith-py
# MAGIC
# MAGIC Week 2 (AR). For every bronze instance: keep single-function bugs, check out the SWE-smith mirror repo
# MAGIC at its pinned commit, apply the bug patch, and extract the buggy and fixed function with the AST, plus an
# MAGIC outline of the rest of the file. Every dropped instance is kept in `silver.exclusions` with its reason.
# MAGIC
# MAGIC Uses `svaga_ml.etl` (the repo's `ml/` folder as a Git folder), the same code as the local run
# MAGIC `python -m svaga_ml.etl`, so both give identical rows.
# MAGIC
# MAGIC **Network:** checkouts need github.com. If the workspace cannot reach it (Free Edition serverless egress
# MAGIC can be restricted), run `python -m svaga_ml.etl --jsonl bronze.jsonl` on a team machine, upload
# MAGIC `silver.jsonl` and `exclusions.jsonl` to the Volume below, and run only the last cell.

# COMMAND ----------

import json
import os
import sys
from dataclasses import asdict

sys.path.insert(0, os.path.abspath(".."))

from svaga_ml.etl import build_silver, git_reader  # noqa: E402

dbutils.widgets.text("bronze_table", "svaga.bronze.swe_smith_py")  # noqa: F821
dbutils.widgets.text("volume", "/Volumes/svaga/silver/files")  # noqa: F821
BRONZE = dbutils.widgets.get("bronze_table")  # noqa: F821
VOLUME = dbutils.widgets.get("volume")  # noqa: F821
spark.sql("CREATE SCHEMA IF NOT EXISTS svaga.silver")  # noqa: F821
spark.sql("CREATE VOLUME IF NOT EXISTS svaga.silver.files")  # noqa: F821

# COMMAND ----------

bronze = spark.table(BRONZE).toPandas()  # noqa: F821
instances = [{"instance_id": r.instance_id, "repo": r.repo, "patch": r.patch, "FAIL_TO_PASS": r.fail_to_pass,
              "problem_statement": r.problem_statement} for r in bronze.itertuples()]
rows, excluded = build_silver(instances, git_reader("/tmp/svaga_repos"))
print(len(rows), "pairs,", len(excluded), "excluded")
with open(f"{VOLUME}/silver.jsonl", "w") as f:
    f.writelines(json.dumps(asdict(r)) + "\n" for r in rows)
with open(f"{VOLUME}/exclusions.jsonl", "w") as f:
    f.writelines(json.dumps(asdict(e)) + "\n" for e in excluded)

# COMMAND ----------

# Load silver (from this run or from an uploaded local run) into Delta tables.
import pandas as pd  # noqa: E402

silver = pd.read_json(f"{VOLUME}/silver.jsonl", lines=True)
exclusions = pd.read_json(f"{VOLUME}/exclusions.jsonl", lines=True)
silver["fail_to_pass"] = silver["fail_to_pass"].apply(json.dumps)
spark.createDataFrame(silver).write.mode("overwrite").option("overwriteSchema", "true").saveAsTable(  # noqa: F821
    "svaga.silver.function_pairs")
spark.createDataFrame(exclusions).write.mode("overwrite").option("overwriteSchema", "true").saveAsTable(  # noqa: F821
    "svaga.silver.exclusions")
display(exclusions.assign(reason=exclusions.reason.str.replace(r"\(.*\)|: .*", "", regex=True))  # noqa: F821
        .groupby("reason").size().rename("instances").reset_index())
display(silver.groupby("strategy").size().rename("pairs").reset_index())  # noqa: F821
