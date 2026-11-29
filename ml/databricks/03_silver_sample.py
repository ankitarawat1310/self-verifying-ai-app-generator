# Databricks notebook source
# MAGIC %md
# MAGIC # 03 Silver transform (function-pairs route), on the week-1 sample
# MAGIC
# MAGIC For each bronze row: bug strategy, files and hunks touched, functions changed, single-function flag,
# MAGIC and the fix patch (the reversed bug patch). Week 2 adds repo checkout at the pinned commit and AST
# MAGIC extraction of the full buggy and fixed function bodies, then dedup and the repo-disjoint split.
# MAGIC
# MAGIC Requires the repo's `ml/` folder to be available in the workspace (Databricks Repos / Git folder),
# MAGIC so `svaga_ml` can be imported.

# COMMAND ----------

import os
import sys

sys.path.insert(0, os.path.abspath(".."))  # ml/ folder when run from ml/databricks in a Git folder

from svaga_ml.patches import patch_stats, reverse_diff  # noqa: E402

bronze = spark.table("svaga.bronze.swe_smith_py_sample").toPandas()  # noqa: F821

rows = []
for r in bronze.itertuples():
    s = patch_stats(r.instance_id, r.patch)
    rows.append({
        "instance_id": r.instance_id,
        "repo": r.repo,
        "strategy": s.strategy,
        "files_changed": s.files_changed,
        "hunks": s.hunks,
        "functions": ",".join(s.functions),
        "single_function": s.single_function,
        "bug_patch": r.patch,
        "fix_patch": reverse_diff(r.patch),
        "fail_to_pass": r.fail_to_pass,
    })

import pandas as pd  # noqa: E402

silver = pd.DataFrame(rows)
spark.sql("CREATE SCHEMA IF NOT EXISTS svaga.silver")  # noqa: F821
spark.createDataFrame(silver).write.mode("overwrite").option("overwriteSchema", "true").saveAsTable(  # noqa: F821
    "svaga.silver.swe_smith_py_sample"
)

# COMMAND ----------

# Statistics for the report (chapter 3) and the format decision.
print("rows:", len(silver))
print("single-function share:", round(100 * silver.single_function.mean(), 1), "%")
display(silver.groupby("strategy").agg(n=("instance_id", "count"), single=("single_function", "mean")).reset_index())  # noqa: F821
display(silver.groupby("repo").size().sort_values(ascending=False).head(20).rename("rows").reset_index())  # noqa: F821
