"""The repair experiment run backwards: start from apps that PASSED the gate, break one backend function the way
SWE-smith breaks functions (the data the repair model was fine-tuned on), keep the breaks the tests catch, and
freeze each one as a repair case.

Every case is a bug the fine-tuned model is trained to fix, inside SVAGA's own code, with the same evidence the
pipeline sends (gate failure, issue report, localized function units). Replaying the set per repair model
(`snapshots replay`) then measures the fine-tune where it should help, and also measures the fault localizer:
`mutation.json` records whether the broken function was among the units sent to the model.

    python -m svaga_orch mutants make runs/batch-6 runs/batch-7 runs/e2e-qwen-ft-1 --per-app 8 --out runs/mutset-1
    python -m svaga_orch snapshots replay runs/mutset-1 --label qwen7b-ft --repair-url http://localhost:8100 ...

Mutation names follow SWE-smith's procedural strategies (func_pm_*). Each is one small text change at the AST
node's position, so the rest of the file keeps its formatting.
"""

from __future__ import annotations

import ast
import hashlib
import json
import random
import shutil
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

from svaga_contracts import Contract, FailureEvidence, RepairRequest

from . import localize
from .experiments import SET_VERSION, _hash_dir

MUTABLE = ("backend/app/routes.py", "backend/app/repository.py")
_FLIP = {ast.Eq: "!=", ast.NotEq: "==", ast.Lt: ">=", ast.GtE: "<", ast.Gt: "<=", ast.LtE: ">",
         ast.Is: "is not", ast.IsNot: "is", ast.In: "not in", ast.NotIn: "in"}
_OPS_TEXT = {ast.Eq: "==", ast.NotEq: "!=", ast.Lt: "<", ast.GtE: ">=", ast.Gt: ">", ast.LtE: "<=",
             ast.Is: "is", ast.IsNot: "is not", ast.In: "in", ast.NotIn: "not in"}


@dataclass
class Mutation:
    path: str
    function: str
    strategy: str
    line: int
    before: str  # the source text that was replaced
    after: str
    source: str  # the whole mutated file


def _offsets(src: str) -> list[int]:
    """Character offset of each line start (ast columns are UTF-8 bytes; generated code is ASCII in practice)."""
    out, n = [0], 0
    for line in src.splitlines(keepends=True):
        n += len(line)
        out.append(n)
    return out


def _span(src: str, node: ast.AST, starts: list[int]) -> tuple[int, int]:
    return starts[node.lineno - 1] + node.col_offset, starts[node.end_lineno - 1] + node.end_col_offset


def _line_span(src: str, node: ast.AST, starts: list[int]) -> tuple[int, int]:
    """Whole lines of a statement, including its newline."""
    return starts[node.lineno - 1], starts[node.end_lineno]


def _replace(src: str, a: int, b: int, text: str) -> str:
    return src[:a] + text + src[b:]


