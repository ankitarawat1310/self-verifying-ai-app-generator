"""Generation agents. Each one calls the model, checks the output, and retries once with the error
if the output is unusable. They never see later stages' output: the Test writer never sees code."""

from __future__ import annotations

import ast
import json
import re
from dataclasses import dataclass, field

from pydantic import ValidationError

from svaga_contracts import AppSpec, Contract, link_fields
from svaga_contracts.examples import INVENTORY_SPEC, MVP_REQUEST

from . import prompts
from .frontend_check import check_numeric_formatting, check_typescript, check_typescript_files
from .llm import LLM, LLMResult
from .parsing import ParseError, extract_json, extract_rationale, parse_files, strip_thinking
from .workspace import (
    BACKEND_AGENT_FILES,
    DB_AGENT_FILES,
    FRONTEND_AGENT_FILES,
    SECTIONS_DIR,
    render_schemas_py,
    repository_api,
)

MAX_ATTEMPTS = 3


class AgentError(RuntimeError):
    def __init__(self, message: str, output: AgentOutput | None = None):
        super().__init__(message)
        self.output = output


@dataclass
class AgentOutput:
    files: dict[str, str] = field(default_factory=dict)
    rationale: str | None = None
    model: str | None = None
    tokens: int = 0
    attempts: int = 1
    spec: AppSpec | None = None
    rejections: list[str] = field(default_factory=list)  # why earlier answers were refused (pre-gate checks)
    pre_gate_repairs: list[dict] = field(default_factory=list)  # repair-model attempts on rejected answers


def _contract_brief(contract: Contract, *, include_ddl: bool = True) -> str:
    parts = [
        "## Contract (frozen; do not change it)",
        "### App spec",
        json.dumps(contract.spec.model_dump(mode="json"), indent=2),
        "### OpenAPI",
        json.dumps(contract.openapi, indent=2),
        "### UI conventions (data-testid values)",
        json.dumps(contract.ui, indent=2),
    ]
    if include_ddl:
        parts += ["### SQL schema (001_init.sql)", contract.ddl]
    return "\n\n".join(parts)


def _check_python(files: dict[str, str]) -> None:
    for path, src in files.items():
        if path.endswith(".py"):
            try:
                ast.parse(src)
            except SyntaxError as e:
                raise ParseError(f"{path} is not valid Python: line {e.lineno}: {e.msg}") from e


_EXACT_LEN = re.compile(r"assert\s+len\(.*\)\s*==\s*\d")
_API_IMPORT = re.compile(r"import\s*(?:type\s*)?\{([^}]*)\}\s*from\s*[\"'](?:\.\./|\./)api[\"']")
_API_EXPORT = re.compile(r"export\s+(?:class|interface|const|type|function)\s+(\w+)")


def check_fixture_timing(src: str, path: str) -> None:
    """The shared unique fixture is supplied at test execution, never collection."""
    class Visitor(ast.NodeVisitor):
        def visit_Call(self, node):
            if isinstance(node.func, ast.Name) and node.func.id == "unique":
                raise ParseError(f"{path} line {node.lineno}: unique() is a pytest fixture and cannot "
                                 "be called at module scope, in decorators or default arguments. "
                                 "Parametrize literal values and create unique values inside the test "
                                 "body with unique included in the test parameters.")
            self.generic_visit(node)

        def visit_FunctionDef(self, node):
            for item in [*node.decorator_list, *node.args.defaults,
                         *(d for d in node.args.kw_defaults if d is not None)]:
                self.visit(item)
            # Function bodies execute later, after pytest injects fixtures.

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_Lambda(self, node):
            for item in [*node.args.defaults, *(d for d in node.args.kw_defaults if d is not None)]:
                self.visit(item)

    Visitor().visit(ast.parse(src))


def check_tests(files: dict[str, str], contract: Contract | None = None) -> None:
    """Tests that cannot pass against a correct app are caught here, because repairs may never edit tests."""
    src = files.get("tests/test_api.py", "")
    check_fixture_timing(src, "tests/test_api.py")
    if contract is not None:
        check_status_codes(src, contract)
        check_contract_routes(src, contract)
        check_conflicts_need_unique(src, contract)
        from .test_consistency import duplicate_status_conflicts, valid_body_expects_422
        conflicts = {**valid_body_expects_422(src, contract), **duplicate_status_conflicts(src, contract)}
        if conflicts:
            raise ParseError("\n".join(conflicts.values()))
    for n, line in enumerate(src.splitlines(), 1):
        if _EXACT_LEN.search(line):
            raise ParseError(
                f"tests/test_api.py line {n}: `{line.strip()}` asserts an exact list length. The database already "
                "holds seed rows and rows from other tests, so check that the items you created are in the list."
            )
    check_unique_in_assertions(src, "tests/test_api.py")
    check_retyped_unique(src, "tests/test_api.py")
    check_no_order_assertions(src, "tests/test_api.py")


def check_conflicts_need_unique(src: str, contract: Contract) -> None:
    """409 is only possible for an entity with a unique field: a test expecting it from another entity's create or
    update can never pass against a correct app (batch 9, fsb-000001: duplicate report titles)."""
    import ast

    try:
        tree = ast.parse(src)
    except SyntaxError:
        return
    no_unique = {e.plural for e in contract.spec.entities if not any(f.unique for f in e.fields)}
    lines = src.splitlines()
    for fn in [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name.startswith("test_")]:
        last = None
        for line in lines[fn.lineno - 1:fn.end_lineno]:
            m = re.search(r"\bapi\.(?:post|put|patch)\(\s*f?[\"']/api/(\w+)", line)
            if m:
                last = m.group(1)
            if last in no_unique and re.search(r"status_code\s*==\s*409\b", line):
                raise ParseError(
                    f"tests/test_api.py {fn.name} expects 409 from /api/{last}, but {last} has no unique field, so "
                    "the API accepts duplicates (201). Test duplicates only for fields the contract marks unique."
                )


