"""SWE-smith-py medallion ETL for the function-pairs format (plan: Dataset, models and evaluation).

bronze: raw task instances (instance_id, repo, patch, FAIL_TO_PASS, problem_statement, ...)
silver: one row per usable single-function bug: the buggy function, the fixed function, the file outline,
        and why each excluded instance was dropped
gold:   deduplicated, repo-disjoint train / val / test splits of prompt/target pairs in exactly the runtime
        repair prompt format (ml/repair_api/repair_service/core.py), plus a frozen manifest

The same functions run in the Databricks notebooks (04, 05) and locally (`python -m svaga_ml.etl`), so the
Delta tables and a local run produce identical rows for the same input.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from pathlib import Path

from .apply import PatchError, apply_file_diff, changed_line_ranges
from .extract import enclosing_function, file_outline
from .patches import parse_diff, patch_stats

SPLITS = {"train": 0.8, "val": 0.1, "test": 0.1}
SEED = "svaga-298b"  # split assignment is a hash of seed + repo, so it never changes between runs

# Short, honest rationales for the target answer, by SWE-smith bug strategy. The model learns to state the
# cause and the fix in one sentence, as the runtime repair prompt asks.
STRATEGY_RATIONALE = {
    "func_pm_remove_assign": "An assignment was missing, so a variable was used before it held the right value; restored it.",
    "func_pm_remove_cond": "A conditional check was missing; restored it.",
    "func_pm_remove_loop": "A loop was missing, so items were not processed; restored it.",
    "func_pm_remove_wrapper": "A wrapping block (for example try/except or with) was missing; restored it.",
    "func_pm_ctrl_invert_if": "The if and else branches were swapped; put them back in the right order.",
    "func_pm_ctrl_shuffle": "Statements ran in the wrong order; restored the original order.",
    "func_pm_op_swap": "The operands of an operator were swapped; swapped them back.",
    "func_pm_op_change": "The wrong operator was used; restored the correct one.",
    "func_pm_op_change_const": "A constant in an expression was off; restored the correct value.",
    "func_pm_op_break_chains": "Part of a chained expression was dropped; restored it.",
    "func_pm_class_rm_base": "A base class was removed; restored it.",
    "func_pm_class_rm_funcs": "A method was removed; restored it.",
    "func_pm_class_shuffle_funcs": "Methods were reordered; restored the original order.",
    "func_pm_arg_shuffle": "Arguments were passed in the wrong order; restored the correct order.",
    "func_basic": "The function's logic was changed; restored the correct behaviour.",
    "lm_rewrite": "The function was rewritten with a behaviour change; restored the correct implementation.",
}


@dataclass
class SilverRow:
    instance_id: str
    repo: str
    strategy: str
    path: str
    function: str
    buggy_function: str
    fixed_function: str
    outline: str
    fail_to_pass: list[str]
    problem_statement: str


@dataclass
class Exclusion:
    instance_id: str
    repo: str
    reason: str


# ---- silver ---------------------------------------------------------------------------------------

def _as_list(v) -> list[str]:
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except json.JSONDecodeError:
            return [v]
    return list(v or [])


def silver_row(inst: dict, read_file: Callable[[str], str | None]) -> SilverRow | Exclusion:
    """read_file(path) returns the clean file at the instance's commit, or None if missing."""
    iid, repo = inst["instance_id"], inst["repo"]
    stats = patch_stats(iid, inst["patch"])
    if not stats.single_function:
        return Exclusion(iid, repo, f"not single-function ({stats.strategy}, {stats.files_changed} files, "
                                    f"{len(stats.functions)} functions)")
    fd = parse_diff(inst["patch"])[0]
    if not fd.new_path.endswith(".py"):
        return Exclusion(iid, repo, "not a Python file")
    clean = read_file(fd.old_path)
    if clean is None:
        return Exclusion(iid, repo, "file missing at the pinned commit")
    try:
        buggy = apply_file_diff(clean, fd)
    except PatchError as e:
        return Exclusion(iid, repo, f"patch does not apply: {str(e)[:120]}")
    old_lines, new_lines = changed_line_ranges(fd)
    fixed_fn = enclosing_function(clean, old_lines)
    buggy_fn = enclosing_function(buggy, new_lines)
    if fixed_fn is None or buggy_fn is None:
        return Exclusion(iid, repo, "changed lines are not inside one function")
    if fixed_fn.qualname != buggy_fn.qualname:
        return Exclusion(iid, repo, "buggy and fixed function names differ")
    if fixed_fn.source == buggy_fn.source:
        return Exclusion(iid, repo, "buggy and fixed function are identical")
    return SilverRow(
        instance_id=iid, repo=repo, strategy=stats.strategy, path=fd.new_path, function=buggy_fn.qualname,
        buggy_function=buggy_fn.source, fixed_function=fixed_fn.source,
        outline=file_outline(buggy, skip=(buggy_fn.start, buggy_fn.end)),
        fail_to_pass=_as_list(inst.get("FAIL_TO_PASS", inst.get("fail_to_pass"))),
        problem_statement=(inst.get("problem_statement") or "")[:3000],
    )


