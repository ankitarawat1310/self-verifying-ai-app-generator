"""Repair prompt and response parsing.

This module owns the repair prompt because the fine-tuned models are trained on exactly this
format. If the training format changes (trajectories vs function pairs), change it here and in
the training data preparation together.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

from svaga_contracts import RepairRequest, RepairResponse

# chat(system, user) -> (text, model, tokens)
ChatFn = Callable[[str, str], tuple[str, str, int | None]]

SYSTEM = """You are the repair agent of SVAGA. A generated app failed a verification check.
Fix the application code so the failing check passes, without breaking anything else.

Hard rules:
- You may change ONLY the files listed under "Files you may change". Tests, the contract,
  migrations and template files are protected: a patch that touches them is rejected.
- Never weaken behaviour to make a test pass (for example by deleting validation).
- Make the smallest change that fixes the failure.
- A test that got a 500 only shows the status code; the real exception is in the backend server log
  at the end of the error output. Fix the cause shown there.

Answer format:
RATIONALE: <one or two sentences: the cause and the fix>
then, for each file you change (only those), the complete new file:

### FILE: <path>
```<language>
<complete file content>
```
"""

_FILE_BLOCK = re.compile(
    r"^###\s*FILE:\s*(?P<path>[^\n`]+?)\s*\n```[A-Za-z0-9_+-]*\n(?P<body>.*?)\n```[ \t]*$",
    re.DOTALL | re.MULTILINE,
)
_RATIONALE = re.compile(r"^\s*RATIONALE:\s*(?P<text>.+)$", re.MULTILINE)
_THINK = re.compile(r"<think>.*?</think>", re.DOTALL)


class RepairParseError(ValueError):
    pass


WINDOW_EDIT_FORMAT = """Each item below is a range of lines from a larger file. Do not rewrite the ranges. Instead, after the
RATIONALE line, answer with edit blocks that each replace a few exact lines from one of the ranges:

### EDIT: <the item heading, for example frontend/src/App.tsx (lines 120-150)>
<<<<<<< SEARCH
(a few lines copied exactly from that range)
=======
(the corrected lines)
>>>>>>> REPLACE

Each SEARCH must appear exactly once in its range. Several edit blocks are fine. No code fences around them."""

_EDIT_HEADER = re.compile(r"^###\s*EDIT:\s*(?P<key>.+?)\s*$")
_SEARCH = re.compile(r"^\s*<{5,}\s*SEARCH\s*$")
_DIVIDER = re.compile(r"^\s*={5,}\s*$")
_REPLACE = re.compile(r"^\s*>{5,}\s*REPLACE\s*$")
_FENCE_LINE = re.compile(r"^\s*```")


def parse_edit_blocks(text: str) -> list[tuple[str | None, str, str]]:
    """(item heading or None, search, replace) for every SEARCH/REPLACE pair; tolerates fences inside sections."""
    out, key, state, search, replace = [], None, "out", [], []
    for line in text.splitlines():
        if state == "out":
            h = _EDIT_HEADER.match(line)
            if h:
                key = h.group("key").strip().strip("`")
            elif _SEARCH.match(line):
                state, search, replace = "search", [], []
        elif state == "search":
            if _DIVIDER.match(line):
                state = "replace"
            elif not _FENCE_LINE.match(line):
                search.append(line)
        elif state == "replace":
            if _REPLACE.match(line):
                out.append((key, "\n".join(search), "\n".join(replace)))
                state = "out"
            elif not _FENCE_LINE.match(line):
                replace.append(line)
    if state != "out":
        raise RepairParseError("an edit block is incomplete (no ======= or >>>>>>> REPLACE line)")
    return out


def _find_once(body: str, search: str) -> tuple[int, int] | None:
    """Character span of search in body: exact, else ignoring trailing spaces and indentation of each line."""
    if body.count(search) == 1:
        i = body.index(search)
        return i, i + len(search)
    lines, want = body.split("\n"), [x.strip() for x in search.split("\n") if x.strip()]
    if not want:
        return None
    stripped = [x.strip() for x in lines]
    hits = []
    for i in range(len(lines)):
        j, k = i, 0
        while j < len(lines) and k < len(want):
            if not stripped[j]:
                j += 1
                continue
            if stripped[j] != want[k]:
                break
            j, k = j + 1, k + 1
        if k == len(want) and stripped[i]:
            hits.append((i, j))
    if len(hits) != 1:
        return None
    a, b = hits[0]
    start = sum(len(x) + 1 for x in lines[:a])
    end = sum(len(x) + 1 for x in lines[:b]) - 1
    return start, end


def _reindent(replace: str, body: str, span: tuple[int, int]) -> str:
    """Keep the range's indentation when the model wrote the replacement flush left."""
    first = body[span[0]:span[1]].split("\n")[0]
    indent = first[: len(first) - len(first.lstrip())]
    rep = replace.split("\n")
    if indent and rep and rep[0] and not rep[0].startswith((" ", "\t")):
        return "\n".join(indent + x if x.strip() else x for x in rep)
    return replace