def check_contract_routes(src: str, contract: Contract) -> None:
    """Every api call must hit a route in the contract (batch 8 rerun, fsb-000022: GET /api/call_logs/report, which
    the API reads as call log id "report" and answers 422). Repair cannot add routes the tests invent."""
    import ast

    try:
        tree = ast.parse(src)
    except SyntaxError:
        return
    routes: dict[tuple[str, ...], set[str]] = {}
    for path, ops in contract.openapi["paths"].items():
        key = tuple("{}" if seg.startswith("{") else seg for seg in path.strip("/").split("/"))
        routes.setdefault(key, set()).update(m for m in ops if m in ("get", "post", "put", "patch", "delete"))

    def literal_path(node: ast.AST) -> str | None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.JoinedStr):
            return "".join(v.value if isinstance(v, ast.Constant) else "{}" for v in node.values)
        return None

    def matches(segs: list[str], key: tuple[str, ...]) -> bool:
        return len(segs) == len(key) and all(
            k == s or (k == "{}" and (s == "{}" or s.lstrip("-").isdigit())) for s, k in zip(segs, key, strict=True))

    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name) and node.func.value.id == "api" and node.args):
            continue
        method, path = node.func.attr, literal_path(node.args[0])
        if method not in ("get", "post", "put", "patch", "delete") or not path or not path.startswith("/api/"):
            continue
        segs = path.split("?")[0].strip("/").split("/")
        keys = [k for k in routes if matches(segs, k)]
        if not keys or not any(method in routes[k] for k in keys):
            allowed = sorted(f"{m.upper()} /{'/'.join(k)}" for k, ms in routes.items() for m in ms)
            raise ParseError(
                f"tests/test_api.py line {node.lineno}: {method.upper()} {path} is not a contract route. Test only "
                f"these routes: {', '.join(allowed)}."
            )


def check_no_order_assertions(src: str, path: str) -> None:
    """List order is checked once, by the fixed contract test (newest first). A generated test that also asserts
    order can only agree with it or block the release, and repairs may not edit tests (batch 8, fsb-000003:
    `assert name1_index < name2_index` asked for oldest first, so no app could pass both)."""
    import ast

    try:
        tree = ast.parse(src)
    except SyntaxError:
        return

    def is_index_call(node: ast.AST) -> bool:
        return (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "index")

    def is_sorted_call(node: ast.AST) -> bool:
        return isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "sorted"

    for fn in [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
        positions = {t.id for n in ast.walk(fn) if isinstance(n, ast.Assign) and is_index_call(n.value)
                     for t in n.targets if isinstance(t, ast.Name)}
        for node in ast.walk(fn):
            if not (isinstance(node, ast.Assert) and isinstance(node.test, ast.Compare)):
                continue
            parts = [node.test.left, *node.test.comparators]
            inner = [n for p in parts for n in ast.walk(p)]
            ordered = any(isinstance(op, (ast.Lt, ast.Gt, ast.LtE, ast.GtE)) for op in node.test.ops) and any(
                is_index_call(n) or (isinstance(n, ast.Name) and n.id in positions) for n in inner)
            if ordered or any(is_sorted_call(n) for n in inner):
                raise ParseError(
                    f"{path} {fn.name} line {node.lineno}: asserts list order. The fixed contract tests already "
                    "check that lists are newest first; assert only that the items you created are in the list."
                )


_METHOD_CALL = re.compile(r"\bapi\.(get|post|put|patch|delete)\(")
_STATUS_ASSERT = re.compile(r"status_code\s*==\s*(\d{3})")


def contract_status_codes(contract: Contract) -> dict[str, set[int]]:
    """Every status code the contract's routes can return, by HTTP method (422 is always possible)."""
    out: dict[str, set[int]] = {}
    for ops in contract.openapi["paths"].values():
        for method, op in ops.items():
            if isinstance(op, dict) and "responses" in op:
                out.setdefault(method, {422}).update(int(c) for c in op["responses"] if c.isdigit())
    return out


def check_status_codes(src: str, contract: Contract) -> None:
    """A test that expects a status code no route of that method returns asserts something the contract never
    promises (batch 4: 409 when deleting a customer that has policies). Repairs may not edit tests, so it would
    block the release."""
    import ast

    try:
        tree = ast.parse(src)
    except SyntaxError:
        return
    codes = contract_status_codes(contract)
    lines = src.splitlines()
    for fn in [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name.startswith("test_")]:
        last = None  # the most recent api call: the status assert after it is about its response
        for line in lines[fn.lineno - 1:fn.end_lineno]:
            calls = _METHOD_CALL.findall(line)
            if calls:
                last = calls[-1].lower()
            for code in (int(c) for c in _STATUS_ASSERT.findall(line)):
                if last and code not in codes.get(last, {code}):
                    raise ParseError(
                        f"tests/test_api.py {fn.name} expects status {code} from a {last.upper()} request, but the "
                        f"contract's {last.upper()} routes only return {sorted(codes[last])}. Test only what the "
                        "contract promises."
                    )


def check_unique_in_assertions(src: str, path: str) -> None:
    """unique("X") returns a new value on every call, so a unique() call inside an assertion can never equal the
    value created earlier (batch 3, fsb-000003: `assert data["name"] == unique("Company")`)."""
    import ast

    try:
        tree = ast.parse(src)
    except SyntaxError:
        return  # the syntax check reports it

    def is_unique_call(node: ast.AST) -> bool:
        return isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "unique"

    def compared(node: ast.AST):
        """Nodes whose value the assertion compares. A request body is not compared: in
        `assert api.post("/api/x", json={"name": unique("X")}).status_code == 422` the fresh value is the point
        (batch 8 rerun: three runs failed generation on such missing-link tests)."""
        stack = [node]
        while stack:
            n = stack.pop()
            yield n
            if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name)
                    and n.func.value.id == "api"):
                stack.append(n.func)
                continue
            stack.extend(ast.iter_child_nodes(n))

    for node in ast.walk(tree):
        inside = None
        if isinstance(node, ast.Assert):
            inside = node.test
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
              and node.func.attr.startswith("to_")):  # Playwright expect(...).to_have_text(...)
            inside = node
        if inside is not None and any(is_unique_call(n) for n in compared(inside)):
            raise ParseError(
                f"{path} line {node.lineno}: an assertion calls unique(...), which makes a new value every time, so "
                "it can never match the value you created. Store unique(...) in a variable when you create the "
                "item, and compare against that variable."
            )


_ROW_LITERAL = re.compile(r"get_by_test_id\(\s*[\"'][\w-]+-row[\"']\s*\)\s*\.get_by_text\(\s*[\"']")
_UNIQUE_PREFIX = re.compile(r"unique\(\s*[\"']([^\"']+)[\"']\s*\)")
_HTML_VALIDATION = re.compile(r"<input\b[^>]*\s(required|min|max|pattern)\b(?=[\s=/>])", re.DOTALL)


