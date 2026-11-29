"""Pre-gate repair: send a Python function that a pre-gate check rejected to the repair agent (the fine-tuned
model) before asking the writing agent to rewrite the whole file.

The database and backend agents' answers are checked before the gate (mixed SQL placeholders, rows indexed by
position, syntax). Those are real generator bugs inside one Python function, the kind of bug the repair model was
fine-tuned on (batches 10 and 11: 9 and 13 per batch). Until now the writing agent rewrote the file instead, so
the repair model never saw them. If the repair does not pass the same checks, the agent's normal retry follows,
so nothing is lost.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass

from svaga_contracts import FailureEvidence, RepairRequest

from . import localize
from .parsing import parse_files

PYTHON_FILES = ("backend/app/repository.py", "backend/app/routes.py")
_LINES = re.compile(r"(?P<file>repository|routes)\.py lines? \[?(?P<lines>[\d, ]+)\]?")
_SYNTAX = re.compile(r"(?P<path>backend/app/(?:repository|routes)\.py) is not valid Python: line (?P<line>\d+)")
_POSITIONAL = re.compile(r"routes\.py indexes a row by position \(`(?P<expr>[^`]+)`\)")


@dataclass
class Attempt:
    agent: str
    reason: str
    units: list[str]
    model: str | None = None
    text: str | None = None  # the corrected answer (all files), None if the repair produced nothing usable
    error: str | None = None
    answer: dict[str, str] | None = None  # what the repair model returned, per unit (kept for the run log)


def locate(files: dict[str, str], reason: str) -> dict[str, list[int]]:
    """Lines named by a pre-gate rejection, per Python file."""
    found: dict[str, list[int]] = {}
    for m in _LINES.finditer(reason):
        path = f"backend/app/{m.group('file')}.py"
        found.setdefault(path, []).extend(int(n) for n in re.findall(r"\d+", m.group("lines")))
    for m in _SYNTAX.finditer(reason):
        found.setdefault(m.group("path"), []).append(int(m.group("line")))
    m = _POSITIONAL.search(reason)
    if m and "backend/app/routes.py" in files:
        found.setdefault("backend/app/routes.py", []).extend(
            n for n, line in enumerate(files["backend/app/routes.py"].splitlines(), 1) if m.group("expr") in line)
    return {p: sorted(set(ls)) for p, ls in found.items() if p in files and ls}


def plan(files: dict[str, str], reason: str, max_units: int = 3) -> localize.RepairPlan | None:
    """The functions holding the rejected lines (or windows around them when the file does not parse)."""
    units: dict[str, str] = {}
    context: dict[str, str] = {}
    for path, lines in locate(files, reason).items():
        src = files[path]
        try:
            ast.parse(src)
            parses = True
        except SyntaxError:
            parses = False
        if parses:
            names = list(dict.fromkeys(n for n in (localize.function_at(src, ln) for ln in lines) if n))
            for name in names[:max_units - len(units)]:
                found = localize.function_source(src, name)
                if found:
                    units[f"{path} (function {name})"] = found[0]
            if names:
                context[f"{path} (outline of the rest of the file)"] = localize.outline(src)
        else:
            src_lines = src.splitlines()
            for a, b in localize.windows(src, lines)[:max_units - len(units)]:
                units[localize.window_key(path, a, b)] = "\n".join(src_lines[a - 1:b])
    if not units:
        return None
    return localize.RepairPlan("function" if all("(function " in k for k in units) else "window", units, context,
                               "pre-gate check: " + reason[:200])


def _request(units: dict[str, str], context: dict[str, str], report: str, run_id: str, sha: str) -> RepairRequest:
    permitted = list(dict.fromkeys([*units, *(localize.target_path(k) for k in units)]))
    return RepairRequest(run_id=run_id, contract_sha256=sha, snapshot_hash="pre-gate", language="python",
                         permitted_paths=permitted, files=units, context_files=context,
                         failure=FailureEvidence(check="pre_gate", failing_tests=[], log_excerpt=report[:8000]),
                         remaining_budget=0)


def attempt(client, agent: str, text: str, reason: str, *, run_id: str, contract_sha256: str) -> Attempt:
    """Repair the rejected answer `text`. Each rejected function is its own request, one function per call as in
    the repair model's training data; line windows (a file that does not parse) go in one request. Returns the
    corrected answer (every file of the original answer, repaired functions spliced in) for the caller to check."""
    try:
        files = parse_files(text)
    except Exception as e:  # noqa: BLE001 - no files, nothing to repair
        return Attempt(agent, reason, [], error=f"no files in the answer: {e}")
    p = plan({k: v for k, v in files.items() if k in PYTHON_FILES}, reason)
    if p is None:
        return Attempt(agent, reason, [], error="the rejection names no Python function")
    out = Attempt(agent, reason, list(p.files), answer={})
    batches = [{k: v} for k, v in p.files.items()] if p.mode == "function" else [p.files]
    current = dict(files)
    for units in batches:
        names = ", ".join(k.split("(function ")[-1].rstrip(")") for k in units)
        report = ("Issue report:\nThe generated code was rejected by a pre-gate check before it ran:\n"
                  f"{reason[:2500]}\n\nFix {names} so this check passes. Change nothing else.")
        req = _request(units, p.context, report, run_id, contract_sha256)
        try:
            resp = client.repair(req)
            out.model = resp.model
            out.answer.update({k: v[:3000] for k, v in resp.files.items()})
            bad = [k for k in resp.files if k not in req.permitted_paths]
            if bad:
                out.error = f"answered for units not asked: {bad}"
                return out
            current.update(localize.apply_repair(lambda path: current[path], resp.files, list(units)))
        except Exception as e:  # noqa: BLE001 - any failure means: fall back to the agent's own retry
            out.error = f"{names}: {str(e)[:280]}"
            return out
    if current == files:
        out.error = "the repair returned the code unchanged"
        return out
    out.text = "RATIONALE: pre-gate repair.\n\n" + "\n\n".join(
        f"### FILE: {path}\n```{'python' if path.endswith('.py') else 'sql'}\n{src.rstrip()}\n```"
        for path, src in current.items())
    return out


# ---- replay: run the repair model on the pre-gate rejections recorded in past runs ------------------------------

def _python_rejection(agent: str, text: str) -> str | None:
    """The reason a Python pre-gate check gives for this recorded answer, or None if it passes them."""
    from . import agents

    try:
        files = parse_files(text)
        agents._check_python({k: v for k, v in files.items() if k.endswith(".py")})
        if agent == "database_agent" and "backend/app/repository.py" in files:
            agents.check_repository(files["backend/app/repository.py"])
        if agent == "backend_agent" and "backend/app/routes.py" in files:
            agents.check_routes(files["backend/app/routes.py"])
    except Exception as e:  # noqa: BLE001
        return str(e)
    return None


def replay(roots: list, client, out_dir, label: str) -> dict:
    """Every recorded database/backend answer under the given run folders that a Python pre-gate check rejects
    becomes a case; the repair model gets it exactly as in a run, and its fix is checked again. Answers that
    no Python check rejects (or that name no function) are skipped."""
    import json
    from pathlib import Path

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    for root in roots:
        for rec in sorted(Path(root).glob("**/llm/*-*_agent.json")):
            agent = rec.stem.split("-", 1)[1]
            if agent not in ("database_agent", "backend_agent"):
                continue
            text = json.loads(rec.read_text(encoding="utf-8")).get("answer", "")
            reason = _python_rejection(agent, text)
            if not reason or not locate({k: v for k, v in _safe_files(text).items() if k in PYTHON_FILES}, reason):
                continue
            a = attempt(client, agent, text, reason, run_id=str(rec), contract_sha256="replay")
            after = _python_rejection(agent, a.text) if a.text else None
            fixed = a.text is not None and after is None
            row = {"case": str(rec), "agent": agent, "units": a.units, "fixed": fixed, "model": a.model,
                   "error": a.error or (f"still rejected: {after[:300]}" if after else None),
                   "reason": reason[:300], "answer": a.answer}
            rows.append(row)
            with (out_dir / "results.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps(row) + "\n")
    summary = {"label": label, "cases": len(rows), "fixed": sum(r["fixed"] for r in rows),
               "model": next((r["model"] for r in rows if r["model"]), None)}
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def _safe_files(text: str) -> dict[str, str]:
    try:
        return parse_files(text)
    except Exception:  # noqa: BLE001
        return {}