def apply_window_edits(req: RepairRequest, blocks: list[tuple[str | None, str, str]]) -> dict[str, str]:
    """Apply edit blocks to the line ranges that were asked for; returns the changed ranges by item heading."""
    windows = {k: v for k, v in req.files.items() if " (lines " in k}
    new = dict(windows)
    for key, search, replace in blocks:
        if not search.strip():
            raise RepairParseError("an edit block has an empty SEARCH")
        targets = [key] if key in new else list(new)  # an unknown or bare file heading: try every range
        found = [(k, _find_once(new[k], search)) for k in targets]
        found = [(k, span) for k, span in found if span]
        if len(found) != 1:
            where = "none of the ranges" if not found else f"{len(found)} ranges"
            raise RepairParseError(f"an edit block's SEARCH text matches {where}; copy a few lines exactly from one range")
        k, (a, b) = found[0]
        new[k] = new[k][:a] + _reindent(replace, new[k], (a, b)) + new[k][b:]
    return {k: v for k, v in new.items() if v != windows[k]}


def build_prompt(req: RepairRequest) -> str:
    def fence(path: str) -> str:
        return {".py": "python", ".sql": "sql", ".tsx": "tsx", ".ts": "ts", ".json": "json"}.get(Path(path).suffix, "")

    parts = [
        f"## Failed check: {req.failure.check}",
        "### Failing tests",
        "\n".join(f"- {t}" for t in req.failure.failing_tests) or "(none reported)",
        "### Error output",
        "```\n" + req.failure.log_excerpt + "\n```",
        "## Files you may change",
    ]
    if any(" (lines " in p for p in req.files):
        # Line windows are used only for TypeScript (base model). Function items need no note: the training data
        # uses the same "path (function name)" items, so this sentence never appears in a training prompt.
        # Edit blocks, not rewritten ranges: in batch 6, 6 of 7 TypeScript repairs rewrote a few lines of a range
        # without saying where they go, and could not be applied.
        parts.append(WINDOW_EDIT_FORMAT)
    for path, content in req.files.items():
        parts.append(f"### {path}\n```{fence(path)}\n{content}\n```")
    if req.context_files:
        parts.append("## Read-only context (do not change)")
        for path, content in req.context_files.items():
            fence = "json" if path.endswith(".json") else ("python" if path.endswith(".py") else "")
            parts.append(f"### {path}\n```{fence}\n{content}\n```")
    return "\n\n".join(parts)


def parse_response(text: str, req: RepairRequest, model: str, tokens: int | None) -> RepairResponse:
    text = _THINK.sub("", text)
    files = {}
    if any(" (lines " in k for k in req.files) and re.search(r"^\s*<{5,}\s*SEARCH", text, re.MULTILINE):
        files = apply_window_edits(req, parse_edit_blocks(text))
        if not files:
            raise RepairParseError("the edit blocks changed nothing")
    for m in ([] if files else _FILE_BLOCK.finditer(text)):
        path = m.group("path").strip().strip("`")
        path = path[2:] if path.startswith("./") else path
        if ".." in path.split("/") or path.startswith("/"):
            raise RepairParseError(f"unsafe path {path!r}")
        files[path] = m.group("body").rstrip() + "\n"
    if not files and len(req.files) == 1:
        # One unit was asked for and the answer has exactly one code block but no ### FILE line: take it.
        blocks = re.findall(r"```[A-Za-z0-9_+-]*\n(.*?)\n```", text, re.DOTALL)
        if len(blocks) == 1:
            files[next(iter(req.files))] = blocks[0].rstrip() + "\n"
    if not files:
        raise RepairParseError("no ### FILE blocks in the repair answer")
    rm = _RATIONALE.search(text)
    if rm:
        rationale = rm.group("text").strip()[:2000]
    else:
        # Models often explain in prose before the first file instead of a RATIONALE line.
        prose = text.split("### FILE:", 1)[0]
        prose = re.sub(r"```.*?```", " ", prose, flags=re.DOTALL)
        prose = re.sub(r"(?:^|\s)\d+\.\s", " ", " ".join(prose.split()))  # drop list numbers like "1."
        sentences = re.split(r"(?<=[.!?])\s+", prose.strip())
        rationale = " ".join(sentences[:3])[:600] or "(no rationale given)"
    return RepairResponse(changed_files=sorted(files), files=files, rationale=rationale, model=model, tokens=tokens)


def repair(req: RepairRequest, chat: ChatFn) -> RepairResponse:
    """One repair attempt. The caller checks permissions and re-runs the full gate."""
    text, model, tokens = chat(SYSTEM, build_prompt(req))
    return parse_response(text, req, model, tokens)