def check_playwright_assertions(src: str) -> None:
    tree = ast.parse(src)
    expect_names = {alias.asname or alias.name for node in ast.walk(tree)
                    if isinstance(node, ast.ImportFrom) and node.module in
                    ("playwright.sync_api", "playwright.async_api")
                    for alias in node.names if alias.name == "expect"}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name) or node.func.id not in expect_names:
            continue
        if not node.args:
            continue
        target = node.args[0]
        scalar_methods = {"inner_text", "text_content", "input_value", "count", "is_checked", "is_visible", "all_text_contents"}
        if isinstance(target, ast.Call) and isinstance(target.func, ast.Attribute) and target.func.attr in scalar_methods:
            raise ParseError("Playwright expect() requires a locator, page or response, not a plain value "
                             f"from {target.func.attr}(). For inner_text baselines use expect(locator).to_have_text(baseline, use_inner_text=True), "
                             "or a Python assert comparing the extracted value. Keep the same assertion intent.")
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "to_equal" and isinstance(node.func.value, ast.Call)
                and isinstance(node.func.value.func, ast.Name) and node.func.value.func.id in expect_names):
            raise ParseError("Playwright Python has no to_equal assertion. Use a supported locator assertion "
                             "or Python assert actual == expected; do not remove the check.")


def check_ui_tests(src: str, contract=None) -> None:
    check_fixture_timing(src, "tests/test_ui_smoke.py")
    check_playwright_assertions(src)
    from .ui_test_contract import unscoped_zero_row_counts, zero_row_message
    if unscoped_zero_row_counts(src, contract):
        raise ParseError(zero_row_message())
    from .ui_test_contract import (
        conflict_message,
        empty_filter_message,
        empty_text_filters,
        unsupported_error_copy,
    )
    if empty_text_filters(src):
        raise ParseError(empty_filter_message())
    conflicts = unsupported_error_copy(src, contract)
    if conflicts:
        raise ParseError(conflict_message(conflicts))
    if contract is not None and any(f.type == 'boolean' for e in contract.spec.entities for f in e.fields):
        for node in ast.walk(ast.parse(src)):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr in ('to_contain_text', 'to_have_text') and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str)
                    and node.args[0].value.lower() in ('true', 'false', 'yes', 'no')):
                phrase = node.args[0].value
                if not any(any(q + phrase + q in r.description for q in ('"', "'", '`'))
                           for r in contract.spec.acceptance if r.kind == 'ui'):
                    raise ParseError('Boolean display wording is not specified by the UI contract. '
                                     'Verify saved boolean state by locating your unique row, clicking its edit button, '
                                     'and asserting the checkbox is checked or unchecked, including after refresh. '
                                     'Do not assume true/false or Yes/No display text.')
    for n, line in enumerate(src.splitlines(), 1):
        if _ROW_LITERAL.search(line):
            raise ParseError(
                f"tests/test_ui_smoke.py line {n}: `{line.strip()}` searches every row for a literal value; other rows "
                "(seed data) can match. Find your row with .filter(has_text=<your unique name>) first."
            )
    if "to_have_css" in src:
        raise ParseError("tests/test_ui_smoke.py asserts CSS (to_have_css). Test behaviour only, never styling.")
    check_unique_in_assertions(src, "tests/test_ui_smoke.py")
    if re.search(r"\.locator\(\s*[\"'][.#\[a-z]", src):
        raise ParseError("tests/test_ui_smoke.py finds elements with CSS selectors (page.locator(...)). The contract "
                         "promises only data-testid values and visible text: use get_by_test_id or get_by_text.")
    if "select_option(" in src:
        raise ParseError("tests/test_ui_smoke.py uses select_option, but the contract's UI has no <select> elements: "
                         "every field is a text, number or date input (fill) or a checkbox (check).")
    check_retyped_unique(src, "tests/test_ui_smoke.py")


def check_retyped_unique(src: str, path: str) -> None:
    """unique("X") gives "X-<random>", so using the plain "X" again in the same test can never match (batch 6,
    fsb-000001: `assert "Report1" in report_names` after creating unique("Report1"); two repair rounds were spent
    on it). Checked per test function; dictionary keys and subscripts such as data["email"] are not values."""
    import ast

    try:
        tree = ast.parse(src)
    except SyntaxError:
        return

    for fn in [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
        made, skip = set(), set()
        for node in ast.walk(fn):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "unique"
                    and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
                made.add(node.args[0].value)
                skip.add(id(node.args[0]))
            elif isinstance(node, ast.Dict):
                skip.update(id(k) for k in node.keys if k is not None)
            elif isinstance(node, ast.Subscript):
                skip.add(id(node.slice))
            elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                  and node.func.attr == "to_contain_text"):
                # "Report-1a2b" contains "Report", so this assertion still passes (batch 8 rerun, fsb-000001).
                skip.update(id(arg) for arg in node.args)
        for node in ast.walk(fn):
            if (isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in made
                    and id(node) not in skip):
                raise ParseError(
                    f"{path} {fn.name} line {node.lineno}: retypes \"{node.value}\" after creating it with "
                    f"unique(\"{node.value}\"), so the values differ. Store unique(...) in a variable and reuse it."
                )


def check_no_html_validation(src: str) -> None:
    # Mask JSX expressions before scanning attributes: an arrow's `>` is not
    # the end of the input tag. Preserve newlines and mask nested expressions.
    m = None
    for tag in re.finditer(r'<input\b', src):
        fragment = src[tag.start():]
        # Re-enter with only the tag, outside the enclosing JS function.
        depth, quote, escaped, chars = 0, None, False, []
        for char in fragment:
            if depth:
                chars.append(' ')
                if quote:
                    if escaped:
                        escaped = False
                    elif char == '\\':
                        escaped = True
                    elif char == quote:
                        quote = None
                elif char in ('"', "'", '`'):
                    quote = char
                elif char == '{':
                    depth += 1
                elif char == '}':
                    depth -= 1
            elif quote:
                chars.append(' ')
                if char == quote:
                    quote = None
            elif char in ('"', "'"):
                quote = char
                chars.append(' ')
            elif char == '{':
                depth = 1
                chars.append(' ')
            else:
                chars.append(char)
                if char == '>':
                    break
        m = _HTML_VALIDATION.search(''.join(chars))
        if m:
            break
    if m:
        raise ParseError(
            f"App.tsx puts the HTML validation attribute `{m.group(1)}` on an input. The contract says inputs carry "
            "no HTML validation: invalid input must reach the API so its 422 error shows in the error element."
        )


def has_exact_test_id(src: str, test_id: str) -> bool:
    """data-testid="x", data-testid='x', data-testid={"x"} or data-testid={`x`}; a suffix or ${...} does not count."""
    t = re.escape(test_id)
    return re.search(rf"data-testid=(?:\"{t}\"|'{t}'|\{{\s*[\"'`]{t}[\"'`]\s*\}})", src) is not None


