"""Plant one deliberate POST status defect without changing unrelated source."""
import ast


def plant_status_bug(source: str) -> str | None:
    tree = ast.parse(source)
    modules = set()
    constants = set()
    for node in tree.body:
        if isinstance(node, ast.ImportFrom):
            if node.module in ("fastapi", "starlette"):
                modules.update(a.asname or a.name for a in node.names if a.name == "status")
            if node.module in ("fastapi.status", "starlette.status", "http"):
                constants.update(a.asname or a.name for a in node.names if a.name == "HTTP_201_CREATED")
        elif isinstance(node, ast.Import):
            modules.update(a.asname or a.name for a in node.names if a.name in ("fastapi.status", "starlette.status"))
    for fn in tree.body:
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for decorator in fn.decorator_list:
            if not (isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Attribute)
                    and decorator.func.attr == "post"):
                continue
            for keyword in decorator.keywords:
                value = keyword.value
                if keyword.arg != "status_code":
                    continue
                created = isinstance(value, ast.Constant) and value.value == 201
                created |= isinstance(value, ast.Name) and value.id in constants
                created |= (isinstance(value, ast.Attribute) and value.attr == "HTTP_201_CREATED"
                            and ast.unparse(value.value) in modules)
                if created:
                    lines = source.encode("utf-8").splitlines(keepends=True)
                    start = sum(map(len, lines[:value.lineno - 1])) + value.col_offset
                    end = sum(map(len, lines[:value.end_lineno - 1])) + value.end_col_offset
                    data = source.encode("utf-8")
                    return (data[:start] + b"200" + data[end:]).decode("utf-8")
    return None