def build_silver(instances: Iterable[dict], reader_for: Callable[[dict], Callable[[str], str | None]]):
    rows, excluded = [], []
    for inst in instances:
        r = silver_row(inst, reader_for(inst))
        (rows if isinstance(r, SilverRow) else excluded).append(r)
    return rows, excluded


# ---- repo checkouts (local runs; on Databricks the same reader works if the cluster can reach GitHub) -----

def git_reader(cache: Path) -> Callable[[dict], Callable[[str], str | None]]:
    """SWE-smith keeps one mirror repo per (repo, commit), e.g. github.com/swesmith/<owner>__<name>.<sha8>,
    whose default branch is the clean code the bug patches apply to. Clones are shallow and cached."""
    cache = Path(cache)

    def reader_for(inst: dict) -> Callable[[str], str | None]:
        repo = inst["repo"]
        name = repo if "/" in repo else f"swesmith/{repo}"
        d = cache / name.replace("/", "__")
        if not d.exists():
            d.parent.mkdir(parents=True, exist_ok=True)
            r = subprocess.run(["git", "clone", "--depth", "1", "--quiet", f"https://github.com/{name}.git", str(d)],
                               capture_output=True, text=True)
            if r.returncode != 0:
                return lambda path: None

        def read(path: str) -> str | None:
            p = d / path
            try:
                return p.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                return None

        return read

    return reader_for


# ---- gold -----------------------------------------------------------------------------------------

def _norm(src: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"#.*", "", src)).strip()


def dedup(rows: list[SilverRow]) -> tuple[list[SilverRow], list[Exclusion]]:
    """Drop exact duplicates by (normalised buggy function, normalised fixed function). First one wins."""
    seen: set[str] = set()
    keep, dropped = [], []
    for r in sorted(rows, key=lambda r: r.instance_id):
        key = hashlib.sha256((_norm(r.buggy_function) + "\0" + _norm(r.fixed_function)).encode()).hexdigest()
        if key in seen:
            dropped.append(Exclusion(r.instance_id, r.repo, "duplicate of an earlier pair"))
        else:
            seen.add(key)
            keep.append(r)
    return keep, dropped


def assign_splits(repos: Iterable[str], fractions: dict[str, float] = SPLITS) -> dict[str, str]:
    """Repo-disjoint split: every repo goes to exactly one split, chosen by a stable hash of seed + repo."""
    out = {}
    names = list(fractions)
    edges, acc = [], 0.0
    for n in names:
        acc += fractions[n]
        edges.append(acc)
    for repo in sorted(set(repos)):
        u = int(hashlib.sha256(f"{SEED}:{repo}".encode()).hexdigest()[:12], 16) / 16**12
        out[repo] = next(n for n, e in zip(names, edges, strict=True) if u < e or e == edges[-1])
    return out


def to_example(r: SilverRow) -> dict:
    """One prompt/target pair, built with the runtime repair prompt so training and serving match."""
    from repair_service.core import SYSTEM, build_prompt
    from svaga_contracts import FailureEvidence, RepairRequest

    excerpt = f"{r.path} (function {r.function})"
    req = RepairRequest(
        run_id=r.instance_id, contract_sha256="swe-smith", snapshot_hash="swe-smith", language="python",
        permitted_paths=[excerpt], files={excerpt: r.buggy_function},
        context_files={f"{r.path} (outline of the rest of the file)": r.outline} if r.outline else {},
        failure=FailureEvidence(check="unit_tests", failing_tests=r.fail_to_pass[:20],
                                log_excerpt=("Issue report:\n" + r.problem_statement)[:7000]),
        remaining_budget=0,
    )
    rationale = STRATEGY_RATIONALE.get(r.strategy, "Restored the correct behaviour of the function.")
    target = f"RATIONALE: {rationale}\n\n### FILE: {excerpt}\n```python\n{r.fixed_function.rstrip()}\n```\n"
    return {"instance_id": r.instance_id, "repo": r.repo, "strategy": r.strategy,
            "system": SYSTEM, "prompt": build_prompt(req), "target": target}