def check_seed(sql: str, contract: Contract) -> None:
    """002_seed.sql must parse and only insert into the contract's tables and columns."""
    import sqlglot
    from sqlglot import exp

    try:
        statements = [st for st in sqlglot.parse(sql, read="postgres") if st is not None]
    except sqlglot.errors.ParseError as e:
        raise ParseError(f"backend/migrations/002_seed.sql is not valid SQL: {str(e)[:400]}") from e
    columns = {e.plural: {f.name for f in e.fields} | {"id", "created_at"} for e in contract.spec.entities}
    links = link_fields(contract.spec)
    inserted: dict[str, int] = {}
    for st in statements:
        if not isinstance(st, exp.Insert):
            raise ParseError("backend/migrations/002_seed.sql may only contain INSERT statements")
        table = st.find(exp.Table)
        name = table.name if table else ""
        if name not in columns:
            raise ParseError(f"002_seed.sql inserts into {name!r}, which is not a contract table {sorted(columns)}")
        target = st.this
        cols = [c.name for c in target.expressions] if isinstance(target, exp.Schema) else []
        unknown = [c for c in cols if c not in columns[name]]
        if unknown:
            raise ParseError(f"002_seed.sql uses columns {unknown} that table {name} does not have")
        rows = list(st.expression.expressions) if isinstance(st.expression, exp.Values) else []
        for row in rows:
            values = list(row.expressions) if isinstance(row, exp.Tuple) else [row]
            for col, value in zip(cols, values, strict=False):
                target = links.get((name, col))
                if target is None or not isinstance(value, exp.Literal) or value.is_string:
                    continue
                if not 1 <= int(float(value.this)) <= inserted.get(target, 0):
                    raise ParseError(
                        f"002_seed.sql inserts {col}={value.this} into {name}, but {target} has only "
                        f"{inserted.get(target, 0)} rows inserted before it (ids start at 1 in insert order). "
                        f"Insert {target} first and use one of its ids.")
        inserted[name] = inserted.get(name, 0) + len(rows)


def check_repository(src: str) -> None:
    """Mixing %(name)s and %s in one statement always fails in psycopg (mvp, batch 4). A statement that uses only
    named placeholders is valid when it gets a dict, so it is allowed (batch 4: the model kept writing them)."""
    import ast

    try:
        strings = [(n.lineno, n.value) for n in ast.walk(ast.parse(src))
                   if isinstance(n, ast.Constant) and isinstance(n.value, str)]
    except SyntaxError:  # not valid Python (the syntax check reports that): look line by line instead
        strings = list(enumerate(src.splitlines(), 1))
    mixed = sorted({lineno for lineno, sql in strings if "%(" in sql and re.search(r"%s\b", sql)})
    if mixed:
        raise ParseError(
            f"repository.py lines {mixed} mix named %(name)s and positional %s placeholders in one statement, "
            "which psycopg rejects. Fix every one of these lines: use positional %s for every value, with the "
            "values in a tuple in the same order, e.g. conn.execute(\"UPDATE t SET a = %s WHERE id = %s\", "
            "(data[\"a\"], id))."
        )


_POSITIONAL_ROW = re.compile(r"\b[a-z_]\w*\[\d+\]")


def check_routes(src: str) -> None:
    m = _POSITIONAL_ROW.search(src)
    if m:
        raise ParseError(
            f"routes.py indexes a row by position (`{m.group(0)}`). Repository rows are dicts keyed by column "
            "name; return them directly and let response_model convert them."
        )


def check_nullable_inputs(src: str, contract: Contract) -> None:
    """Optional fields are `T | null` (and optional) in ./api, so `value={form.notes}` fails strict type checking
    (batch 4: 6 of 11 gate runs failed the frontend build on exactly this). The model writes the fix; this only
    points to the lines."""
    optional = {(f.name, f.type) for e in contract.spec.entities for f in e.fields if not f.required}
    bad = []
    for n, line in enumerate(src.splitlines(), 1):
        for name, ftype in optional:
            attr = "checked" if ftype == "boolean" else "value"
            if re.search(rf"\b{attr}=\{{\s*[\w.?!]*\b{name}\s*\}}", line):
                bad.append(f"line {n}: {attr}={{...{name}}}")
    if bad:
        raise ParseError(
            f"App.tsx passes optional fields that may be null or undefined straight to inputs ({'; '.join(bad[:6])}). "
            "Write value={form.x ?? ''} (or checked={form.x ?? false} for checkboxes)."
        )


_API_TYPE_EXPORT = re.compile(r"export\s+(?:interface|type)\s+(\w+)")


def add_missing_api_imports(src: str, api_ts: str, module: str) -> str:
    """Add names the file uses from api.ts but never imports, instead of rejecting the whole answer. Batch 13-A:
    the local model used `Lead` or `Client` without importing it and was refused three times in a row (28
    rejections, 4 runs lost); the fix is mechanical and the TypeScript check that follows still decides.
    Types are imported with `type`, so the import is erased at build time (isolatedModules)."""
    exported = set(_API_EXPORT.findall(api_ts))
    types = set(_API_TYPE_EXPORT.findall(api_ts))
    m = _API_IMPORT.search(src)
    imported = {n.strip().removeprefix("type ").strip() for i in _API_IMPORT.finditer(src) for n in i.group(1).split(",")}
    body = _API_IMPORT.sub("", src)
    missing = sorted(n for n in exported if n not in imported and re.search(rf"\b{n}\b", body))
    if not missing:
        return src
    names = [f"type {n}" if n in types else n for n in missing]
    if m and re.match(r"import\s+type\b", m.group(0)):
        # `import type { ... }` can only hold types: put any value in its own import line.
        values = [n for n in missing if n not in types]
        type_names = [n for n in missing if n in types]
        current = [x.strip() for x in m.group(1).split(",") if x.strip()]
        start, end = m.span(1)
        src = src[:start] + " " + ", ".join(current + type_names) + " " + src[end:]
        if not values:
            return src
        names, m = values, None
    if m:
        current = [x.strip() for x in m.group(1).split(",") if x.strip()]
        start, end = m.span(1)
        return src[:start] + " " + ", ".join(current + names) + " " + src[end:]
    line = f'import {{ {", ".join(names)} }} from "{module}";\n'
    last = list(re.finditer(r"^import\b[^\n]*\n", src, re.MULTILINE))
    at = last[-1].end() if last else 0
    return src[:at] + line + src[at:]


