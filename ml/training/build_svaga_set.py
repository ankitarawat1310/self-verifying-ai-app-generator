"""Build the SVAGA retraining set for the repair model (Seed v2): the bugs SVAGA's own generator makes.

The replay of 32 recorded pre-gate rejections (batches 10 to 12) showed the fine-tuned model fixing 12 and the base
30B model 30: the generator's real Python bugs are SQL strings that mix %(name)s and %s placeholders, and a model
trained on SWE-smith learned to leave string contents alone. This set teaches that bug, in the exact request the
pipeline sends (pre-gate route, one function per request, repair_service.core prompt), with gate-verified answers:

1. natural: every recorded database/backend answer that a Python pre-gate check rejected. The answer to learn is
   the same function in the app's final code, used only when that run's gate later passed the contract check
   (the fixed API tests), so the target is verified by the gate, not by a model.
2. sql_mixed: the same bug made on purpose in the repositories of apps that passed the gate: in an UPDATE or
   INSERT, every value placeholder but the last becomes %(column)s. The pre-gate check must reject it; the answer is
   the original, gate-passed function.
3. swe_replay: a sample of the original SWE-smith training examples (default 30% of the final training set), so
   the model keeps its general Python repair skill.

Held out by app: every run in the --test-batches (default batch-12-A) goes only to the test files, never to
training or validation, so v2 is measured on bugs from apps it has not seen.

    python ml/training/build_svaga_set.py --runs runs --swe-gold data/swe_smith_gold --out data/svaga_v2

Output (same layout train_repair.py reads with --gold): gold_train.jsonl, gold_val.jsonl, gold_test_natural.jsonl,
gold_test_sql.jsonl, gold_manifest.json.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import random
import re
from pathlib import Path

PLACEHOLDER_RATIONALE = ("The query mixes named %(name)s and positional %s placeholders, which psycopg rejects. "
                         "Use positional %s for every value, in the same order as the arguments.")


def _orch():
    from repair_service import core
    from svaga_orch import localize, pregate_repair

    return core, localize, pregate_repair


def _events(run: Path) -> list[dict]:
    f = run / "events.jsonl"
    return [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines() if x.strip()] if f.exists() else []


def contract_passed(run: Path) -> bool:
    """The run's gate passed the contract check (the fixed API tests) at least once."""
    for e in _events(run):
        if e.get("stage") == "gate" and e.get("status") in ("succeeded", "failed"):
            if e.get("status") == "succeeded":
                return True
            checks = (e.get("detail") or {}).get("checks") or []
            if any(c.get("name") == "contract" and c.get("passed") for c in checks):
                return True
    return False


def succeeded(run: Path) -> bool:
    ev = _events(run)
    return bool(ev) and ev[-1].get("status") == "succeeded"


def example(core, req, key: str, gold_fn: str, rationale: str, *, iid: str, app: str, strategy: str,
            split: str) -> dict:
    return {"instance_id": iid, "repo": app, "strategy": strategy, "split": split, "system": core.SYSTEM,
            "prompt": core.build_prompt(req),
            "target": f"RATIONALE: {rationale}\n\n### FILE: {key}\n```python\n{gold_fn.rstrip()}\n```\n"}


def unit_request(pregate_repair, plan, key: str, reason: str, iid: str):
    """The request the pipeline sends for one rejected function (pregate_repair.attempt)."""
    name = key.split("(function ")[-1].rstrip(")")
    report = ("Issue report:\nThe generated code was rejected by a pre-gate check before it ran:\n"
              f"{reason[:2500]}\n\nFix {name} so this check passes. Change nothing else.")
    return pregate_repair._request({key: plan.files[key]}, plan.context, report, iid, "svaga-v2")


