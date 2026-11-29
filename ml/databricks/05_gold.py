# Databricks notebook source
# MAGIC %md
# MAGIC # 05 Gold: dedup, repo-disjoint splits, prompt/target pairs, frozen manifest
# MAGIC
# MAGIC Week 2 (AR). Dedup first, then split by repository (no repo in more than one split), then build each
# MAGIC example with the runtime repair prompt (`repair_service.core.build_prompt`) so training matches serving.
# MAGIC The manifest hash goes into every MLflow training run. After the manifest is frozen, never rerun this
# MAGIC notebook with different inputs: a new manifest is a new dataset version.

# COMMAND ----------

# MAGIC %pip install -q pydantic>=2
# MAGIC %restart_python

# COMMAND ----------

import json
import os
import sys

sys.path.insert(0, os.path.abspath(".."))  # ml/
sys.path.insert(0, os.path.abspath("../repair_api"))  # repair_service
sys.path.insert(0, os.path.abspath("../../contracts"))  # svaga_contracts

import pandas as pd  # noqa: E402

from svaga_ml.etl import Exclusion, SilverRow, build_gold, manifest  # noqa: E402

silver = spark.table("svaga.silver.function_pairs").toPandas()  # noqa: F821
rows = [SilverRow(**{**r, "fail_to_pass": json.loads(r["fail_to_pass"])}) for r in silver.to_dict("records")]
prior = [Exclusion(**r) for r in spark.table("svaga.silver.exclusions").toPandas().to_dict("records")]  # noqa: F821
bronze_manifest = json.loads(spark.table("svaga.bronze.manifests").orderBy("manifest").collect()[-1]["manifest"])  # noqa: F821

splits, excluded = build_gold(rows)
m = manifest(splits, prior + excluded, {"bronze": bronze_manifest})
print(json.dumps({k: m[k] for k in ("splits", "exclusions", "manifest_sha256")}, indent=2))

# COMMAND ----------

spark.sql("CREATE SCHEMA IF NOT EXISTS svaga.gold")  # noqa: F821
for name, examples in splits.items():
    spark.createDataFrame(pd.DataFrame(examples)).write.mode("overwrite").option(  # noqa: F821
        "overwriteSchema", "true").saveAsTable(f"svaga.gold.repair_{name}")
spark.createDataFrame([{"manifest_sha256": m["manifest_sha256"], "manifest": json.dumps(m)}]).write.mode(  # noqa: F821
    "append").saveAsTable("svaga.gold.manifests")
# Export for training on the GPU machines (plan DMP: gold tables and manifests also go to the course Drive).
os.makedirs("/Volumes/svaga/silver/files/gold", exist_ok=True)
for name, examples in splits.items():
    pd.DataFrame(examples).to_json(f"/Volumes/svaga/silver/files/gold/gold_{name}.jsonl", orient="records", lines=True)
with open("/Volumes/svaga/silver/files/gold/gold_manifest.json", "w") as f:
    json.dump(m, f, indent=2)