def check_api_imports(src: str, api_ts: str) -> None:
    exported = set(_API_EXPORT.findall(api_ts))
    imported = {n.strip().removeprefix("type ").strip() for i in _API_IMPORT.finditer(src) for n in i.group(1).split(",")}
    body = _API_IMPORT.sub("", src)
    missing = sorted(n for n in exported if n not in imported and re.search(rf"\b{n}\b", body))
    if missing:
        raise ParseError(f"The file uses {missing} from the api module without importing them. Add them to its "
                         "import (\"./api\" from App.tsx, \"../api\" from a section file).")


_HEADER = re.compile(r"^###\s*(?:EDIT|FILE):\s*(?P<path>.*?)\s*$")
_FENCE = re.compile(r"^\s*```[A-Za-z0-9_+-]*\s*$")
_SEARCH, _DIVIDER, _REPLACE = re.compile(r"^<{5,9}\s*SEARCH\s*$"), re.compile(r"^={5,9}\s*$"), re.compile(r"^>{5,9}\s*REPLACE\s*$")


def edit_format(paths: list[str]) -> str:
    """Retry instructions, with the agent's real file path(s) in the example (batch 3: a placeholder path in
    the example was copied literally)."""
    example = paths[0] if paths else "frontend/src/App.tsx"
    return f"""To fix it, write only the changes, as edit blocks against your previous answer:

### EDIT: {example}
<<<<<<< SEARCH
(a few exact lines from your previous answer)
=======
(the corrected lines)
>>>>>>> REPLACE

Rules: no code fences around edit blocks. Several SEARCH/REPLACE pairs may follow one EDIT line. Each SEARCH is a
few lines copied exactly from your previous answer and must appear there once; never put the whole file in a
SEARCH. Fix every problem listed, and nothing else. (Writing the complete corrected files in the ### FILE format
also works, but costs more output.)"""


def _strip_fences(lines: list[str]) -> list[str]:
    while lines and _FENCE.match(lines[0]):
        lines = lines[1:]
    while lines and _FENCE.match(lines[-1]):
        lines = lines[:-1]
    return lines


def parse_edit_blocks(text: str) -> list[tuple[str | None, str, str]]:
    """(path or None, search, replace) for every SEARCH/REPLACE pair, tolerating what models actually write:
    several pairs under one header, a placeholder path such as <path>, and code fences around the sections."""
    blocks: list[tuple[str | None, str, str]] = []
    path: str | None = None
    state, search, replace = "out", [], []
    saw_marker = False
    for line in strip_thinking(text).splitlines():
        if state == "out":
            h = _HEADER.match(line)
            if h:
                raw = h.group("path").strip().strip("`")
                path = None if (not raw or raw.startswith("<")) else (raw[2:] if raw.startswith("./") else raw)
            elif _SEARCH.match(line):
                state, search, replace, saw_marker = "search", [], [], True
        elif state == "search":
            if _DIVIDER.match(line):
                state = "replace"
            else:
                search.append(line)
        elif state == "replace":
            if _REPLACE.match(line):
                blocks.append((path, "\n".join(_strip_fences(search)), "\n".join(_strip_fences(replace))))
                state = "out"
            else:
                replace.append(line)
    if saw_marker and state != "out":
        raise ParseError("an edit block is incomplete (no ======= or >>>>>>> REPLACE line). "
                         "Keep each SEARCH to a few lines so the answer is short.")
    return blocks


def _replace_once(src: str, search: str, replace: str, path: str) -> str:
    if search.strip() == "":
        raise ParseError(f"edit block for {path} has an empty SEARCH")
    count = src.count(search)
    if count == 1:
        return src.replace(search, replace, 1)
    if count == 0:  # same lines apart from trailing spaces
        lines, want = src.split("\n"), [x.rstrip() for x in search.split("\n")]
        hits = [i for i in range(len(lines) - len(want) + 1)
                if [x.rstrip() for x in lines[i:i + len(want)]] == want]
        if len(hits) == 1:
            i = hits[0]
            return "\n".join(lines[:i] + replace.split("\n") + lines[i + len(want):])
        count = len(hits)
    raise ParseError(f"edit block for {path}: the SEARCH text appears {count} times in your previous answer; "
                     "it must match exactly once. Copy a few lines exactly.")


_EDIT_SECTION = re.compile(r"^###\s*EDIT:\s*(?P<path>[^\n]*?)\s*\n```[A-Za-z0-9_+-]*\n(?P<code>.*?)\n```",
                           re.DOTALL | re.MULTILINE)


def _function_edits(previous_files: dict[str, str], text: str) -> dict[str, str] | None:
    """An EDIT section that holds complete Python functions instead of SEARCH/REPLACE pairs (batch 5: the
    Database agent answered this way): replace those functions by name in the previous answer."""
    from .localize import SpliceError, apply_repair

    py_files = [p for p in previous_files if p.endswith(".py")]
    changes: dict[str, str] = {}
    for m in _EDIT_SECTION.finditer(strip_thinking(text)):
        if "<<<<<<<" in m.group("code"):
            continue
        raw = m.group("path").strip().strip("`")
        path = raw if raw in previous_files else (py_files[0] if len(py_files) == 1 else None)
        if path is None or not path.endswith(".py"):
            continue
        try:
            tree = ast.parse(m.group("code"))
        except SyntaxError:
            continue
        lines = m.group("code").splitlines(keepends=True)
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                a = min([node.lineno] + [d.lineno for d in node.decorator_list])
                changes[f"{path} (function {node.name})"] = "".join(lines[a - 1:node.end_lineno])
    if not changes:
        return None
    for path in {key.split(" (function ")[0] for key in changes}:
        try:
            ast.parse(previous_files[path], filename=path)
        except SyntaxError as e:
            raise ParseError(
                f"Cannot replace functions in {path}: the previous file has invalid Python "
                f"at line {e.lineno}: {e.msg}. Return complete corrected files in ### FILE "
                "format, or exact SEARCH/REPLACE blocks; function-only EDIT blocks require valid source."
            ) from e
    try:
        return {**previous_files, **apply_repair(previous_files.__getitem__, changes)}
    except SpliceError as e:
        raise ParseError(f"could not apply the edited functions: {e}") from None


