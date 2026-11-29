"""Conservative static checks of generated test intent; never execute model-written tests here."""
import ast
import math

from svaga_contracts import Contract

UNKNOWN = object()


def _value(node, env):
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        return env.get(node.id, UNKNOWN)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        value = _value(node.operand, env)
        return -value if type(value) in (int, float) else UNKNOWN
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "unique":
        # Distinct call sites yield distinct symbolic strings; saved variables preserve identity.
        return f"unique-{node.lineno}-{node.col_offset}"
    if isinstance(node, ast.Dict):
        result = {}
        for key, val in zip(node.keys, node.values, strict=True):
            value = _value(val, env)
            if value is UNKNOWN:
                return UNKNOWN
            if key is None:
                if not isinstance(value, dict):
                    return UNKNOWN
                result.update(value)
            else:
                name = _value(key, env)
                if not isinstance(name, str):
                    return UNKNOWN
                result[name] = value
        return result
    return UNKNOWN


def _valid(body, entity):
    """Only prove simple scalar payloads; uncertain dates/helpers/control flow are left alone."""
    if not isinstance(body, dict) or set(body) - {f.name for f in entity.fields}:
        return False
    for field in entity.fields:
        value = body.get(field.name)
        if value is None:
            if field.required:
                return False
            continue
        if field.type in ("string", "text"):
            if not isinstance(value, str) or (field.required and not value.strip()):
                return False
            if field.type == "string" and len(value) > 255:
                return False
        elif field.type in ("integer", "number"):
            if type(value) not in ((int,) if field.type == "integer" else (int, float)) or (type(value) is float and not math.isfinite(value)):
                return False
            if field.type == "integer" and not -2147483648 <= value <= 2147483647:
                return False
            if field.minimum is not None and value < field.minimum:
                return False
            if field.maximum is not None and value > field.maximum:
                return False
        elif field.type == "boolean":
            if type(value) is not bool:
                return False
        else:
            return False
    return True


def duplicate_status_conflicts(source: str, contract: Contract) -> dict[str, str]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return {}
    routes = {f"/api/{e.plural}": e for e in contract.spec.entities if any(f.unique for f in e.fields)}
    conflicts = {}
    for fn in tree.body:
        if not isinstance(fn, ast.FunctionDef) or not fn.name.startswith("test_"):
            continue
        env, seen, responses = {}, {}, {}
        for stmt in fn.body:
            if isinstance(stmt, (ast.If, ast.For, ast.While, ast.Try, ast.With)):
                # Do not infer request history across control flow we have not analyzed.
                env.clear()
                seen.clear()
                responses.clear()
                continue
            expr = stmt.value if isinstance(stmt, (ast.Assign, ast.Expr, ast.AnnAssign)) else None
            names = [t.id for t in stmt.targets if isinstance(t, ast.Name)] if isinstance(stmt, ast.Assign) else []
            if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                names = [stmt.target.id]
            call = expr if isinstance(expr, ast.Call) else None
            if call and isinstance(call.func, ast.Attribute) and isinstance(call.func.value, ast.Name) and call.func.value.id == "api":
                method = call.func.attr
                if method in ("delete", "put", "patch"):
                    seen.clear()
                path = _value(call.args[0], env) if call.args else UNKNOWN
                body = next((_value(k.value, env) for k in call.keywords if k.arg == "json"), UNKNOWN)
                duplicate = False
                if method == "post" and isinstance(path, str) and path in routes and _valid(body, routes[path]):
                    unique_fields = [f.name for f in routes[path].fields if f.unique and body.get(f.name) is not None]
                    duplicate = any(any(previous.get(k) == body[k] for k in unique_fields) for previous in seen.get(path, []))
                    seen.setdefault(path, []).append(body.copy())
                for name in names:
                    responses[name] = duplicate
                    env.pop(name, None)
            elif names:
                for name in names:
                    env[name] = _value(expr, env)
                    responses.pop(name, None)
            if isinstance(stmt, ast.Assert) and isinstance(stmt.test, ast.Compare):
                comparison = stmt.test
                if len(comparison.ops) != 1 or not isinstance(comparison.ops[0], ast.Eq):
                    continue
                left, right = comparison.left, comparison.comparators[0]
                if isinstance(left, ast.Constant):
                    left, right = right, left
                if (isinstance(left, ast.Attribute) and left.attr == "status_code" and isinstance(left.value, ast.Name)
                        and responses.get(left.value.id) and isinstance(right, ast.Constant) and right.value != 409):
                    conflicts[fn.name] = (f"{fn.name} line {stmt.lineno}: a repeated POST reuses a unique value with otherwise valid input. "
                                          f"The contract requires 409 for this duplicate, but the test expects {right.value!r}. "
                                          "Keep separate invalid-input assertions at 422; do not change application conflict handling.")
    return conflicts


def _api_call(node):
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "api"):
        return node
    return None


def valid_body_expects_422(source: str, contract: Contract) -> dict[str, str]:
    """A test that sends a body the contract accepts and expects 422 asks for validation the contract never defines
    (batch 8 rerun, fsb-000023: "not-an-email" for a plain string field). Repair then adds that rule to the routes
    and breaks the contract's own tests. Bodies that set a link field are skipped: a missing linked row is a real 422."""
    from svaga_contracts import link_fields

    try:
        tree = ast.parse(source)
    except SyntaxError:
        return {}
    links = link_fields(contract.spec)
    routes = {f"/api/{e.plural}": e for e in contract.spec.entities}
    found = {}
    for fn in tree.body:
        if not isinstance(fn, ast.FunctionDef) or not fn.name.startswith("test_"):
            continue
        env, valid_posts = {}, {}

        def proven_valid(call):
            if call is None or call.func.attr != "post" or not call.args:
                return False
            path = _value(call.args[0], env)  # noqa: B023 (called within the same iteration)
            body = next((_value(k.value, env) for k in call.keywords if k.arg == "json"), UNKNOWN)  # noqa: B023
            if not (isinstance(path, str) and path in routes and _valid(body, routes[path])):
                return False
            plural = routes[path].plural
            return not any(body.get(field) is not None for (p, field) in links if p == plural)

        for stmt in fn.body:
            if isinstance(stmt, (ast.If, ast.For, ast.While, ast.Try, ast.With)):
                env.clear()
                valid_posts.clear()
                continue
            if isinstance(stmt, ast.Assign):
                names = [t.id for t in stmt.targets if isinstance(t, ast.Name)]
                call = _api_call(stmt.value)
                for name in names:
                    if call is not None:
                        valid_posts[name] = proven_valid(call)
                        env.pop(name, None)
                    else:
                        env[name] = _value(stmt.value, env)
                        valid_posts.pop(name, None)
            elif isinstance(stmt, ast.Assert) and isinstance(stmt.test, ast.Compare):
                cmp = stmt.test
                if len(cmp.ops) != 1 or not isinstance(cmp.ops[0], ast.Eq):
                    continue
                left, right = cmp.left, cmp.comparators[0]
                if isinstance(left, ast.Constant):
                    left, right = right, left
                if not (isinstance(left, ast.Attribute) and left.attr == "status_code"
                        and isinstance(right, ast.Constant) and right.value == 422):
                    continue
                target = left.value
                if (isinstance(target, ast.Name) and valid_posts.get(target.id)) or proven_valid(_api_call(target)):
                    found[fn.name] = (
                        f"tests/test_api.py {fn.name} line {stmt.lineno}: expects 422 for a body the contract accepts. "
                        "Test only the validation the contract defines (types, required fields, minimum and maximum, "
                        "empty text); there is no format validation such as email."
                    )
    return found