def mutations(path: str, src: str) -> list[Mutation]:
    """Every single-change mutation of every function in one file that still parses and changes the code."""
    tree = ast.parse(src)
    starts = _offsets(src)
    out: list[Mutation] = []

    def add(fn: ast.FunctionDef, strategy: str, node: ast.AST, a: int, b: int, text: str) -> None:
        new = _replace(src, a, b, text)
        try:
            if ast.dump(ast.parse(new)) == ast.dump(tree):
                return
        except SyntaxError:
            return
        out.append(Mutation(path, fn.name, strategy, node.lineno, src[a:b], text, new))

    for fn in [n for n in tree.body if isinstance(n, ast.FunctionDef)]:
        nodes = [n for d in fn.decorator_list for n in ast.walk(d)] + [n for n in ast.walk(fn) if n is not fn]
        for node in nodes:
            if isinstance(node, ast.Compare) and len(node.ops) == 1 and type(node.ops[0]) in _FLIP:
                a, b = _span(src, node, starts)
                left = ast.get_source_segment(src, node.left)
                right = ast.get_source_segment(src, node.comparators[0])
                add(fn, "func_pm_op_change", node, a, b, f"{left} {_FLIP[type(node.ops[0])]} {right}")
                if type(node.ops[0]) in (ast.Lt, ast.Gt, ast.LtE, ast.GtE):
                    add(fn, "func_pm_op_swap", node, a, b, f"{right} {_OPS_TEXT[type(node.ops[0])]} {left}")
            elif isinstance(node, ast.BoolOp) and len(node.values) == 2:
                a, b = _span(src, node, starts)
                parts = [ast.get_source_segment(src, v) for v in node.values]
                add(fn, "func_pm_op_change", node, a, b, f" {'or' if isinstance(node.op, ast.And) else 'and'} ".join(parts))
            elif isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub)):
                a, b = _span(src, node, starts)
                left, right = ast.get_source_segment(src, node.left), ast.get_source_segment(src, node.right)
                add(fn, "func_pm_op_change", node, a, b, f"{left} {'-' if isinstance(node.op, ast.Add) else '+'} {right}")
            elif (isinstance(node, ast.Constant) and type(node.value) is int and 0 <= node.value < 1000):
                a, b = _span(src, node, starts)
                add(fn, "func_pm_op_change_const", node, a, b, str(node.value + (1 if node.value % 2 == 0 else -1)))
            elif isinstance(node, ast.If):
                a, b = _span(src, node.test, starts)
                add(fn, "func_pm_ctrl_invert_if", node, a, b, f"not ({ast.get_source_segment(src, node.test)})")
            if isinstance(node, ast.Try) and len(node.handlers) >= 2:
                for h in node.handlers:
                    a, b = _line_span(src, h, starts)
                    add(fn, "func_pm_remove_wrapper", h, a, b, "")
            if isinstance(node, (ast.If, ast.Assign, ast.AugAssign, ast.For, ast.Try, ast.With)):
                parent_bodies = [getattr(p, f) for p in ast.walk(fn) for f in ("body", "orelse", "finalbody")
                                 if isinstance(getattr(p, f, None), list) and node in getattr(p, f)]
                if not parent_bodies or len(parent_bodies[0]) < 2:
                    continue  # removing the only statement of a block would not parse
                a, b = _line_span(src, node, starts)
                strategy = {ast.If: "func_pm_remove_cond", ast.For: "func_pm_remove_loop"}.get(
                    type(node), "func_pm_remove_assign" if isinstance(node, (ast.Assign, ast.AugAssign)) else None)
                if strategy:
                    add(fn, strategy, node, a, b, "")
    return out


# ---- the experiment ---------------------------------------------------------------------------------------

def passing_apps(roots: list[Path]) -> list[Path]:
    """`app` folders of runs that passed the gate (they have a bundle)."""
    found = []
    for root in roots:
        for bundle in sorted(Path(root).rglob("bundle.zip")):
            app = bundle.parent / "app"
            if (app / "contract.json").exists() and all((app / p).exists() for p in MUTABLE):
                found.append(app)
    return found


def build_request(app: Path, result, contract: Contract, run_id: str) -> tuple[RepairRequest | None, localize.RepairPlan | None]:
    """The repair request the pipeline would send for this gate failure (function units only), or None when
    the failure cannot be localized to functions (the pipeline would then send whole files to the base model)."""
    from .pipeline import failure_evidence, repair_log

    log = failure_evidence(result, "python")
    sources = {p: (app / p).read_text(encoding="utf-8") for p in localize.PY_REPAIRABLE if (app / p).exists()}
    plan = localize.plan_python(sources, result.failures, result.logs.get("backend", "") + "\n" + log)
    if plan is None:
        return None, None
    log = repair_log(result, "python", plan, contract, log)
    permitted = list(dict.fromkeys([*plan.files, *(localize.target_path(k) for k in plan.files)]))
    failed = result.first_failed
    req = RepairRequest(
        run_id=run_id, contract_sha256=contract.sha256, snapshot_hash="mutant", language="python",
        permitted_paths=permitted, files=plan.files, context_files=plan.context,
        failure=FailureEvidence(check=failed.name, failing_tests=[f.nodeid for f in result.failures],
                                log_excerpt=log[:7000]),
        remaining_budget=1,
    )
    return req, plan


