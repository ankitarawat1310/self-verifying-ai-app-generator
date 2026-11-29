# Data and model pins (AR)

Fill in each revision the first time the asset is loaded, then never change it without a new row.
Every MLflow run must reference the revisions in this file.

## Datasets

| Asset | Hugging Face id | License | Revision (commit sha) | Loaded on | Use |
| --- | --- | --- | --- | --- | --- |
| SWE-smith task instances (Python) | `SWE-bench/SWE-smith-py` | MIT | `77cab9055d42ab4a5c25c89a8f937096db13558e` | 2026-11-16 | Training, function pairs |
| SWE-smith trajectories | `SWE-bench/SWE-smith-trajectories` (AR's notes link `john-b-yang/SWE-smith-trajectories`; confirm which is current) | check dataset card | | | Training, if trajectories win |
| FullStack-Bench | `luzimu/FullStack-Bench` | Apache-2.0 | | | Evaluation only |
| HumanEvalPack (HumanEvalFix, Python) | `bigcode/humanevalpack` | check dataset card | | | Evaluation only (optional) |
| BaxBench | `LogicStar/BaxBench` | check dataset card | | | Stretch evaluation only |

Only one SWE-smith format is used for training. Mixing both breaks the one-dataset rule.

## Base checkpoints

| Model | Hugging Face id | License | Context | Revision |
| --- | --- | --- | --- | --- |
| Qwen2.5-Coder-7B-Instruct | `Qwen/Qwen2.5-Coder-7B-Instruct` | Apache-2.0 | 32K | `c03e6d358207e414f1eca0bb1891e29f1db0e242` |
| DeepSeek-Coder-6.7B-Instruct | `deepseek-ai/deepseek-coder-6.7b-instruct` | DeepSeek license | 16K | `e5d64addd26a6a1db0f9b863abf6ee3141936807` |
| Granite-3.3-8B-Instruct | `ibm-granite/granite-3.3-8b-instruct` | Apache-2.0 | 128K | `51dd4bc2ade4059a6bd87649d68aa11e4fb2529b` |
| Llama-3.1-8B-Instruct | `meta-llama/Llama-3.1-8B-Instruct` | Llama 3.1 license (gated) | 128K | `0e9e39f249a16976918f6564b8830bc894c89659` |
| Seed-Coder-8B-Instruct | `ByteDance-Seed/Seed-Coder-8B-Instruct` | MIT | 32K | `1c5af72afa21c22c9272a0b60a3a404195e88fcd` (replaced CodeGemma-7B-IT, not approved) |

Licenses for the DeepSeek and Llama models need accepting on Hugging Face before download.
Check each model card for the exact terms before training; this table is a starting point, not legal advice.
