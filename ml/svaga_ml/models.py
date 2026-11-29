"""The 5 candidate repair models (plan: Models). One place for ids, context limits and training settings,
so the token check, the training script and the evaluation all use the same list."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Candidate:
    key: str
    hf_id: str
    context: int
    gated: bool = False


CANDIDATES = (
    Candidate("qwen2.5-coder-7b", "Qwen/Qwen2.5-Coder-7B-Instruct", 32_768),
    Candidate("deepseek-coder-6.7b", "deepseek-ai/deepseek-coder-6.7b-instruct", 16_384),
    Candidate("granite-3.3-8b", "ibm-granite/granite-3.3-8b-instruct", 131_072),
    Candidate("llama-3.1-8b", "meta-llama/Llama-3.1-8B-Instruct", 131_072, gated=True),
    # Replaces CodeGemma-7B-IT (Nov 16): Google had not approved access to the gated weights. MIT license.
    Candidate("seed-coder-8b", "ByteDance-Seed/Seed-Coder-8B-Instruct", 32_768),
)

# Every model trains at the same maximum length, set by the smoke run on the training GPU
# (docs/ml/training-format-decision.md).
TRAIN_MAX_TOKENS = 3_072  # Seed-Coder-8B runs out of memory at 4096 on the 16 GB GPU


def by_key(key: str) -> Candidate:
    for c in CANDIDATES:
        if c.key == key or c.hf_id == key:
            return c
    raise KeyError(f"unknown model {key!r}; choose one of {[c.key for c in CANDIDATES]}")
