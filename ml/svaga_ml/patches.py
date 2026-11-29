"""Unified-diff utilities for SWE-smith task instances.

In SWE-smith, `patch` is the diff that INTRODUCES the bug into a working repo. Reversing it gives the fix.
The instance id ends with the bug-generation strategy, e.g. `repo.commit.func_pm_remove_assign__kdkrbg6a`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_HUNK = re.compile(r"^@@ -(?P<a>\d+(?:,\d+)?) \+(?P<b>\d+(?:,\d+)?) @@(?P<ctx>.*)$")
_DEF = re.compile(r"\b(?:async\s+)?def\s+(?P<name>[A-Za-z_]\w*)\s*\(")


@dataclass
class Hunk:
    header: str
    lines: list[str] = field(default_factory=list)

    @property
    def context_function(self) -> str | None:
        m = _DEF.search(self.header)
        return m.group("name") if m else None

    def changed_functions(self) -> set[str]:
        """Functions whose `def` line is added or removed in the hunk, plus the header's enclosing function.
        Context lines do not count: a hunk often shows the next function's `def` as context."""
        names = {m.group("name") for line in self.lines if line[:1] in "+-" for m in [_DEF.search(line)] if m}
        if self.context_function:
            names.add(self.context_function)
        return names


@dataclass
class FileDiff:
    old_path: str
    new_path: str
    header_lines: list[str] = field(default_factory=list)
    hunks: list[Hunk] = field(default_factory=list)


def parse_diff(diff: str) -> list[FileDiff]:
    files: list[FileDiff] = []
    current: FileDiff | None = None
    hunk: Hunk | None = None
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            parts = line.split()
            current = FileDiff(old_path=parts[2][2:], new_path=parts[3][2:], header_lines=[line])
            files.append(current)
            hunk = None
        elif current is None:
            continue
        elif hunk is None and not line.startswith("@@"):
            current.header_lines.append(line)
        elif line.startswith("@@"):
            hunk = Hunk(header=line)
            current.hunks.append(hunk)
        elif hunk is not None:
            hunk.lines.append(line)
    return files


def reverse_diff(diff: str) -> str:
    """Swap the direction of a unified diff: bug-introducing patch -> fix patch.

    File headers (`--- a/x`, `+++ b/x`) stay as they are: only same-path patches are used,
    so the a/ and b/ paths are identical. Patches that rename files are filtered out earlier.
    """
    out = []
    for line in diff.splitlines():
        if line.startswith(("--- ", "+++ ")):
            out.append(line)
        elif line.startswith("@@"):
            m = _HUNK.match(line)
            out.append(f"@@ -{m.group('b')} +{m.group('a')} @@{m.group('ctx')}" if m else line)
        elif line.startswith("+"):
            out.append("-" + line[1:])
        elif line.startswith("-"):
            out.append("+" + line[1:])
        else:
            out.append(line)
    return "\n".join(out) + ("\n" if diff.endswith("\n") else "")


def strategy(instance_id: str) -> str:
    """`owner__repo.abc123.func_pm_remove_assign__xyz` -> `func_pm_remove_assign`."""
    tail = instance_id.rsplit(".", 1)[-1]
    return tail.split("__", 1)[0]


SINGLE_FUNCTION_STRATEGIES = ("func_pm_", "lm_rewrite", "func_basic")
# Class-level mutations change the class, not one function's body.
CLASS_LEVEL_STRATEGIES = ("func_pm_class_rm_funcs", "func_pm_class_rm_base", "func_pm_class_shuffle_funcs")


@dataclass
class PatchStats:
    strategy: str
    files_changed: int
    hunks: int
    functions: list[str]
    single_function: bool


def patch_stats(instance_id: str, patch: str) -> PatchStats:
    files = parse_diff(patch)
    funcs: set[str] = set()
    hunks = 0
    for f in files:
        for h in f.hunks:
            hunks += 1
            funcs |= h.changed_functions()
    strat = strategy(instance_id)
    # A candidate for one function: a single-function strategy in one file. Whether every changed line really
    # sits in one function is decided on the source with the AST (etl.silver_row), not from the diff text:
    # the diff's function hints are unreliable (before Nov 16 they excluded about 22,000 good instances).
    single = (
        strat.startswith(SINGLE_FUNCTION_STRATEGIES)
        and not strat.startswith(CLASS_LEVEL_STRATEGIES)
        and len(files) == 1
        and not any(f.old_path != f.new_path for f in files)
    )
    return PatchStats(strategy=strat, files_changed=len(files), hunks=hunks, functions=sorted(funcs), single_function=single)
