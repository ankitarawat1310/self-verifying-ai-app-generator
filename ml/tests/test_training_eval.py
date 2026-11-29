"""Training data encoding, repair scoring and winner selection, without a GPU or a model."""

import json

import pytest

from svaga_ml.repair_eval import answer_function, ast_equal, buggy_function, evaluate, reference_function
from svaga_ml.select_winner import rank
from svaga_ml.sft import IGNORE, collate, encode, messages

EXAMPLE = {
    "instance_id": "r.c.func_pm_remove_cond__1", "repo": "swesmith/r", "strategy": "func_pm_remove_cond",
    "system": "SYS",
    "prompt": "## Failed check: unit_tests\n\n## Files you may change\n\n### geo.py (function f)\n```python\n"
              "def f(x):\n    return x\n```",
    "target": "RATIONALE: restored it.\n\n### FILE: geo.py (function f)\n```python\n"
              "def f(x):\n    if x < 0:\n        raise ValueError\n    return x\n```\n",
}


class FakeTok:
    eos_token_id = 0

    def __init__(self, system_role=True):
        self.system_role = system_role

    def apply_chat_template(self, msgs, tokenize=True, add_generation_prompt=True):
        if not self.system_role and any(m["role"] == "system" for m in msgs):
            raise ValueError("System role not supported")
        text = " ".join(m["content"] for m in msgs)
        return list(range(1, len(text.split()) + 1)) if tokenize else text

    def __call__(self, text, add_special_tokens=False):
        return {"input_ids": [7] * len(text.split())}


def test_encode_masks_the_prompt_and_respects_max_len():
    enc = encode(FakeTok(), EXAMPLE, max_len=10_000)
    n_prompt = len(FakeTok().apply_chat_template(messages(EXAMPLE)))
    assert enc["labels"][:n_prompt] == [IGNORE] * n_prompt and enc["labels"][-1] == 0
    assert len(enc["input_ids"]) == len(enc["labels"]) == len(enc["attention_mask"])
    assert encode(FakeTok(), EXAMPLE, max_len=5) is None
    assert messages(EXAMPLE, system_role=False)[0]["content"].startswith("SYS\n\n")
    batch = collate([enc, {k: v[:3] for k, v in enc.items()}], pad_id=99)
    assert len(batch["input_ids"][1]) == len(enc["input_ids"]) and batch["labels"][1][-1] == IGNORE


def test_scoring_parses_answers_and_compares_asts(tmp_path):
    ref = reference_function(EXAMPLE)
    assert ast_equal(ref, "def f(x):\n    if x < 0:  # comment\n        raise ValueError\n    return x")
    assert not ast_equal(ref, buggy_function(EXAMPLE))
    answers = iter([EXAMPLE["target"], "RATIONALE: no change\n\n### FILE: geo.py\n```python\ndef f(x):\n    return x\n```",
                    "I cannot help"])
    s = evaluate([EXAMPLE, {**EXAMPLE, "instance_id": "b"}, {**EXAMPLE, "instance_id": "c"}],
                 lambda system, prompt: (next(answers), 10), "m", tmp_path)
    assert s["ast_exact_rate"] == round(1 / 3, 4) and s["parsed_rate"] == round(2 / 3, 4)
    assert s["changed_rate"] == round(1 / 3, 4)
    assert answer_function("<think>x</think>### FILE: a\n```python\nx = 1\n```") == "x = 1"
    assert len((tmp_path / "results.jsonl").read_text().splitlines()) == 3


def test_winner_ranking_rule():
    a = {"label": "a-ft", "n": 10, "ast_exact_rate": 0.4}
    b = {"label": "b-ft", "n": 10, "ast_exact_rate": 0.4}
    c = {"label": "c-ft", "n": 10, "pass_at_1": 0.5, "regression_cases": 1}
    ranked = rank([a, b, c], {"a-ft": 3.0, "b-ft": 2.0})
    assert [r["label"] for r in ranked] == ["c-ft", "b-ft", "a-ft"]  # success, then compute
    with pytest.raises(ValueError):
        rank([a, {**b, "n": 9}], {})


def test_export_modelfile():
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location("export_ollama", Path(__file__).parents[1] / "training" / "export_ollama.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    text = mod.modelfile("Qwen/Qwen2.5-Coder-7B-Instruct", "model-Q4_K_M.gguf", 8192)
    assert "FROM ./model-Q4_K_M.gguf" in text and "num_ctx 8192" in text
    json.dumps(text)
    qwen = mod.modelfile("Qwen/Qwen2.5-Coder-7B-Instruct", "merged", 8192, "qwen2.5-coder-7b")
    assert "FROM ./merged" in qwen and "PARAMETER stop <|im_end|>" in qwen
    # the template renders exactly the Hugging Face ChatML layout used in training
    assert '<|im_start|>system\n{{ .System }}<|im_end|>\n' in qwen and qwen.count('TEMPLATE """') == 1


def test_prompt_ids_from_batchencoding_like_output():
    """transformers 5 returns a UserDict (BatchEncoding) from apply_chat_template; list() of it gives key names."""
    from collections import UserDict

    from svaga_ml.sft import encode

    class DictTok(FakeTok):
        def apply_chat_template(self, msgs, tokenize=True, add_generation_prompt=True):
            return UserDict({"input_ids": super().apply_chat_template(msgs), "attention_mask": [1]})

    enc = encode(DictTok(), EXAMPLE, 10_000)
    assert all(isinstance(t, int) for t in enc["input_ids"])
    assert enc["input_ids"] == encode(FakeTok(), EXAMPLE, 10_000)["input_ids"]
