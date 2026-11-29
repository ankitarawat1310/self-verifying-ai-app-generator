"""Apply a unified diff to file text, strictly: every context and removed line must match.

SWE-smith's `patch` introduces the bug into the clean repo, so apply(clean, patch) gives the buggy file.
"""

from __future__ import annotations

import re

from .patches import FileDiff

_RANGE = re.compile(r"^@@ -(?P<a>\d+)(?:,(?P<al>\d+))? \+(?P<b>\d+)(?:,(?P<bl>\d+))? @@")


class PatchError(ValueError):
    pass


def apply_file_diff(text: str, fd: FileDiff) -> str:
    src = text.splitlines(keepends=True)
    out: list[str] = []
    pos = 0  # index into src
    for hunk in fd.hunks:
        m = _RANGE.match(hunk.header)
        if not m:
            raise PatchError(f"bad hunk header {hunk.header!r}")
        start = int(m.group("a")) - 1 if int(m.group("al") or 1) > 0 else int(m.group("a"))
        if start < pos:
            raise PatchError("overlapping hunks")
        out.extend(src[pos:start])
        pos = start
        for line in hunk.lines:
            if line.startswith("\\"):  # "\ No newline at end of file"
                continue
            tag, body = (line[:1], line[1:]) if line else (" ", "")
            if tag in (" ", "-"):
                if pos >= len(src) or src[pos].rstrip("\r\n") != body:
                    got = src[pos].rstrip("\r\n") if pos < len(src) else "<end of file>"
                    raise PatchError(f"{fd.old_path}: line {pos + 1} is {got!r}, patch expects {body!r}")
                if tag == " ":
                    out.append(src[pos])
                pos += 1
            elif tag == "+":
                out.append(body + "\n")
            else:
                raise PatchError(f"unexpected diff line {line!r}")
    out.extend(src[pos:])
    return "".join(out)


def changed_line_ranges(fd: FileDiff) -> tuple[list[int], list[int]]:
    """(lines touched in the old file, lines touched in the new file), 1-based.

    A pure deletion leaves no line in the new file, so the line just before the deletion point stands in for
    it (and the same for a pure addition in the old file): that line is inside the same function.

    SWE-smith's procedural mutations often also delete the blank line after the function, which lies outside it.
    Blank changed lines are therefore ignored, unless a patch changes nothing else.
    """
    old_lines, new_lines, blank_old, blank_new = [], [], [], []
    for hunk in fd.hunks:
        m = _RANGE.match(hunk.header)
        a, b = int(m.group("a")), int(m.group("b"))
        for line in hunk.lines:
            tag = line[:1] if line else " "
            blank = not line[1:].strip()
            o, n = (blank_old, blank_new) if blank else (old_lines, new_lines)
            if tag == " ":
                a += 1
                b += 1
            elif tag == "-":
                o.append(a)
                n.append(max(b - 1, 1))
                a += 1
            elif tag == "+":
                n.append(b)
                o.append(max(a - 1, 1))
                b += 1
    if not old_lines and not new_lines:
        old_lines, new_lines = blank_old, blank_new
    return sorted(set(old_lines)), sorted(set(new_lines))