def apply_edits(previous: str, text: str) -> str | None:
    """If the answer has edit blocks, apply them to the files of the previous answer and return a full answer in
    the ### FILE format; None when it has none (then it is read as a full answer). The model makes every change;
    this only splices its edits in."""
    blocks = parse_edit_blocks(text)
    if not blocks:
        replaced = _function_edits(parse_files(previous), text)
        if replaced is None:
            return None
        rationale = extract_rationale(text) or extract_rationale(previous) or "Fixed the rejected answer."
        body = "\n\n".join(f"### FILE: {p}\n```\n{src.rstrip()}\n```" for p, src in replaced.items())
        return f"RATIONALE: {rationale}\n\n{body}\n"
    files = parse_files(previous)
    for path, search, replace in blocks:
        if path not in files:
            if len(files) != 1:
                raise ParseError(f"edit block for {path!r}: name one of {sorted(files)} on the ### EDIT line")
            path = next(iter(files))
        files[path] = _replace_once(files[path], search, replace, path)
    rationale = extract_rationale(text) or extract_rationale(previous) or "Fixed the rejected answer."
    body = "\n\n".join(f"### FILE: {p}\n```\n{src.rstrip()}\n```" for p, src in files.items())
    return f"RATIONALE: {rationale}\n\n{body}\n"


def _ask(llm: LLM, agent: str, system: str, user: str, validate, *, edits: bool = False,
         fixer=None, initial_answer: str | None = None) -> AgentOutput:
    """Call the model; on a parse or validation error, retry with the reason. For file-writing agents (edits=True)
    the retry also carries the rejected answer, so the model fixes it instead of writing everything again."""
    out = AgentOutput()
    feedback = ""
    previous: str | None = initial_answer
    full_replacement = False
    validation_reason = ""
    recovery_attempt = False
    for attempt in range(1, MAX_ATTEMPTS + 2):
        if attempt > MAX_ATTEMPTS and not recovery_attempt:
            break
        result: LLMResult = llm.chat(system, user + feedback, agent=agent)
        out.model = result.model
        out.tokens += result.tokens or 0
        out.attempts = attempt
        text = result.text
        applying_edit = False
        try:
            if edits and previous is not None:
                applying_edit = True
                spliced = apply_edits(previous, text)
                if spliced is not None:
                    text = spliced
            applying_edit = False
            validate(text, out)
            out.rationale = extract_rationale(text)
            return out
        except (ParseError, ValidationError, ValueError) as e:
            reason = str(e)[:1500]
            if applying_edit:
                recovery_attempt = attempt == MAX_ATTEMPTS
                full_replacement = True
                if validation_reason:
                    reason += "\nStill fix the original validation problem:\n" + validation_reason
            else:
                validation_reason = reason
            out.rejections.append(reason[:400])
            if fixer is not None and not applying_edit:
                # A pre-gate rejection inside a Python function goes to the repair model first; if its fix passes
                # every check of this agent, that is the answer. Otherwise the agent's own retry follows.
                tried = fixer(agent, text, reason)
                if tried is not None:
                    record = {"reason": reason[:300], "units": tried.units, "model": tried.model, "fixed": False,
                              "error": tried.error, "answer": tried.answer}
                    if tried.text is not None:
                        try:
                            validate(tried.text, out)
                            record["fixed"] = True
                        except (ParseError, ValidationError, ValueError) as e2:
                            record["error"] = f"still rejected: {str(e2)[:300]}"
                    out.pre_gate_repairs.append(record)
                    getattr(fixer, "report", lambda r: None)(record)
                    if record["fixed"]:
                        out.rationale = extract_rationale(text)
                        return out
            if result.finish_reason == "length":
                reason = ("Your answer was cut off at the output limit before it was complete. "
                          "Write a shorter answer: no comments or explanations.\n" + reason)
            if edits:
                try:
                    parse_files(text)
                    previous = text
                except ParseError:
                    pass  # unusable answer: keep the last one that had files, if any
            if edits and previous is not None:
                paths = sorted(parse_files(previous))
                instructions = edit_format(paths)
                if full_replacement:
                    instructions = (
                        "The edit could not be applied safely. Return complete corrected files using "
                        "### FILE: <path> followed by a fenced code block, for these paths: "
                        + ", ".join(paths)
                        + ". Do not use SEARCH/REPLACE or ### EDIT. Preserve all unaffected tests and code. "
                        "Fix the original validation problem as well as the response format."
                    )
                feedback = (
                    f"\n\n## Your previous answer\n{strip_thinking(previous)}\n\n"
                    f"## It was rejected\n{reason}\n\n{instructions}"
                )
            else:
                feedback = (
                    f"\n\n## Your previous answer was rejected\n{reason}\n"
                    "Answer again, following the output format exactly."
                )
    raise AgentError(f"{agent} failed after {out.attempts} attempts: {out.rejections[-1][:500]}", out)


def architect(llm: LLM, request: str) -> AgentOutput:
    example = (
        f"## Example\nRequest: {MVP_REQUEST}\n"
        f"Answer JSON: {json.dumps(INVENTORY_SPEC.model_dump(mode='json'))}\n\n"
    )
    user = example + f"## Request\n{request}"

    def validate(text: str, out: AgentOutput) -> None:
        out.spec = AppSpec.model_validate(extract_json(text))

    return _ask(llm, "architect", prompts.ARCHITECT, user, validate)


def test_writer(llm: LLM, contract: Contract) -> AgentOutput:
    """Two calls, one per file: a long two-file answer let the live model drop the second file."""
    user = _contract_brief(contract, include_ddl=False)

    def one_file(path: str, system: str) -> AgentOutput:
        def validate(text: str, out: AgentOutput) -> None:
            files = parse_files(text, allowed={path})
            _check_python(files)
            if "def test_" not in files[path]:
                raise ParseError(f"{path} contains no test functions")
            check_tests(files, contract)
            if path == "tests/test_ui_smoke.py":
                check_ui_tests(files[path], contract)
            out.files = files

        return _ask(llm, "test_writer", system, user, validate, edits=True)

    api = one_file("tests/test_api.py", prompts.TEST_WRITER_API)
    ui = one_file("tests/test_ui_smoke.py", prompts.TEST_WRITER_UI)
    return AgentOutput(
        files={**api.files, **ui.files},
        rationale=" ".join(r for r in (api.rationale, ui.rationale) if r) or None,
        model=api.model,
        tokens=api.tokens + ui.tokens,
        attempts=max(api.attempts, ui.attempts),
        rejections=api.rejections + ui.rejections,
    )


@dataclass
class Verdict:
    fault: str  # "test" or "app"
    reason: str
    model: str | None = None
    tokens: int = 0


