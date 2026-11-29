"""Turn a gold example into token ids for supervised fine-tuning, the same way for every candidate model.

The loss covers only the answer (the target): prompt tokens are masked with -100, so the model learns to
write the repair, not to repeat the prompt. Models whose chat template has no system role (for example Gemma)
get the system text at the top of the user turn instead.
"""

from __future__ import annotations

IGNORE = -100


def messages(example: dict, system_role: bool = True) -> list[dict]:
    if system_role:
        return [{"role": "system", "content": example["system"]}, {"role": "user", "content": example["prompt"]}]
    return [{"role": "user", "content": example["system"] + "\n\n" + example["prompt"]}]


def supports_system_role(tokenizer) -> bool:
    try:
        tokenizer.apply_chat_template([{"role": "system", "content": "s"}, {"role": "user", "content": "u"}],
                                      tokenize=False, add_generation_prompt=True)
        return True
    except Exception:
        return False


def prompt_token_ids(tokenizer, msgs: list[dict]) -> list[int]:
    """The chat prompt as a flat list of token ids. transformers 5 returns a BatchEncoding here by default
    (a UserDict, not a dict), and list() of it gives its key names, not ids; older versions return a list."""
    out = tokenizer.apply_chat_template(msgs, tokenize=True, add_generation_prompt=True)
    if hasattr(out, "keys"):
        out = out["input_ids"]
    out = list(out)
    if out and isinstance(out[0], list):  # batched form for one conversation
        out = out[0]
    if not all(isinstance(t, int) for t in out):
        raise TypeError(f"chat template did not return token ids: {type(out[0]).__name__}")
    return out


def encode(tokenizer, example: dict, max_len: int, system_role: bool = True) -> dict | None:
    """{"input_ids", "labels", "attention_mask"} or None when the example does not fit max_len."""
    prompt_ids = prompt_token_ids(tokenizer, messages(example, system_role))
    target_ids = tokenizer(example["target"], add_special_tokens=False)["input_ids"]
    eos = [tokenizer.eos_token_id] if tokenizer.eos_token_id is not None else []
    ids = list(prompt_ids) + list(target_ids) + eos
    if len(ids) > max_len:
        return None
    labels = [IGNORE] * len(prompt_ids) + list(target_ids) + eos
    return {"input_ids": ids, "labels": labels, "attention_mask": [1] * len(ids)}


def collate(batch: list[dict], pad_id: int) -> dict:
    """Right-pad a batch to its longest example (lists in, lists out; the trainer converts to tensors)."""
    n = max(len(b["input_ids"]) for b in batch)
    out = {"input_ids": [], "labels": [], "attention_mask": []}
    for b in batch:
        pad = n - len(b["input_ids"])
        out["input_ids"].append(b["input_ids"] + [pad_id] * pad)
        out["labels"].append(b["labels"] + [IGNORE] * pad)
        out["attention_mask"].append(b["attention_mask"] + [0] * pad)
    return out
