"""Check a fine-tune after `ollama create`: does Ollama build the same prompt the model was trained on, and
does the served model still fix held-out validation bugs?

For each validation example it sends the training system and user messages through Ollama's chat API (the
same path the repair service uses), then compares:
- prompt tokens: Ollama's count against the Hugging Face chat template's count. Equal counts mean the
  Modelfile template matches training. Only the first call is compared strictly, because Ollama reuses a
  cached prefix (the shared system prompt) on later calls and may count fewer tokens.
- the answer: the fixed function compared with the reference by syntax tree (same code, ignoring formatting
  and comments), the same scoring as repair_eval.py. Also counted: answers that returned the bug unchanged,
  and answers the repair service could not parse.

    python ml/training/check_served.py --model qwen2.5-coder-7b --ollama-model svaga-repair-qwen \
        --adapter adapters/qwen2.5-coder-7b/adapter-epoch1 --gold data/swe_smith_gold --n 20
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from svaga_ml.repair_eval import answer_function, ast_equal, buggy_function, reference_function  # noqa: E402
from svaga_ml.sft import messages, prompt_token_ids  # noqa: E402


def chat(base_url: str, model: str, msgs: list[dict], max_tokens: int) -> dict:
    body = json.dumps({"model": model, "messages": msgs, "stream": False,
                       "options": {"temperature": 0, "num_predict": max_tokens}}).encode()
    req = urllib.request.Request(f"{base_url}/api/chat", data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=900) as r:
        return json.loads(r.read())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True, help="candidate key, e.g. qwen2.5-coder-7b")
    ap.add_argument("--ollama-model", required=True)
    ap.add_argument("--adapter", type=Path, required=True, help="adapter folder (holds the training tokenizer)")
    ap.add_argument("--gold", type=Path, default=Path("data/swe_smith_gold"))
    ap.add_argument("--n", type=int, default=20)
    ap.add_argument("--seed", type=int, default=17)
    ap.add_argument("--ollama", default="http://localhost:11434")
    args = ap.parse_args()

    from transformers import AutoTokenizer

    tok = AutoTokenizer.from_pretrained(str(args.adapter))
    rows = [json.loads(x) for x in (args.gold / "gold_val.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    rows.sort(key=lambda r: r["instance_id"])
    random.Random(args.seed).shuffle(rows)

    results, checked = [], 0
    for r in rows:
        if checked >= args.n:
            break
        msgs = messages(r)
        hf_count = len(prompt_token_ids(tok, msgs))
        target_len = len(tok(r["target"], add_special_tokens=False)["input_ids"])
        if hf_count + target_len > 3072:
            continue  # same length limit as training
        t0 = time.time()
        out = chat(args.ollama, args.ollama_model, msgs, max_tokens=target_len + 256)
        answer = (out.get("message") or {}).get("content", "")
        code = answer_function(answer)
        fixed = code is not None and ast_equal(code, reference_function(r))
        unchanged = code is not None and not fixed and ast_equal(code, buggy_function(r))
        verdict = "fixed" if fixed else "unchanged" if unchanged else "no answer" if code is None else "wrong"
        results.append({"instance_id": r["instance_id"], "strategy": r.get("strategy"), "verdict": verdict,
                        "hf_prompt_tokens": hf_count, "ollama_prompt_tokens": out.get("prompt_eval_count"),
                        "seconds": round(time.time() - t0, 1), "answer": answer})
        checked += 1
        print(f"{checked:>3}/{args.n} {r.get('strategy', '?'):<26} {verdict:<10} "
              f"prompt tokens hf={hf_count} ollama={out.get('prompt_eval_count')} {results[-1]['seconds']}s", flush=True)

    first = results[0] if results else None
    template_ok = bool(first) and first["ollama_prompt_tokens"] == first["hf_prompt_tokens"]
    counts = {v: sum(x["verdict"] == v for x in results) for v in ("fixed", "wrong", "unchanged", "no answer")}
    print(f"\ntemplate matches training: {'yes' if template_ok else 'NO'}"
          + ("" if template_ok or not first else
             f" (first call: Hugging Face {first['hf_prompt_tokens']} tokens, Ollama {first['ollama_prompt_tokens']})"))
    print(f"fixed: {counts['fixed']}/{len(results)} held-out validation bugs "
          f"(wrong {counts['wrong']}, returned unchanged {counts['unchanged']}, no parsable answer {counts['no answer']})")
    out_file = args.adapter.parent / f"served_check_{args.ollama_model.replace(':', '_')}.json"
    out_file.write_text(json.dumps({"ollama_model": args.ollama_model, "template_ok": template_ok,
                                    **counts, "n": len(results), "results": results}, indent=1) + "\n")
    print(f"details: {out_file}")
    return 0 if template_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
