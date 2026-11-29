"""Score a repair model on held-out SWE-smith gold examples (validation for model selection, test for the
final numbers). Plan metric: pass@1 = the failing tests now pass and the passing tests still pass.

Two scoring modes:
- ast (fast, no Docker): the answer's function is AST-identical to the reference fix. A strict lower bound:
  a different but correct fix scores 0. Good for comparing the 5 models on the same examples quickly.
- exec (the plan metric): put the answer's function into the buggy file inside the SWE-smith task's Docker
  image and run its FAIL_TO_PASS tests plus the rest of their test files, compared with the clean code.

Backends: `openai` (any OpenAI-compatible server: Ollama for the base 30B or an exported fine-tune) and `hf`
(transformers + the LoRA adapter, for validating the 5 fine-tunes before export).

    python -m svaga_ml.repair_eval --gold data/swe_smith_gold --split val --label qwen2.5-coder-7b-ft \
        --backend hf --model qwen2.5-coder-7b --adapter adapters/qwen2.5-coder-7b/adapter --out results/val
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import shutil
import subprocess
import tempfile
import textwrap
import time
from collections.abc import Callable
from pathlib import Path

_FILE = re.compile(r"^###\s*FILE:[^\n]*\n```[A-Za-z0-9_+-]*\n(?P<body>.*?)\n```", re.DOTALL | re.MULTILINE)
_THINK = re.compile(r"<think>.*?</think>", re.DOTALL)
FENCE_IN_TARGET = re.compile(r"```python\n(?P<body>.*?)\n```", re.DOTALL)

ChatFn = Callable[[str, str], tuple[str, int]]  # (system, prompt) -> (answer, tokens)


def answer_function(answer: str) -> str | None:
    m = _FILE.search(_THINK.sub("", answer))
    return m.group("body") if m else None


def reference_function(example: dict) -> str:
    return FENCE_IN_TARGET.search(example["target"]).group("body")


def ast_equal(a: str, b: str) -> bool:
    try:
        return ast.dump(ast.parse(textwrap.dedent(a))) == ast.dump(ast.parse(textwrap.dedent(b)))
    except SyntaxError:
        return False


def buggy_function(example: dict) -> str:
    m = re.search(r"## Files you may change\n\n### [^\n]+\n```(?:python)?\n(?P<body>.*?)\n```", example["prompt"], re.DOTALL)
    return m.group("body") if m else ""


def svaga_check(cand: str) -> bool:
    """SVAGA pre-gate examples (build_svaga_set.py): the answer passes the same pre-gate check, and every query
    whose values are a literal tuple has as many %s placeholders as values. A correct fix may differ from the
    reference (other argument order, other style), so this is the metric for those examples, not AST equality."""
    try:
        from svaga_orch.agents import check_repository

        check_repository(cand)
        tree = ast.parse(textwrap.dedent(cand))
    except Exception:  # noqa: BLE001 - rejected or not Python
        return False
    if not any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) for n in tree.body):
        return False
    for call in [n for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "execute"]:
        if len(call.args) >= 2 and isinstance(call.args[0], ast.Constant) and isinstance(call.args[0].value, str) \
                and isinstance(call.args[1], ast.Tuple):
            if call.args[0].value.count("%s") != len(call.args[1].elts):
                return False
    return True


# ---- backends -------------------------------------------------------------------------------------

def openai_chat(url: str, model: str, api_key: str = "ollama", max_tokens: int = 2048) -> ChatFn:
    import httpx

    def chat(system: str, prompt: str) -> tuple[str, int]:
        r = httpx.post(f"{url.rstrip('/')}/chat/completions", timeout=900, headers={"Authorization": f"Bearer {api_key}"},
                       json={"model": model, "temperature": 0, "max_tokens": max_tokens,
                             "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]})
        r.raise_for_status()
        d = r.json()
        return d["choices"][0]["message"]["content"] or "", (d.get("usage") or {}).get("total_tokens") or 0

    return chat


def hf_chat(model_key: str, adapter: Path | None, max_new_tokens: int = 2048) -> ChatFn:
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig

    from .models import by_key
    from .sft import messages, prompt_token_ids, supports_system_role

    cand = by_key(model_key)
    tok = AutoTokenizer.from_pretrained(str(adapter) if adapter else cand.hf_id)
    bnb = BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_quant_type="nf4", bnb_4bit_compute_dtype=torch.bfloat16)
    model = AutoModelForCausalLM.from_pretrained(cand.hf_id, quantization_config=bnb, device_map={"": 0})
    if adapter:
        from peft import PeftModel

        model = PeftModel.from_pretrained(model, str(adapter))
    model.eval()
    sys_role = supports_system_role(tok)

    def chat(system: str, prompt: str) -> tuple[str, int]:
        ids = torch.tensor([prompt_token_ids(tok, messages({"system": system, "prompt": prompt}, sys_role))],
                           device=model.device)
        with torch.no_grad():
            out = model.generate(ids, max_new_tokens=max_new_tokens, do_sample=False, pad_token_id=tok.eos_token_id)
        new = out[0][ids.shape[1]:]
        return tok.decode(new, skip_special_tokens=True), int(ids.shape[1] + new.shape[0])

    return chat


# ---- exec scoring ---------------------------------------------------------------------------------

def _pytest_in_image(image: str, repo: Path, tests: list[str], timeout: int = 900) -> dict[str, bool]:
    """Run tests in the SWE-smith image with the given repo mounted at /testbed; {nodeid: passed}."""
    junit = repo / ".svaga-junit.xml"
    cmd = ["docker", "run", "--rm", "--network", "none", "-v", f"{repo}:/testbed", "-w", "/testbed", image,
           "python", "-m", "pytest", "-q", "-p", "no:cacheprovider", "--junitxml=/testbed/.svaga-junit.xml", *tests]
    subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if not junit.exists():
        return {}
    from xml.etree import ElementTree as ET

    results = {}
    for case in ET.parse(junit).getroot().iter("testcase"):
        file = (case.get("file") or case.get("classname", "").replace(".", "/") + ".py")
        nodeid = f"{file}::{case.get('name')}"
        results[nodeid] = case.find("failure") is None and case.find("error") is None and case.find("skipped") is None
    return results


def exec_score(candidate: str, instance: dict, silver: dict, repos: Path) -> dict:
    """pass@1 for one case: FAIL_TO_PASS now pass, and no test in their files that passes on the clean code fails."""
    from .apply import apply_file_diff
    from .patches import parse_diff

    name = instance["repo"] if "/" in instance["repo"] else f"swesmith/{instance['repo']}"
    src_repo = repos / name.replace("/", "__")
    f2p = json.loads(instance["FAIL_TO_PASS"]) if isinstance(instance["FAIL_TO_PASS"], str) else instance["FAIL_TO_PASS"]
    files = sorted({t.split("::")[0] for t in f2p})
    with tempfile.TemporaryDirectory() as tmp:
        clean_repo = Path(tmp) / "clean"
        shutil.copytree(src_repo, clean_repo, ignore=shutil.ignore_patterns(".git"))
        baseline = _pytest_in_image(instance["image_name"], clean_repo, files)
        cand_repo = Path(tmp) / "cand"
        shutil.copytree(src_repo, cand_repo, ignore=shutil.ignore_patterns(".git"))
        fd = parse_diff(instance["patch"])[0]
        target = cand_repo / fd.new_path
        buggy_file = apply_file_diff(target.read_text(encoding="utf-8"), fd)
        if silver["buggy_function"] not in buggy_file:
            return {"exec_pass": False, "exec_error": "buggy function not found in the buggy file"}
        target.write_text(buggy_file.replace(silver["buggy_function"], candidate.rstrip() + "\n", 1), encoding="utf-8")
        after = _pytest_in_image(instance["image_name"], cand_repo, files)
    f2p_ok = all(after.get(t) for t in f2p) if after else False
    regressions = sorted(t for t, ok in baseline.items() if ok and t not in f2p and not after.get(t, False))
    return {"exec_pass": f2p_ok and not regressions, "f2p_passed": f2p_ok, "exec_regressions": regressions[:20]}


# ---- run ------------------------------------------------------------------------------------------

def evaluate(examples: list[dict], chat: ChatFn, label: str, out: Path, *, exec_ctx: dict | None = None) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    rows = []
    with (out / "results.jsonl").open("w", encoding="utf-8") as f:
        for ex in examples:
            t0 = time.time()
            try:
                answer, tokens = chat(ex["system"], ex["prompt"])
                err = None
            except Exception as e:  # one failed call is a failed case, not a crashed evaluation
                answer, tokens, err = "", 0, f"{type(e).__name__}: {str(e)[:200]}"
            cand = answer_function(answer)
            row = {"label": label, "instance_id": ex["instance_id"], "repo": ex["repo"], "strategy": ex["strategy"],
                   "parsed": cand is not None, "changed": bool(cand) and not ast_equal(cand, buggy_function(ex)),
                   "ast_exact": bool(cand) and ast_equal(cand, reference_function(ex)),
                   "tokens": tokens, "seconds": round(time.time() - t0, 1), "error": err}
            if ex["strategy"].startswith("svaga_"):
                row["check_pass"] = bool(cand) and svaga_check(cand)
            if exec_ctx and cand:
                iid = ex["instance_id"]
                row.update(exec_score(cand, exec_ctx["instances"][iid], exec_ctx["silver"][iid], exec_ctx["repos"]))
            rows.append(row)
            f.write(json.dumps(row) + "\n")
            f.flush()
    s = summarize(label, rows)
    (out / "summary.json").write_text(json.dumps(s, indent=2) + "\n", encoding="utf-8")
    return s


def summarize(label: str, rows: list[dict]) -> dict:
    n = len(rows)

    def rate(key):
        return round(sum(bool(r.get(key)) for r in rows) / n, 4) if n else None

    s = {"label": label, "n": n, "parsed_rate": rate("parsed"), "changed_rate": rate("changed"),
         "ast_exact_rate": rate("ast_exact"), "mean_tokens": round(sum(r["tokens"] for r in rows) / n, 1) if n else None,
         "mean_seconds": round(sum(r["seconds"] for r in rows) / n, 1) if n else None,
         "errors": sum(bool(r["error"]) for r in rows)}
    if any("check_pass" in r for r in rows):
        s["check_pass_rate"] = rate("check_pass")
    if any("exec_pass" in r for r in rows):
        s["pass_at_1"] = rate("exec_pass")
        s["regression_cases"] = sum(bool(r.get("exec_regressions")) for r in rows)
    return s


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m svaga_ml.repair_eval")
    ap.add_argument("--gold", type=Path, required=True)
    ap.add_argument("--split", choices=["val", "test", "test_natural", "test_sql"], required=True,
                    help="test_natural and test_sql are the SVAGA sets from ml/training/build_svaga_set.py")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--sample", type=int, default=0,
                    help="a seeded random sample of this many examples (the same for every model)")
    ap.add_argument("--seed", type=int, default=17)
    ap.add_argument("--max-chars", type=int, default=9000,
                    help="skip examples whose prompt plus target is longer (about 3,000 tokens, the training "
                         "limit); measured in characters so every model gets the same examples")
    ap.add_argument("--label", required=True)
    ap.add_argument("--backend", choices=["openai", "hf"], required=True)
    ap.add_argument("--url", default="http://localhost:11434/v1")
    ap.add_argument("--model", required=True, help="served model name (openai) or candidate key (hf)")
    ap.add_argument("--adapter", type=Path, default=None)
    ap.add_argument("--exec", action="store_true", help="plan metric in SWE-smith Docker images (slow)")
    ap.add_argument("--instances", type=Path, help="bronze JSONL with patch, FAIL_TO_PASS, image_name (for --exec)")
    ap.add_argument("--repos", type=Path, default=Path("data/repos"))
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    lines = (args.gold / f"gold_{args.split}.jsonl").read_text(encoding="utf-8").splitlines()
    examples = sorted((json.loads(x) for x in lines if x.strip()), key=lambda e: e["instance_id"])
    if args.max_chars:
        examples = [e for e in examples if len(e["system"]) + len(e["prompt"]) + len(e["target"]) <= args.max_chars]
    if args.sample:
        import random

        random.Random(args.seed).shuffle(examples)
        examples = sorted(examples[: args.sample], key=lambda e: e["instance_id"])
    examples = examples[: args.limit] if args.limit else examples
    chat = openai_chat(args.url, args.model) if args.backend == "openai" else hf_chat(args.model, args.adapter)
    exec_ctx = None
    if args.exec:
        inst = {json.loads(x)["instance_id"]: json.loads(x) for x in args.instances.read_text().splitlines() if x.strip()}
        silver = {json.loads(x)["instance_id"]: json.loads(x)
                  for x in (args.gold / "silver.jsonl").read_text().splitlines() if x.strip()}
        exec_ctx = {"instances": inst, "silver": silver, "repos": args.repos}
    s = evaluate(examples, chat, args.label, args.out / args.label, exec_ctx=exec_ctx)
    print(json.dumps(s, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