def _test_functions(src: str, names: set[str]) -> str:
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return src[:6000]
    lines = src.splitlines()
    parts = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    return "\n\n".join("\n".join(lines[n.lineno - 1 - len(n.decorator_list):n.end_lineno]) for n in parts) or src[:6000]


def failure_judge(llm: LLM, contract: Contract, test_path: str, test_src: str, failures: list) -> Verdict:
    """Decide whether a failing generated test or the app is wrong. It sees the contract, the failing test functions
    and their errors, never the app code. Any answer it cannot read counts as APP, so repair stays the default."""
    names = {f.nodeid.split("::")[-1].split("[")[0] for f in failures}
    errors = "\n\n".join(f"{f.nodeid}\n{f.message[:1500]}" for f in failures[:4])
    user = (_contract_brief(contract, include_ddl=False)
            + f"\n\n## Failing tests ({test_path})\n```python\n{_test_functions(test_src, names)}\n```"
            + f"\n\n## Error output\n```\n{errors[-5000:]}\n```")
    try:
        result = llm.chat(prompts.FAILURE_JUDGE, user, agent="failure_judge")
    except Exception as e:  # the judge is advisory: an unreachable model means the normal route (repair)
        return Verdict("app", f"the failure judge could not be reached ({str(e)[:120]})")
    verdict = re.search(r"VERDICT:\s*\**\s*(TEST|APP)\b", result.text, re.IGNORECASE)
    reason = re.search(r"REASON:\s*(.+)", result.text)
    return Verdict("test" if verdict and verdict.group(1).upper() == "TEST" else "app",
                   (reason.group(1).strip() if reason else result.text.strip())[:400],
                   model=result.model, tokens=result.tokens or 0)


def fix_tests(llm: LLM, contract: Contract, path: str, src: str, failing: list[str], reason: str,
              errors: str) -> AgentOutput:
    """The gate showed that a test, not the app, is wrong (triage class test_defect). The test writer corrects only
    the failing test functions. It sees the contract and the error, never the app code, and it may not delete or
    rename tests, so it cannot weaken them to fit what the app happens to do."""
    names = sorted({n.split("::")[-1].split("[")[0] for n in failing})
    before = {n.name for n in ast.walk(ast.parse(src)) if isinstance(n, ast.FunctionDef) and n.name.startswith("test_")}
    current = f"### FILE: {path}\n```python\n{src.rstrip()}\n```"
    user = (_contract_brief(contract, include_ddl=False)
            + f"\n\n## The test file\n{current}\n\n## The defect\nThese tests fail because of a mistake in the "
            f"test itself ({reason}): {', '.join(names)}\n\nError output:\n```\n{errors[-4000:]}\n```\n\n"
            "Correct only those test functions so they test the same acceptance rule correctly. Keep every other "
            "test as it is; do not delete, rename or skip tests, and do not loosen what they check.\n\n"
            + edit_format([path]))

    def validate(text: str, out: AgentOutput) -> None:
        files = parse_files(text, allowed={path})
        _check_python(files)
        new = files[path]
        after = {n.name for n in ast.walk(ast.parse(new)) if isinstance(n, ast.FunctionDef) and n.name.startswith("test_")}
        if before - after:
            raise ParseError(f"tests were removed or renamed: {sorted(before - after)}. Keep every test.")
        if "pytest.mark.skip" in new and "pytest.mark.skip" not in src:
            raise ParseError("do not skip tests; correct them.")
        if new.strip() == src.strip():
            raise ParseError("nothing changed; correct the failing tests.")
        check_tests(files, contract) if path == "tests/test_api.py" else check_ui_tests(new, contract)
        out.files = files

    system = prompts.TEST_WRITER_API if path == "tests/test_api.py" else prompts.TEST_WRITER_UI
    return _ask(llm, "test_writer", system, user, validate, edits=True, initial_answer=current)


def database_agent(llm: LLM, contract: Contract, fixer=None) -> AgentOutput:
    sigs = repository_api(contract)
    user = _contract_brief(contract) + "\n\n## Repository API (write exactly these)\n" + "\n".join(
        f"- {s}" for s in sigs
    )

    def validate(text: str, out: AgentOutput) -> None:
        files = parse_files(text, allowed=set(DB_AGENT_FILES))
        _check_python(files)
        tree = ast.parse(files["backend/app/repository.py"])
        defined = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
        missing = [s.split("(")[0] for s in sigs if s.split("(")[0] not in defined]
        if missing:
            raise ParseError(f"repository.py is missing functions: {missing}")
        check_repository(files["backend/app/repository.py"])
        check_seed(files["backend/migrations/002_seed.sql"], contract)
        out.files = files

    return _ask(llm, "database_agent", prompts.DATABASE_AGENT, user, validate, edits=True, fixer=fixer)


def backend_agent(llm: LLM, contract: Contract, repository_src: str, schemas_src: str = "",
                  fixer=None) -> AgentOutput:
    sigs = repository_api(contract)
    user = (
        _contract_brief(contract)
        + "\n\n## Repository API\n"
        + "\n".join(f"- {s}" for s in sigs)
        + "\n\n## backend/app/repository.py (already written)\n```python\n"
        + repository_src
        + "\n```"
        + "\n\n## backend/app/schemas.py (generated from the contract; import from it)\n```python\n"
        + (schemas_src or render_schemas_py(contract))
        + "\n```"
    )

    def validate(text: str, out: AgentOutput) -> None:
        files = parse_files(text, allowed=set(BACKEND_AGENT_FILES))
        _check_python(files)
        if "router" not in files["backend/app/routes.py"]:
            raise ParseError("routes.py must define `router = APIRouter()`")
        check_routes(files["backend/app/routes.py"])
        out.files = files

    return _ask(llm, "backend_agent", prompts.BACKEND_AGENT, user, validate, edits=True, fixer=fixer)


SECTIONS_FROM = 2  # apps with this many entities get one Frontend call per entity


def section_name(plural: str) -> str:
    return "".join(part.capitalize() for part in plural.split("_")) + "Section"


def section_path(plural: str) -> str:
    return f"{SECTIONS_DIR}/{section_name(plural)}.tsx"