def natural_cases(runs: list[Path], test_batches: set[str]) -> list[dict]:
    core, localize, pregate_repair = _orch()
    out, seen = [], set()
    for run in runs:
        if not contract_passed(run):
            continue
        batch = run.parent.parent.name
        split = "test_natural" if batch in test_batches else "train"
        for rec in sorted((run / "llm").glob("*-*_agent.json")):
            agent = rec.stem.split("-", 1)[1]
            if agent not in ("database_agent", "backend_agent"):
                continue
            text = json.loads(rec.read_text(encoding="utf-8")).get("answer", "")
            reason = pregate_repair._python_rejection(agent, text)
            if not reason:
                continue
            files = {k: v for k, v in pregate_repair._safe_files(text).items() if k in pregate_repair.PYTHON_FILES}
            plan = pregate_repair.plan(files, reason, max_units=10)
            if plan is None or plan.mode != "function":
                continue
            for key, broken in plan.files.items():
                path, name = localize.target_path(key), key.split("(function ")[-1].rstrip(")")
                final = run / "app" / path
                if not final.exists():
                    continue
                found = localize.function_source(final.read_text(encoding="utf-8"), name)
                if not found or found[0].strip() == broken.strip():
                    continue
                gold = found[0]
                if pregate_repair._python_rejection(agent, f"### FILE: {path}\n```python\n{gold}\n```"):
                    continue  # the answer to learn must itself pass the same check
                sig = hashlib.sha256((key + broken).encode()).hexdigest()[:16]
                if sig in seen:
                    continue
                seen.add(sig)
                iid = f"svaga-natural.{batch}.{run.parent.name}.{run.name}.{name}.{sig[:6]}"
                req = unit_request(pregate_repair, plan, key, reason, iid)
                rationale = PLACEHOLDER_RATIONALE if "placeholders" in reason else "Fixed what the pre-gate check rejected."
                out.append(example(core, req, key, gold, rationale, iid=iid,
                                   app=f"{batch}/{run.parent.name}/{run.name}", strategy="svaga_pregate_natural",
                                   split=split))
    return out


_ASSIGN = re.compile(r"\b(\w+)\s*=\s*%s")
_INSERT = re.compile(r"INSERT\s+INTO\s+\w+\s*\(([^)]*)\)\s*VALUES\s*\(([^)]*)\)", re.IGNORECASE | re.DOTALL)


def mix_placeholders(sql: str) -> str | None:
    """The generator's bug: every value placeholder but the last becomes %(column)s; the last stays %s."""
    if re.search(r"^\s*UPDATE\b", sql, re.IGNORECASE):
        hits = list(_ASSIGN.finditer(sql))
        if len(hits) < 2:
            return None
        for m in reversed(hits[:-1]):
            sql = sql[:m.start()] + f"{m.group(1)} = %({m.group(1)})s" + sql[m.end():]
        return sql
    m = _INSERT.search(sql)
    if m:
        cols = [c.strip() for c in m.group(1).split(",")]
        vals = [v.strip() for v in m.group(2).split(",")]
        if len(cols) != len(vals) or len(vals) < 2 or any(v != "%s" for v in vals):
            return None
        new_vals = [f"%({c})s" for c in cols[:-1]] + ["%s"]
        return sql[:m.start(2)] + ", ".join(new_vals) + sql[m.end(2):]
    return None


def sql_cases(runs: list[Path], test_batches: set[str], per_app: int, rng: random.Random) -> list[dict]:
    core, localize, pregate_repair = _orch()
    out = []
    for run in runs:
        repo = run / "app/backend/app/repository.py"
        if not succeeded(run) or not repo.exists():
            continue
        src = repo.read_text(encoding="utf-8")
        try:
            tree = ast.parse(src)
        except SyntaxError:
            continue
        batch = run.parent.parent.name
        split = "test_sql" if batch in test_batches else "train"
        made = []
        for fn in [n for n in tree.body if isinstance(n, ast.FunctionDef)]:
            fsrc = ast.get_source_segment(src, fn) or ""
            for s in [n for n in ast.walk(fn) if isinstance(n, ast.Constant) and isinstance(n.value, str)]:
                mixed = mix_placeholders(s.value)
                seg = ast.get_source_segment(src, s) or ""
                if not mixed or s.value not in seg:
                    continue  # implicit concatenation or escapes: skip rather than guess
                broken_src = src.replace(fsrc, fsrc.replace(seg, seg.replace(s.value, mixed, 1), 1), 1)
                answer = f"### FILE: backend/app/repository.py\n```python\n{broken_src}\n```"
                reason = pregate_repair._python_rejection("database_agent", answer)
                if not reason or "placeholders" not in reason:
                    continue
                plan = pregate_repair.plan({"backend/app/repository.py": broken_src}, reason)
                key = f"backend/app/repository.py (function {fn.name})"
                if plan is None or key not in plan.files:
                    continue
                made.append((fn.name, plan, key, reason, fsrc))
                break
        rng.shuffle(made)
        for name, plan, key, reason, gold in made[:per_app]:
            iid = f"svaga-sql.{batch}.{run.parent.name}.{run.name}.{name}"
            req = unit_request(pregate_repair, plan, key, reason, iid)
            out.append(example(core, req, key, gold, PLACEHOLDER_RATIONALE, iid=iid,
                               app=f"{batch}/{run.parent.name}/{run.name}", strategy="svaga_sql_mixed", split=split))
    return out