def build_gold(rows: list[SilverRow], max_chars: int | None = 28_000):
    """Returns ({split: [examples]}, exclusions). max_chars drops examples too long to train at 8K tokens
    (about 3.5 characters per token for code); the exact token check runs per model in notebook 02."""
    rows, dup = dedup(rows)
    split_of = assign_splits(r.repo for r in rows)
    splits: dict[str, list[dict]] = {n: [] for n in SPLITS}
    too_long = []
    for r in rows:
        ex = to_example(r)
        if max_chars and len(ex["system"]) + len(ex["prompt"]) + len(ex["target"]) > max_chars:
            too_long.append(Exclusion(r.instance_id, r.repo, f"longer than {max_chars} characters"))
            continue
        ex["split"] = split_of[r.repo]
        splits[ex["split"]].append(ex)
    return splits, dup + too_long


def manifest(splits: dict[str, list[dict]], exclusions: list[Exclusion], source: dict) -> dict:
    """Frozen gold manifest: hash per split, counts, repos per split, exclusion reasons."""
    def h(rows):
        return hashlib.sha256("\n".join(json.dumps(r, sort_keys=True) for r in
                                        sorted(rows, key=lambda r: r["instance_id"])).encode()).hexdigest()

    repos = {n: sorted({r["repo"] for r in rows}) for n, rows in splits.items()}
    overlap = set(repos["train"]) & (set(repos["val"]) | set(repos["test"]))
    if overlap or set(repos["val"]) & set(repos["test"]):
        raise AssertionError(f"repo leakage across splits: {sorted(overlap)[:5]}")
    lengths = {n: sorted(len(r["prompt"]) + len(r["target"]) for r in rows) for n, rows in splits.items()}
    return {
        "format": "function_pairs",
        "source": source,
        "seed": SEED,
        "splits": {n: {"examples": len(rows), "repos": len(repos[n]), "sha256": h(rows),
                       "chars_p50": lengths[n][len(lengths[n]) // 2] if lengths[n] else None,
                       "chars_p90": lengths[n][int(len(lengths[n]) * 0.9)] if lengths[n] else None}
                   for n, rows in splits.items()},
        "strategies": dict(Counter(r["strategy"] for rows in splits.values() for r in rows)),
        "exclusions": dict(Counter(re.sub(r"\(.*\)|: .*", "", e.reason).strip() for e in exclusions)),
        "manifest_sha256": hashlib.sha256(json.dumps({n: h(rows) for n, rows in splits.items()},
                                                     sort_keys=True).encode()).hexdigest(),
    }


# ---- local run ------------------------------------------------------------------------------------

def _write_jsonl(path: Path, rows: Iterable[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")


def run_local(instances: Iterable[dict], out: Path, cache: Path, source: dict) -> dict:
    rows, excluded = build_silver(instances, git_reader(cache))
    _write_jsonl(out / "silver.jsonl", (asdict(r) for r in rows))
    splits, more = build_gold(rows)
    excluded += more
    _write_jsonl(out / "exclusions.jsonl", (asdict(e) for e in excluded))
    for n, ex in splits.items():
        _write_jsonl(out / f"gold_{n}.jsonl", ex)
    m = manifest(splits, excluded, source)
    (out / "gold_manifest.json").write_text(json.dumps(m, indent=2) + "\n", encoding="utf-8")
    return m


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="python -m svaga_ml.etl",
                                 description="SWE-smith-py -> silver -> gold, locally (same code as notebooks 04-05)")
    ap.add_argument("--dataset", default="SWE-bench/SWE-smith-py")
    ap.add_argument("--revision", default=None, help="dataset commit sha from docs/ml/data-pins.md")
    ap.add_argument("--limit", type=int, default=0, help="first N instances (0 = all)")
    ap.add_argument("--jsonl", type=Path, help="read instances from a local JSONL file instead of Hugging Face")
    ap.add_argument("--out", type=Path, default=Path("data/swe_smith_gold"))
    ap.add_argument("--cache", type=Path, default=Path("data/repos"))
    args = ap.parse_args(argv)
    if args.jsonl:
        lines = args.jsonl.read_text(encoding="utf-8").splitlines()
        instances = [json.loads(x) for x in lines if x.strip()][: args.limit or None]
        source = {"jsonl": str(args.jsonl), "rows": len(instances)}
    else:
        from datasets import load_dataset
        from huggingface_hub import HfApi

        # Pin the dataset: without --revision, use the commit the Hub serves now and record it (DMP versioning).
        args.revision = args.revision or HfApi().dataset_info(args.dataset).sha
        print(f"{args.dataset} at revision {args.revision}")
        stream = load_dataset(args.dataset, split="train", streaming=True, revision=args.revision)
        instances = stream.take(args.limit) if args.limit else stream
        source = {"dataset": args.dataset, "revision": args.revision, "limit": args.limit}
    m = run_local(instances, args.out, args.cache, source)
    print(json.dumps({k: m[k] for k in ("splits", "exclusions", "manifest_sha256")}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