def app_shell(contract: Contract) -> str:
    """The generated App.tsx of a multi-entity app: imports every section module and shows them in order."""
    theme = contract.spec.theme
    style = {}
    if theme:
        if theme.background:
            style["background"] = theme.background
        if theme.text:
            style["color"] = theme.text
    style_attr = f" style={{{json.dumps(style)}}}" if style else ""
    heading = f' style={{{{ color: {json.dumps(theme.primary)} }}}}' if theme and theme.primary else ""
    names = [section_name(e.plural) for e in contract.spec.entities]
    imports = "".join(f'import {n} from "./sections/{n}";\n' for n in names)
    sections = "\n".join(f"      <{n} />" for n in names)
    return ("// Generated by SVAGA: one section module per entity (each written by the Frontend agent).\n"
            + imports + "\n"
            f"export default function App() {{\n  return (\n    <main{style_attr}>\n"
            f"      <h1{heading}>{contract.spec.app_name}</h1>\n{sections}\n    </main>\n  );\n}}\n")


def frontend_sections(llm: LLM, contract: Contract, api_ts: str) -> AgentOutput:
    """One call per entity, each writing one section module (frontend/src/sections/<Name>Section.tsx); App.tsx is
    generated and only imports them. Batch 6: a single App.tsx for 2 or 3 entities was 20,000 to 28,000
    characters and retries overflowed the 16K-token window. Batches 7 to 9: sections pasted into one App.tsx could
    not have imports or top-level types, and the local 30B model kept breaking that rule (25 rejections in batch 9)
    or wrote untyped `useState([])` lists that failed to compile. A module is a normal React file instead."""
    total = AgentOutput()
    files: dict[str, str] = {}
    for ent in contract.spec.entities:
        name, conv, path = section_name(ent.plural), contract.ui[ent.plural], section_path(ent.plural)
        ids = [conv["section"], conv["form"], conv["submit"], conv["list"], conv["row"], conv["error"],
               *conv["inputs"].values(), *([conv["id"]] if "id" in conv else [])]
        brief = "\n\n".join([
            "## This section",
            f"Write the file {path}: a module whose default export is `export default function {name}()` for the "
            f"entity {ent.name!r} (plural {ent.plural!r}). Import what you use from \"react\" and from \"../api\".",
            "### Entity spec", json.dumps(ent.model_dump(mode="json"), indent=2),
            "### Acceptance rules of the app", json.dumps([a.model_dump(mode="json") for a in contract.spec.acceptance], indent=1),
            "### UI conventions for this entity (data-testid values)", json.dumps(conv, indent=2),
            "## frontend/src/api.ts (generated; import from \"../api\")", "```ts\n" + api_ts + "\n```",
        ])

        def validate(text: str, out: AgentOutput, name=name, ids=ids, path=path) -> None:
            written = parse_files(text)
            if path not in written:
                # A single .tsx under another name (often App.tsx, out of habit) is still this section.
                if len(written) != 1 or not next(iter(written)).endswith(".tsx"):
                    raise ParseError(f"write exactly one file: {path}")
            src = add_missing_api_imports(written.get(path) or next(iter(written.values())), api_ts, "../api")
            problems = []
            if not re.search(rf"^export default function {name}\s*\(", src, re.MULTILINE):
                problems.append(f"declare the component as `export default function {name}() {{ ... }}` at the start "
                                "of a line")
            missing = [t for t in ids if not has_exact_test_id(src, t)]
            if missing:
                problems.append(f"missing these exact data-testid values: {missing}. Write each one exactly as in "
                                "the contract, e.g. data-testid=\"items-row\"; never add a suffix.")
            if re.search(r"<select\b", src):
                problems.append("uses a <select>; use an <input> for every field, including ids of other entities.")
            for check in (lambda: check_api_imports(src, api_ts), lambda: check_no_html_validation(src),
                          lambda: check_nullable_inputs(src, contract), lambda: check_numeric_formatting(src, contract)):
                try:
                    check()
                except ParseError as e:
                    problems.append(str(e))
            if problems:
                raise ParseError(problems[0] if len(problems) == 1 else
                                 "Fix all of these:\n" + "\n".join(f"- {x}" for x in problems))
            rel = path.removeprefix("frontend/src/")
            check_typescript_files({rel: src}, api_ts)
            out.files = {path: src}

        part = _ask(llm, "frontend_agent", prompts.FRONTEND_SECTION, brief, validate, edits=True)
        files.update(part.files)
        total.model = part.model
        total.tokens += part.tokens
        total.attempts = max(total.attempts, part.attempts)
        total.rejections += part.rejections
        total.rationale = " ".join(r for r in (total.rationale, part.rationale) if r) or None
    files["frontend/src/App.tsx"] = app_shell(contract)
    total.files = files
    return total


def frontend_agent(llm: LLM, contract: Contract, api_ts: str) -> AgentOutput:
    user = (
        _contract_brief(contract, include_ddl=False)
        + "\n\n## frontend/src/api.ts (generated, import from \"./api\")\n```ts\n"
        + api_ts
        + "\n```"
    )
    required_ids = []
    for conv in contract.ui.values():
        required_ids += [conv["form"], conv["submit"], conv["list"], conv["row"], *conv["inputs"].values(),
                         *([conv["id"]] if "id" in conv else [])]

    def validate(text: str, out: AgentOutput) -> None:
        files = parse_files(text, allowed=set(FRONTEND_AGENT_FILES))
        src = files["frontend/src/App.tsx"] = add_missing_api_imports(files["frontend/src/App.tsx"], api_ts, "./api")
        # Report every problem at once (batch 3: fixing the test ids, the model then failed on the next check).
        problems = []
        if "export default function App" not in src and "export default App" not in src:
            problems.append("App.tsx must default-export App")
        missing = [t for t in required_ids if not has_exact_test_id(src, t)]
        if missing:
            problems.append(
                f"App.tsx is missing these exact data-testid values: {missing}. Write each one exactly as in the "
                "contract, e.g. data-testid=\"items-row\"; never add a suffix such as items-row-${item.id}."
            )
        if re.search(r"<select\b", src):
            problems.append("App.tsx uses a <select>, but the contract's UI has only text, number and date inputs "
                            "and checkboxes (tests fill() them). Use an <input> for every field, including ids.")
        for check in (lambda: check_api_imports(src, api_ts), lambda: check_no_html_validation(src),
                      lambda: check_nullable_inputs(src, contract), lambda: check_numeric_formatting(src, contract)):
            try:
                check()
            except ParseError as e:
                problems.append(str(e))
        if problems:
            raise ParseError(problems[0] if len(problems) == 1 else
                             "Fix all of these:\n" + "\n".join(f"- {x}" for x in problems))
        check_typescript(src, api_ts)
        out.files = files

    if len(contract.spec.entities) >= SECTIONS_FROM:
        return frontend_sections(llm, contract, api_ts)
    return _ask(llm, "frontend_agent", prompts.FRONTEND_AGENT, user, validate, edits=True)
