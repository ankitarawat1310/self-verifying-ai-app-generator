"""Fault localizer: send the repair agent only the code that is broken, then splice the fix back in.

The fine-tuned repair model is trained on SWE-smith function pairs: one buggy function, an outline of the
rest of its file, the failing tests and the error, and it answers with that one function fixed. This module
gives it exactly that at runtime, instead of whole files that do not fit its context.

Repair units are named by self-describing keys, so a recorded repair request can be replayed later:
- "backend/app/routes.py (function create_company)"  a Python function, found again by name when spliced
- "frontend/src/App.tsx (lines 300-340)"              a window of lines around TypeScript errors
Whole-file keys ("backend/app/routes.py") are still used as the fallback.

Localization is deterministic (no model call): a traceback frame, or the route the failing test called.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field

from svaga_contracts import Contract

PY_REPAIRABLE = ("backend/app/routes.py", "backend/app/repository.py")
TSX = "frontend/src/App.tsx"

_FUNC_KEY = re.compile(r"^(?P<path>[^ ]+) \(function (?P<name>[\w.]+)\)$")
_WINDOW_KEY = re.compile(r"^(?P<path>[^ ]+) \(lines (?P<a>\d+)-(?P<b>\d+)\)$")
_FRAME = re.compile(r'File "[^"]*?(?P<path>backend/app/(?:routes|repository)\.py|app/(?:routes|repository)\.py)", '
                    r"line (?P<line>\d+), in (?P<func>\w+)")
_CALL = re.compile(r"\bapi\.(?P<method>get|post|put|patch|delete)\(\s*f?[\"'](?P<url>/api/(?:[^\"'{}?]|\{[^}]*\})*)")
_WHERE_CALL = re.compile(r"where <Response \[\d+[^\]]*\]> = (?P<method>get|post|put|patch|delete)\('(?P<url>/api/[^']*)'")
_CONTRACT_PARAM = re.compile(r"test_\w+\[(?P<plural>\w+)\]")
_TS_ERROR = re.compile(r"src/(?P<file>(?:sections/)?\w+\.tsx)\((?P<line>\d+),(?P<col>\d+)\): error (?P<code>TS\d+): "
                       r"(?P<msg>[^\n|]+)")
_TESTID = re.compile(r"get_by_test_id\(\s*[\"'](?P<id>[\w-]+)[\"']")

# Short hints for compiler errors that keep coming back in generated apps. They explain the error; the model
# still writes the fix.
TS_HINTS = {
    "TS2322": "A value that may be null or undefined is passed where React expects string | number. For an input "
              "value use `value={x ?? ''}`; the `x === null ? '' : x` form still fails when x is undefined.",
    "TS2304": "A name is used but never defined or imported. Types and API objects come from \"./api\": add them to "
              "the import from \"./api\".",
    "TS2339": "A property does not exist on that type. Use the field names exactly as in ./api.ts.",
    "TS2345": "An argument has the wrong type. Convert form strings to numbers with Number(...) where the API "
              "expects a number, and pass null for empty optional fields. If the expected type is never[], the "
              "state was created as useState([]) without a type: write useState<Customer[]>([]).",
    "TS18047": "The value may be null. Check it before use, or use `?? ''` / `?? 0`.",
    "TS18048": "The value may be undefined. Check it before use, or use `?? ''` / `?? 0`.",
}


@dataclass
class Candidate:
    path: str
    name: str  # qualified function name, e.g. create_company or Repo.create
    reason: str
    score: float


@dataclass
class RepairPlan:
    mode: str  # function | window | file
    files: dict[str, str]
    context: dict[str, str]
    reason: str
    candidates: list[Candidate] = field(default_factory=list)
    hints: list[str] = field(default_factory=list)


# ---- Python functions ------------------------------------------------------------------------------

def _functions(tree: ast.AST):
    stack: list[tuple[str, ast.AST]] = [("", tree)]
    while stack:
        prefix, node = stack.pop()
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                yield f"{prefix}{child.name}", child
                stack.append((f"{prefix}{child.name}.", child))
            elif isinstance(child, ast.ClassDef):
                stack.append((f"{prefix}{child.name}.", child))


def _span(node: ast.AST) -> tuple[int, int]:
    start = min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])])
    return start, node.end_lineno or node.lineno


def function_at(src: str, line: int) -> str | None:
    """Innermost function containing a 1-based line."""
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return None
    best, size = None, None
    for q, node in _functions(tree):
        a, b = _span(node)
        if a <= line <= b and (size is None or b - a < size):
            best, size = q, b - a
    return best


def function_source(src: str, name: str) -> tuple[str, int, int] | None:
    """(source including decorators, start, end) of a function by qualified name."""
    tree = ast.parse(src)
    lines = src.splitlines(keepends=True)
    for q, node in _functions(tree):
        if q == name:
            a, b = _span(node)
            return "".join(lines[a - 1:b]), a, b
    return None


def outline(src: str, skip: tuple[int, int] | None = None, max_chars: int = 2500) -> str:
    """Imports, constants and signatures of the rest of the file (same shape as the training data)."""
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return ""
    lines = src.splitlines()
    out = []
    for node in tree.body:
        end = node.end_lineno or node.lineno
        start = min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])])
        if skip and start >= skip[0] and end <= skip[1]:
            out.append("# ... (the function you may change) ...")
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            out.append(ast.get_source_segment(src, node) or "")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out += [ln.strip() for ln in lines[start - 1:node.lineno - 1]]  # decorators show the route
            out.append(lines[node.lineno - 1].rstrip() + " ...")
        elif isinstance(node, ast.ClassDef):
            out.append(lines[node.lineno - 1].rstrip())
        elif isinstance(node, ast.Assign):
            seg = ast.get_source_segment(src, node) or ""
            if len(seg) < 160:
                out.append(seg)
    text = "\n".join(x for x in out if x)
    return text if len(text) <= max_chars else text[:max_chars] + "\n# ... (outline truncated)"


def _route_functions(routes_src: str) -> dict[tuple[str, str], str]:
    """{(METHOD, normalised path): function name} from @router.<method>("<path>") decorators."""
    out = {}
    try:
        tree = ast.parse(routes_src)
    except SyntaxError:
        return out
    prefix = ""  # router = APIRouter(prefix="/api")
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) == "APIRouter":
            for kw in node.keywords:
                if kw.arg == "prefix" and isinstance(kw.value, ast.Constant):
                    prefix = str(kw.value.value).rstrip("/")
    for q, node in _functions(tree):
        for d in getattr(node, "decorator_list", []):
            if (isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute)
                    and d.func.attr in ("get", "post", "put", "patch", "delete") and d.args
                    and isinstance(d.args[0], ast.Constant) and isinstance(d.args[0].value, str)):
                out[(d.func.attr.upper(), _norm(prefix + d.args[0].value))] = q
    return out


def _norm(path: str) -> str:
    path = path.rstrip("/") or "/"
    path = re.sub(r"\{[^}]*\}", "{}", path)
    return re.sub(r"/(\d+|\{\})(?=/|$)", "/{}", path)


def _called_repository_functions(routes_src: str, route: str) -> list[str]:
    found = function_source(routes_src, route)
    if not found:
        return []
    names = []
    for node in ast.walk(ast.parse(_dedent(found[0]))):
        if isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id in ("repository", "repo"):
                names.append(f.attr)
            elif isinstance(f, ast.Name):
                names.append(f.id)
    return list(dict.fromkeys(names))


def localize_python(sources: dict[str, str], failures: list, backend_log: str) -> list[Candidate]:
    """Ranked functions to repair. Traceback frames first (they name the exact line), then the route the failing
    test called and the repository functions that route calls."""
    cands: dict[tuple[str, str], Candidate] = {}

    def add(path: str, name: str | None, reason: str, score: float) -> None:
        if not name or path not in sources:
            return
        key = (path, name)
        if key not in cands or cands[key].score < score:
            cands[key] = Candidate(path, name, reason, score)

    for m in _FRAME.finditer(backend_log or ""):
        path = m.group("path") if m.group("path").startswith("backend/") else "backend/" + m.group("path")
        name = function_at(sources.get(path, ""), int(m.group("line"))) or m.group("func")
        add(path, name, f"traceback frame at {path}:{m.group('line')}", 5.0)  # names the exact line: first
    routes_src = sources.get("backend/app/routes.py", "")
    route_map = _route_functions(routes_src)
    repo_src = sources.get("backend/app/repository.py", "")
    for f in failures:
        text = f"{getattr(f, 'nodeid', '')}\n{getattr(f, 'message', '')}"
        cm = _CONTRACT_PARAM.search(getattr(f, "nodeid", ""))
        plural = cm.group("plural") if cm else None
        calls = []
        failing_line = re.search(r"^>.*$", text, re.MULTILINE)  # pytest marks the failing line with ">"
        for m in _CALL.finditer(text):
            url = m.group("url")
            if plural:  # contract conformance tests are parametrised by entity: f"/api/{plural}"
                url = url.replace("{plural}", plural)
            upto = failing_line is None or m.start() < failing_line.end()
            calls.append(((m.group("method").upper(), _norm(url)), upto))
        # The asserted call: pytest's own "where <Response ...> = delete('/api/items/4')" line when present, else
        # the last call on or before the failing line. Its route AND the repository functions that route calls
        # rank above every other route the test touched: in the mutation experiment, 10 of 40 bugs sat in
        # repository.delete_x, and the GET route the test also called took the second slot instead.
        where = _WHERE_CALL.search(text)
        asserted = ((where.group("method").upper(), _norm(where.group("url"))) if where else
                    next((c for c, upto in reversed(calls) if upto), calls[-1][0] if calls else None))
        if where and asserted not in [c for c, _ in calls]:
            calls.append((asserted, True))
        for i, (call, _) in enumerate(reversed(calls)):
            route = route_map.get(call)
            if not route:
                continue
            top = call == asserted
            add("backend/app/routes.py", route, f"route for {call[0]} {call[1]} called by {f.nodeid}",
                4.0 if top else 2.0 - 0.1 * i)
            for name in _called_repository_functions(routes_src, route):
                if repo_src and function_source(repo_src, name):
                    add("backend/app/repository.py", name, f"called by route {route}", 3.5 if top else 1.0 - 0.1 * i)
    return sorted(cands.values(), key=lambda c: -c.score)


# ---- TypeScript windows ------------------------------------------------------------------------------

def ts_errors(text: str, file: str = "App.tsx") -> list[tuple[int, str, str]]:
    """Compiler errors in one file under frontend/src (App.tsx, or sections/<Name>.tsx)."""
    seen, out = set(), []
    for m in _TS_ERROR.finditer(text or ""):
        if m.group("file") != file:
            continue
        key = (int(m.group("line")), m.group("code"))
        if key not in seen:
            seen.add(key)
            out.append((int(m.group("line")), m.group("code"), m.group("msg").strip()))
    return out


def windows(src: str, lines: list[int], radius: int = 12, max_windows: int = 6) -> list[tuple[int, int]]:
    """Merged 1-based inclusive line windows around the given lines."""
    n = len(src.splitlines())
    spans = sorted((max(1, ln - radius), min(n, ln + radius)) for ln in lines if 1 <= ln <= n)
    merged: list[list[int]] = []
    for a, b in spans:
        if merged and a <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return [(a, b) for a, b in merged[:max_windows]]


def window_key(path: str, a: int, b: int) -> str:
    return f"{path} (lines {a}-{b})"


def testid_lines(src: str, failures: list) -> list[int]:
    ids = {m.group("id") for f in failures for m in _TESTID.finditer(getattr(f, "message", ""))}
    return [i for i, line in enumerate(src.splitlines(), 1) if any(f'"{t}"' in line or f"'{t}'" in line for t in ids)]


# ---- plans ----------------------------------------------------------------------------------------------

def compact_contract(contract: Contract, ui: bool) -> str:
    import json

    data = {"spec": contract.spec.model_dump(mode="json")}
    if ui:
        data["ui"] = contract.ui
    return json.dumps(data, indent=1)


def plan_python(sources: dict[str, str], failures: list, backend_log: str, *, max_functions: int = 2) -> RepairPlan | None:
    cands = localize_python(sources, failures, backend_log)
    if not cands:
        return None
    files, context = {}, {}
    chosen = []
    for c in cands:
        found = function_source(sources[c.path], c.name)
        if not found:
            continue
        src, a, b = found
        files[f"{c.path} (function {c.name})"] = src
        chosen.append(c)
        if len(chosen) >= max_functions:
            break
    if not files:
        return None
    for path in PY_REPAIRABLE:
        if path in sources:
            skips = [function_source(sources[path], c.name) for c in chosen if c.path == path]
            skip = (skips[0][1], skips[0][2]) if skips and skips[0] else None
            context[f"{path} (outline of the rest of the file)"] = outline(sources[path], skip)
    reason = "; ".join(f"{c.name} ({c.reason})" for c in chosen)
    return RepairPlan("function", files, context, reason, cands)


def plan_typescript_files(sources: dict[str, str], check: str, failures: list, log: str) -> RepairPlan | None:
    """Like plan_typescript, over every frontend file the agent wrote (App.tsx, or one module per entity): only the
    files with compiler errors, or with the data-testid values the failing browser test uses, become units."""
    plans = []
    for path, src in sources.items():
        rel = path.removeprefix("frontend/src/")
        if check == "frontend_build" and not ts_errors(log, rel):
            continue
        if check != "frontend_build" and not testid_lines(src, failures):
            continue
        plan = plan_typescript(src, check, failures, log, path=path)
        if plan is not None:
            plans.append(plan)
    if not plans:
        return None
    if len(plans) == 1:
        return plans[0]
    # Several files: keep the repair request within what the 16K-token models can read.
    kept, size = [], 0
    for plan in plans:
        n = sum(len(v) for v in plan.files.values())
        if kept and size + n > 16000:
            continue
        kept.append(plan)
        size += n
    plans = kept
    files, context, hints = {}, {}, []
    for plan in plans:
        files.update(plan.files)
        context.update(plan.context)
        hints += [h for h in plan.hints if h not in hints]
    return RepairPlan("window", files, context, "; ".join(p.reason for p in plans), hints=hints)


def plan_typescript(src: str, check: str, failures: list, log: str, path: str = TSX) -> RepairPlan | None:
    if check == "frontend_build":
        errs = ts_errors(log, path.removeprefix("frontend/src/"))
        lines = [e[0] for e in errs]
        hints = [f"{code}: {TS_HINTS[code]}" for code in dict.fromkeys(e[1] for e in errs) if code in TS_HINTS]
        why = f"{len(errs)} TypeScript error(s)"
    else:
        lines = testid_lines(src, failures)
        hints = ["Native HTML validation (required, min, max, pattern and number step) can prevent onSubmit. "
                 "Inspect the submit handler and error state as well as the JSX. Use form noValidate "
                 "when API validation must produce inline errors; preserve server-side validation."]
        why = "lines that render the data-testid values the failing browser test uses"
        # Small components fit comfortably and their handlers are essential
        # context for browser failures; keep edit-block format for precise edits.
        if lines and len(src) <= 16000:
            return RepairPlan("window", {window_key(path, 1, len(src.splitlines())): src}, {},
                              "browser failure: complete component including handlers, state and form", hints=hints)
    spans = windows(src, lines)
    if not spans:
        return None
    src_lines = src.splitlines()
    files = {window_key(path, a, b): "\n".join(src_lines[a - 1:b]) for a, b in spans}
    name = path.rsplit("/", 1)[-1]
    context = {f"{name} prefix (state and handlers, read-only)": src[:10000]} if check != "frontend_build" else {}
    return RepairPlan("window", files, context, f"{why}, in {len(spans)} window(s)", hints=hints)


# ---- splicing --------------------------------------------------------------------------------------------

class SpliceError(ValueError):
    pass


def target_path(key: str) -> str:
    for rx in (_FUNC_KEY, _WINDOW_KEY):
        m = rx.match(key)
        if m:
            return m.group("path")
    return key


def _resolve_units(read, files: dict[str, str], units: list[str]) -> dict[str, str]:
    """Models often answer a unit under the bare file heading ("### FILE: frontend/src/App.tsx" for a window).
    Map such an answer back to the unit that was asked for, so a fragment never replaces a whole file
    (batch 5: three apps were destroyed this way)."""
    out = {}
    for key, body in files.items():
        if _FUNC_KEY.match(key) or _WINDOW_KEY.match(key) or key in units:
            out[key] = body
            continue
        asked = [u for u in units if target_path(u) == key]
        if not asked:
            out[key] = body
            continue
        if len(asked) == 1:
            out[asked[0]] = body
            continue
        named = [u for u in asked if _FUNC_KEY.match(u)]
        if named and len(named) == len(asked):  # several functions: split the answer by function name
            try:
                tree = ast.parse(_dedent(body))
            except SyntaxError as e:
                raise SpliceError(f"the repaired code for {key} does not parse: {e}") from None
            lines = _dedent(body).splitlines(keepends=True)
            for q, node in _functions(tree):
                unit = f"{key} (function {q})"
                if unit in asked:
                    a, b = _span(node)
                    out[unit] = "".join(lines[a - 1:b])
            if any(f"{key} (function" in u for u in out):
                continue
        wins = [u for u in asked if _WINDOW_KEY.match(u)]
        if wins:  # several windows: the fragment belongs to the window it most resembles
            import difflib

            lines = read(key).splitlines()

            def original(u: str, lines: list[str] = lines) -> str:
                m = _WINDOW_KEY.match(u)
                return "\n".join(lines[int(m.group("a")) - 1:int(m.group("b"))])

            scored = sorted(((difflib.SequenceMatcher(None, original(u), body).ratio(), u) for u in wins), reverse=True)
            if scored[0][0] >= 0.5 and (len(scored) == 1 or scored[0][0] - scored[1][0] >= 0.1):
                out[scored[0][1]] = body
                continue
        whole = read(key)
        if len(body) >= 0.8 * len(whole):  # really a whole new file
            out[key] = body
            continue
        raise SpliceError(f"the answer for {key} is a fragment ({len(body)} of {len(whole)} characters) and "
                          f"cannot be matched to one of {asked}")
    return out


def apply_repair(read, files: dict[str, str], units: list[str] | None = None) -> dict[str, str]:
    """Turn repair answer units (function, window or whole-file keys) into complete new file contents.
    read(path) returns the current file; units are the keys that were asked for. Windows are spliced bottom-up
    so line numbers stay valid. A whole-file answer much shorter than the file is refused."""
    if units:
        files = _resolve_units(read, files, units)
    out: dict[str, str] = {}

    def current(path: str) -> str:
        return out[path] if path in out else read(path)

    windows_by_file: dict[str, list[tuple[int, int, str]]] = {}
    for key, body in files.items():
        fm, wm = _FUNC_KEY.match(key), _WINDOW_KEY.match(key)
        if fm:
            path, name = fm.group("path"), fm.group("name")
            src = current(path)
            found = function_source(src, name)
            if not found:
                raise SpliceError(f"function {name} not found in {path}")
            _, a, b = found
            new = body.rstrip("\n")
            indent = len(src.splitlines()[a - 1]) - len(src.splitlines()[a - 1].lstrip())
            try:
                ast.parse(_dedent(new))
            except SyntaxError as e:
                raise SpliceError(f"the repaired {name} does not parse: {e}") from None
            if indent and not new.startswith(" " * indent):
                new = "\n".join((" " * indent + ln) if ln.strip() else ln for ln in new.splitlines())
            lines = src.splitlines()
            merged = "\n".join(lines[:a - 1] + new.splitlines() + lines[b:]) + "\n"
            try:
                ast.parse(merged)
            except SyntaxError as e:
                raise SpliceError(f"{path} does not parse after the repair: {e}") from None
            out[path] = merged
        elif wm:
            windows_by_file.setdefault(wm.group("path"), []).append((int(wm.group("a")), int(wm.group("b")), body))
        else:
            old = read(key) if units is not None else ""
            if old and len(body) < 0.5 * len(old):
                raise SpliceError(f"the new {key} is less than half the size of the old one; refusing to replace it")
            out[key] = body
    for path, spans in windows_by_file.items():
        lines = current(path).splitlines()
        for a, b, body in sorted(spans, key=lambda s: -s[0]):
            lines = lines[:a - 1] + body.rstrip("\n").splitlines() + lines[b:]
        out[path] = "\n".join(lines) + "\n"
    return out


def _dedent(src: str) -> str:
    import textwrap

    return textwrap.dedent(src)


# ---- issue report ---------------------------------------------------------------------------------------

_DOCSTRING = re.compile(r'"""(?P<doc>[^"\n]{5,300})"""')
_AC_ID = re.compile(r"test_ac_(?P<n>\d+)")


def issue_report(failures: list, contract: Contract | None, max_tests: int = 3) -> str:
    """A short plain-language summary of the failure, in the "Issue report:" form of the training data
    (SWE-smith examples open with an issue report; the runtime evidence is pytest output and a traceback)."""
    rules = {a.id: a.description for a in contract.spec.acceptance} if contract else {}
    lines = []
    for f in failures[:max_tests]:
        nodeid, msg = getattr(f, "nodeid", ""), getattr(f, "message", "")
        name = nodeid.split("::")[-1]
        m = _AC_ID.search(name)
        rule = rules.get(f"AC-{m.group('n')}") if m else None
        doc = _DOCSTRING.search(msg)
        expected = rule or (doc.group("doc").strip() if doc else None)
        error = next((ln[1:].strip() for ln in msg.splitlines() if ln.startswith("E ") and ln[1:].strip()), None)
        error = error or next((ln.strip() for ln in msg.splitlines() if ln.strip()), "it fails")
        text = f"{name} fails"
        if expected:
            text += f". Expected behaviour: {expected}"
        lines.append(f"{text}. Observed: {error[:240]}")
    more = len(failures) - max_tests
    if more > 0:
        lines.append(f"{more} more failing test(s) listed below.")
    return "Issue report:\n" + "\n".join(lines) if lines else ""