def make(roots: list[Path], out: Path, gate_runner, *, per_app: int = 8, max_tries: int = 30, seed: int = 17,
         log=print) -> dict:
    out = Path(out)
    cases_dir = out / "cases"
    cases_dir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    cases, stats = [], {"apps": 0, "tried": 0, "not_caught": 0, "other_check": 0, "not_localized": 0, "kept": 0}
    seen_code = set()
    for app in passing_apps(roots):
        code = hashlib.sha256("".join((app / p).read_text(encoding="utf-8") for p in MUTABLE).encode()).hexdigest()
        if code in seen_code:  # the same backend twice (e.g. a fixture app re-run): mutate it once
            continue
        seen_code.add(code)
        try:
            contract = Contract.model_validate_json((app / "contract.json").read_text(encoding="utf-8"))
        except ValueError as e:  # an older run whose contract predates a stricter rule: its app is fine, skip it
            stats["skipped_apps"] = stats.get("skipped_apps", 0) + 1
            log(f"{app}: skipped, its saved contract no longer validates ({' '.join(str(e).split())[:160]})")
            continue
        stats["apps"] += 1
        log(f"{app}:")
        pool = [m for p in MUTABLE for m in mutations(p, (app / p).read_text(encoding="utf-8"))]
        # Spread over strategies first: shuffle, then round-robin by strategy.
        rng.shuffle(pool)
        by_strategy: dict[str, list[Mutation]] = {}
        for m in pool:
            by_strategy.setdefault(m.strategy, []).append(m)
        order = []
        while any(by_strategy.values()):
            for k in sorted(by_strategy):
                if by_strategy[k]:
                    order.append(by_strategy[k].pop())
        kept_here = 0
        for m in order[:max_tries]:
            if kept_here >= per_app:
                break
            stats["tried"] += 1
            with tempfile.TemporaryDirectory(prefix="svaga-mutant-") as tmp:
                work = Path(tmp) / "app"
                shutil.copytree(app, work, ignore=shutil.ignore_patterns("node_modules", "__pycache__"))
                (work / m.path).write_text(m.source, encoding="utf-8")
                result = gate_runner.run(work)
                failed = result.first_failed
                if result.infra_error:
                    log(f"  {m.function} {m.strategy}: infrastructure error, skipped")
                    continue
                if failed is None:
                    stats["not_caught"] += 1
                    log(f"  {m.function} {m.strategy}: tests still pass (not caught)")
                    continue
                if failed.name not in ("contract", "api_tests"):
                    stats["other_check"] += 1
                    log(f"  {m.function} {m.strategy}: failed {failed.name}, not a function bug, skipped")
                    continue
                case_id = f"case-{len(cases) + 1:04d}"
                req, plan = build_request(work, result, contract, case_id)
                if req is None:
                    stats["not_localized"] += 1
                    log(f"  {m.function} {m.strategy}: caught by {failed.name}, but not localized to a function")
                    continue
                target = cases_dir / case_id
                shutil.copytree(work, target / "app")
            hit = any(localize._FUNC_KEY.match(k) and localize._FUNC_KEY.match(k).group("name") == m.function
                      and localize.target_path(k) == m.path for k in req.files)
            failure = {"run_id": case_id, "gate_round": 1, "failed_check": failed.name,
                       "infra_error": result.infra_error, "checks": [c.model_dump() for c in result.checks],
                       "failures": [asdict(f) for f in result.failures], "logs": result.logs}
            (target / "failure.json").write_text(json.dumps(failure, indent=2, default=str) + "\n", encoding="utf-8")
            (target / "repair_request.json").write_text(req.model_dump_json(indent=2), encoding="utf-8")
            meta = {"source_app": app.as_posix(), "path": m.path, "function": m.function, "strategy": m.strategy,
                    "line": m.line, "before": m.before, "after": m.after, "units": list(req.files),
                    "localized_to_broken_function": hit}
            (target / "mutation.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
            cases.append({"id": case_id, "source": app.as_posix(), "failed_check": failed.name,
                          "strategy": m.strategy, "sha256": _hash_dir(target)})
            kept_here += 1
            stats["kept"] += 1
            log(f"  {case_id}: {m.path} {m.function} {m.strategy} -> {failed.name}; "
                f"localizer {'found' if hit else 'MISSED'} the broken function")
    manifest = {"version": SET_VERSION, "language": "python", "kind": "mutants", "stats": stats, "cases": cases,
                "set_sha256": hashlib.sha256(json.dumps([{k: c[k] for k in ("id", "sha256")} for c in cases],
                                                        sort_keys=True).encode()).hexdigest()}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest
