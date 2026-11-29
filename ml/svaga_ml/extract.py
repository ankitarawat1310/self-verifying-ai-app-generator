"""Find the function a patch changed and extract its source, plus a short outline of the rest of the file."""

from __future__ import annotations

import ast
from dataclasses import dataclass


@dataclass
class FunctionSource:
    qualname: str  # e.g. Parser.parse or parse
    source: str
    start: int  # 1-based, includes decorators
    end: int


def _functions(tree: ast.AST):
    """(qualname, node) for every function, including methods and nested functions."""
    stack: list[tuple[str, ast.AST]] = [("", tree)]
    while stack:
        prefix, node = stack.pop()
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                q = f"{prefix}{child.name}"
                yield q, child
                stack.append((q + ".", child))
            elif isinstance(child, ast.ClassDef):
                stack.append((f"{prefix}{child.name}.", child))


def enclosing_function(text: str, lines: list[int]) -> FunctionSource | None:
    """The innermost function whose span contains every given line; None if they span more than one."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return None
    src_lines = text.splitlines(keepends=True)
    best = None
    for q, node in _functions(tree):
        start = min([node.lineno] + [d.lineno for d in node.decorator_list])
        end = node.end_lineno or node.lineno
        if all(start <= ln <= end for ln in lines) and (best is None or (end - start) < (best.end - best.start)):
            best = FunctionSource(q, "".join(src_lines[start - 1:end]), start, end)
    return best


def file_outline(text: str, skip: tuple[int, int] | None = None, max_chars: int = 2500) -> str:
    """Imports and signatures of the file's other top-level code: what the repair model needs to know about
    names the function uses, without the whole file (mature-library files are often thousands of lines)."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return ""
    lines = text.splitlines()
    out = []
    for node in tree.body:
        if skip and node.lineno >= skip[0] and (node.end_lineno or node.lineno) <= skip[1]:
            out.append("# ... (the function you may change) ...")
            continue
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            out.append(ast.get_source_segment(text, node) or "")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.append(lines[node.lineno - 1].rstrip() + " ...")
        elif isinstance(node, ast.ClassDef):
            out.append(lines[node.lineno - 1].rstrip())
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    out.append(lines[sub.lineno - 1].rstrip() + " ...")
        elif isinstance(node, ast.Assign) and len(out) < 200:
            seg = ast.get_source_segment(text, node) or ""
            if len(seg) < 120:
                out.append(seg)
    text_out = "\n".join(x for x in out if x)
    return text_out if len(text_out) <= max_chars else text_out[:max_chars] + "\n# ... (outline truncated)"