def swe_sample(path: Path, n: int, rng: random.Random) -> list[dict]:
    if n <= 0:
        return []
    rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
    rows.sort(key=lambda r: r["instance_id"])
    rng.shuffle(rows)
    return [{**r, "strategy": f"swe:{r.get('strategy', '?')}"} for r in rows[:n]]


def _sha(rows: list[dict]) -> str:
    h = hashlib.sha256()
    for r in rows:
        h.update(json.dumps(r, sort_keys=True).encode())
    return h.hexdigest()


def _kind(r: dict) -> str:
    return "swe_replay" if r["strategy"].startswith("swe:") else r["strategy"]


def build(runs_root: Path, swe_gold: Path, out: Path, test_batches: set[str], replay_ratio: float, val_ratio: float,
          sql_per_app: int, seed: int) -> dict:
    rng = random.Random(seed)
    runs = sorted(p for p in runs_root.glob("batch-*/*/run-*") if p.is_dir())
    natural = natural_cases(runs, test_batches)
    sql = sql_cases(runs, test_batches, sql_per_app, rng)
    svaga_train = [r for r in natural + sql if r["split"] == "train"]
    # Validation also holds out whole apps, so its loss is not measured on functions the model trains on.
    apps = sorted({r["repo"] for r in svaga_train})
    rng.shuffle(apps)
    val_apps = set(apps[:max(1, int(len(apps) * val_ratio))]) if len(apps) > 1 else set()
    train = [r for r in svaga_train if r["repo"] not in val_apps]
    val = [{**r, "split": "val"} for r in svaga_train if r["repo"] in val_apps]
    n_replay = int(len(train) * replay_ratio / max(1e-9, 1 - replay_ratio))
    train += swe_sample(swe_gold / "gold_train.jsonl", n_replay, rng)
    val += swe_sample(swe_gold / "gold_val.jsonl", max(20, n_replay // 6) if n_replay else 0, rng)
    rng.shuffle(train)
    splits = {"train": train, "val": val,
              "test_natural": [r for r in natural if r["split"] == "test_natural"],
              "test_sql": [r for r in sql if r["split"] == "test_sql"]}
    out.mkdir(parents=True, exist_ok=True)
    for name, rows in splits.items():
        (out / f"gold_{name}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    manifest = {"format": "function_pairs",
                "source": {"svaga_runs": str(runs_root), "swe_smith_gold": str(swe_gold),
                           "test_batches": sorted(test_batches)},
                "seed": seed, "replay_ratio": replay_ratio,
                "splits": {}}
    for name, rows in splits.items():
        kinds: dict[str, int] = {}
        for r in rows:
            kinds[_kind(r)] = kinds.get(_kind(r), 0) + 1
        manifest["splits"][name] = {"examples": len(rows), "apps": len({r["repo"] for r in rows}),
                                    "sha256": _sha(rows), "by_kind": kinds}
    manifest["manifest_sha256"] = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()
    (out / "gold_manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=Path, default=Path("runs"))
    ap.add_argument("--swe-gold", type=Path, default=Path("data/swe_smith_gold"))
    ap.add_argument("--out", type=Path, default=Path("data/svaga_v2"))
    ap.add_argument("--test-batches", default="batch-12-A", help="comma-separated batch folders held out for testing")
    ap.add_argument("--replay-ratio", type=float, default=0.3, help="share of SWE-smith examples in the training set")
    ap.add_argument("--val-ratio", type=float, default=0.1, help="share of training apps held out for validation")
    ap.add_argument("--sql-per-app", type=int, default=4, help="planted placeholder bugs per passing app at most")
    ap.add_argument("--seed", type=int, default=17)
    args = ap.parse_args()
    m = build(args.runs, args.swe_gold, args.out, {b.strip() for b in args.test_batches.split(",") if b.strip()},
              args.replay_ratio, args.val_ratio, args.sql_per_app, args.seed)
    for name, s in m["splits"].items():
        print(f"{name}: {s['examples']} examples from {s['apps']} apps {s['by_kind']}")
    print(f"manifest {m['manifest_sha256'][:12]} in {args.out / 'gold_manifest.json'}")


if __name__ == "__main__":
    main()
