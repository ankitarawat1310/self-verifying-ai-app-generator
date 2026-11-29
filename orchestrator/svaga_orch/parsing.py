"""Parse model output: a rationale line, a JSON object, or a set of files.

File format the builder agents must use (one block per file):

    ### FILE: backend/app/routes.py
    ```python
    ...file content...
    ```
"""

from __future__ import annotations

import json
import re

_FILE_BLOCK = re.compile(
    r"^###\s*FILE:\s*(?P<path>[^\n`]+?)\s*\n```[A-Za-z0-9_+-]*\n(?P<body>.*?)\n```[ \t]*$",
    re.DOTALL | re.MULTILINE,
)
_RATIONALE = re.compile(r"^\s*RATIONALE:\s*(?P<text>.+)$", re.MULTILINE)
_THINK = re.compile(r"<think>.*?</think>", re.DOTALL)


class ParseError(ValueError):
    pass


def strip_thinking(text: str) -> str:
    """Remove <think>...</think> blocks that some local models emit before the answer."""
    return _THINK.sub("", text)


def extract_rationale(text: str) -> str | None:
    m = _RATIONALE.search(strip_thinking(text))
    return m.group("text").strip()[:2000] if m else None


def extract_json(text: str) -> dict:
    """First JSON object in the text, with or without a ```json fence."""
    text = strip_thinking(text)
    fenced = re.search(r"```(?:json)?\s*\n(\{.*?\})\s*\n```", text, re.DOTALL)
    candidates = [fenced.group(1)] if fenced else []
    start = text.find("{")
    if start != -1:
        depth = 0
        in_str = False
        esc = False
        for i, ch in enumerate(text[start:], start):
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    candidates.append(text[start : i + 1])
                    break
    for c in candidates:
        try:
            value = json.loads(c)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    raise ParseError("no JSON object found in model output")


def parse_files(text: str, allowed: set[str] | None = None) -> dict[str, str]:
    """Files from ### FILE blocks. If allowed is given, any other path is an error."""
    text = strip_thinking(text)
    files: dict[str, str] = {}
    for m in _FILE_BLOCK.finditer(text):
        path = m.group("path").strip().strip("`")
        path = path[2:] if path.startswith("./") else path
        if ".." in path.split("/") or path.startswith("/"):
            raise ParseError(f"unsafe path {path!r}")
        files[path] = m.group("body").rstrip() + "\n"
    if not files:
        raise ParseError("no ### FILE blocks found in model output")
    if allowed is not None:
        extra = set(files) - allowed
        if extra:
            raise ParseError(f"model wrote files it was not asked for: {sorted(extra)}")
        missing = allowed - set(files)
        if missing:
            raise ParseError(f"model did not write: {sorted(missing)}")
    return files
