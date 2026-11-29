# Training-format decision (AR, due Tue Nov 17)

Decision: **function pairs**

300 `tool`-split trajectories from `SWE-bench/SWE-smith-trajectories` (the Hub set has `tool`, `xml`, and `ticks`, not `train`). At most 10.3% fit in 8K tokens, below the 50% rule, so trajectories are out. Llama's trajectory tokenizer was gated and was not measured; the 8K rate is already this low on the open tokenizers. CodeGemma was dropped because Google did not approve access, and Seed-Coder-8B-Instruct (MIT, ungated, 32K context) replaced it. Seed-Coder-8B-Instruct fits 3072 (12.32 GB) and runs out of memory at 4096; all five models must use the same length, so the shared `max_len` is 3072. Function-pair lengths are filled in after the gold ETL.

## Inputs

1. `ml/databricks/02_token_length_check.py`: share of samples that fit each model's context, per format.
2. `ml/training/qlora_smoke.py`: peak GPU memory and throughput on the RTX 4090 at 2K, 4K and 8K tokens.

## Token lengths (paste the notebook table)

| Model | Context | Format | p50 | p90 | fits 8K % | fits context % |
| --- | --- | --- | --- | --- | --- | --- |
| Qwen2.5-Coder-7B | 32K | trajectories (n=300, tool) | 16609 | 35109 | 10.3 | 89.0 |
| DeepSeek-Coder-6.7B | 16K | trajectories (n=300, tool) | 20453 | 44040 | 4.7 | 36.0 |
| Granite-3.3-8B | 128K | trajectories (n=300, tool) | 18582 | 39276 | 7.7 | 99.7 |
| Llama-3.1-8B | 128K | trajectories | gated, not measured | | | |
| CodeGemma-7B | 8K | trajectories | replaced, not measured | | | |

## Smoke run (RTX 5080 Laptop, 15.92 GB, capped at 15.12 GB)

`qlora_smoke.py` on `Qwen/Qwen2.5-Coder-7B-Instruct`, 4-bit, LoRA r=16, 20 steps. A length counts only if it stays under 95% of the card. Every tested length fit. The longest, 4096, peaked at 13.42 GB.

| Model | Seq len | Fits | Peak GB | Tokens/s |
| --- | --- | --- | --- | --- |
| Qwen2.5-Coder-7B-Instruct | 1024 | yes | 7.58 | 686.1 |
| Qwen2.5-Coder-7B-Instruct | 2048 | yes | 9.53 | 755.1 |
| Qwen2.5-Coder-7B-Instruct | 3072 | yes | 11.47 | 736.6 |
| Qwen2.5-Coder-7B-Instruct | 4096 | yes | 13.42 | 732.7 |
| granite-3.3-8b-instruct | 3072 | yes | 7.48 | 590.7 |
| granite-3.3-8b-instruct | 4096 | yes | 8.38 | 581.9 |
| deepseek-coder-6.7b-instruct | 3072 | yes | 6.06 | 747.4 |
| deepseek-coder-6.7b-instruct | 4096 | yes | 6.72 | 731.1 |
| Llama-3.1-8B-Instruct | 3072 | yes | 10.99 | 688.1 |
| Llama-3.1-8B-Instruct | 4096 | yes | 12.72 | 679.8 |
| Seed-Coder-8B-Instruct | 3072 | yes | 12.32 | 683.2 |
| Seed-Coder-8B-Instruct | 4096 | no | - | - |

`ml/training/configs/repair_qlora.json` uses `max_len` 3072 for all five models. Seed-Coder-8B-Instruct fits 3072 (12.32 GB) and runs out of memory at 4096; all five models must use the same length. 8192 was not measured. CodeGemma was dropped because Google did not approve access, and Seed-Coder-8B-Instruct (MIT, ungated, 32K context) replaced it.

## Rule

- If most trajectories fit within 8K for every model (the limit that applied when CodeGemma was a candidate) and 8K trains on the GPU: trajectories.
- Otherwise: function pairs (single-function SWE-smith-py instances with AST-extracted bodies).
- Use exactly one format for all 5 models. Mixing formats breaks the one-dataset rule.
- The repair prompt in `ml/repair_api/repair_service/core.py` must match the chosen training format.

## Match the runtime repair prompt (whichever format wins)

At runtime the repair agent receives, in the prompt format of `ml/repair_api/repair_service/core.py`:
the failed check, failing tests, error output plus the backend server traceback, the files it may change,
and read-only context files (the contract, the tests, `db.py`, `main.py`). Training examples should use
the same layout, or the fine-tuned model will not learn to use the traceback and the context.

- Function pairs: also extract the rest of the buggy function's file (imports, neighbouring functions)
  as read-only context. In live run mvp3 the right fix needed another file (`db.py`) to be understood.
- Expected transfer: SWE-smith bugs are single-function mutations in mature libraries. SVAGA's live
  failures so far were a wrong status code (close to SWE-smith), psycopg misuse (partly) and a
  cross-file row-format mismatch (far). Report this gap as a limitation, measured by the snapshot experiment.

## Decision and why

Function pairs. Fewer than half of the sampled trajectories fit in 8K on every open tokenizer, so the plan's rule selects function pairs for all five models. Full table: `docs/ml/token_check.md`. Shared `max_len` is 3072. Seed-Coder-8B-Instruct fits 3072 (12.32 GB) and runs out of memory at 4096; all five models must use the same length.
