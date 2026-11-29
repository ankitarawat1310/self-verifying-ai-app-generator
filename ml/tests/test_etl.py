"""ETL on a synthetic SWE-smith-style instance: a clean file, a bug-introducing patch, extraction to gold."""

import difflib
import json

import pytest

from svaga_ml.apply import PatchError, apply_file_diff
from svaga_ml.etl import assign_splits, build_gold, build_silver, dedup, manifest, run_local, silver_row
from svaga_ml.patches import parse_diff

CLEAN = '''import math

TOLERANCE = 1e-9


class Shape:
    def area(self):
        raise NotImplementedError


def circle_area(r):
    if r < 0:
        raise ValueError("negative radius")
    return math.pi * r * r


def square_area(s):
    return s * s
'''

BUGGY = CLEAN.replace('    if r < 0:\n        raise ValueError("negative radius")\n', "")


def make_patch(path: str, clean: str, buggy: str) -> str:
    body = "".join(difflib.unified_diff(clean.splitlines(True), buggy.splitlines(True), f"a/{path}", f"b/{path}"))
    return f"diff --git a/{path} b/{path}\n" + body


def instance(iid="o__geo.abc123.func_pm_remove_cond__x1", repo="swesmith/o__geo.abc123", clean=CLEAN, buggy=BUGGY):
    return {"instance_id": iid, "repo": repo, "patch": make_patch("geo/shapes.py", clean, buggy),
            "FAIL_TO_PASS": json.dumps(["tests/test_shapes.py::test_negative"]), "problem_statement": "circle_area(-1) "
            "returns a positive area instead of raising"}


def reader(files):
    return lambda inst: (lambda path: files.get(path))


def test_patch_applies_strictly():
    fd = parse_diff(make_patch("geo/shapes.py", CLEAN, BUGGY))[0]
    assert apply_file_diff(CLEAN, fd) == BUGGY
    with pytest.raises(PatchError):
        apply_file_diff(CLEAN.replace("if r < 0", "if r <= 0"), fd)


def test_silver_extracts_the_buggy_and_fixed_function():
    row = silver_row(instance(), lambda path: CLEAN)
    assert row.function == "circle_area" and "raise ValueError" in row.fixed_function
    assert "raise ValueError" not in row.buggy_function
    assert "def square_area(s): ..." in row.outline and "import math" in row.outline
    assert row.fail_to_pass == ["tests/test_shapes.py::test_negative"]


def test_exclusions_have_reasons():
    multi = instance(iid="o__geo.abc123.combine_file__x2",
                     buggy=BUGGY.replace("return s * s", "return s + s"))
    missing = instance(iid="o__geo.abc123.func_pm_remove_cond__x3")
    rows, excluded = build_silver([multi, missing], lambda inst: (lambda p: None if "x3" in inst["instance_id"]
                                                                  else CLEAN))
    assert rows == []
    reasons = {e.instance_id.rsplit("__", 1)[-1]: e.reason for e in excluded}
    assert reasons["x2"].startswith("not single-function") and reasons["x3"] == "file missing at the pinned commit"


def test_dedup_and_repo_disjoint_splits():
    a = silver_row(instance(iid="r1.c.func_pm_remove_cond__a"), lambda p: CLEAN)
    b = silver_row(instance(iid="r1.c.func_pm_remove_cond__b"), lambda p: CLEAN)  # same pair
    keep, dropped = dedup([a, b])
    assert len(keep) == 1 and dropped[0].reason == "duplicate of an earlier pair"
    split = assign_splits([f"repo{i}" for i in range(200)])
    assert assign_splits([f"repo{i}" for i in range(200)]) == split  # stable
    counts = {n: list(split.values()).count(n) for n in ("train", "val", "test")}
    assert counts["train"] > counts["val"] > 0 and counts["test"] > 0


def test_gold_uses_the_runtime_repair_prompt_and_manifest_checks_leakage(tmp_path):
    from repair_service.core import SYSTEM

    rows = [silver_row(instance(iid=f"r{i}.c.func_pm_remove_cond__{i}", repo=f"swesmith/r{i}",
                                clean=CLEAN.replace("negative radius", f"negative radius {i}"),
                                buggy=BUGGY), lambda p, i=i: CLEAN.replace("negative radius", f"negative radius {i}"))
            for i in range(30)]
    splits, excluded = build_gold(rows)
    ex = next(e for s in splits.values() for e in s)
    assert ex["system"] == SYSTEM
    assert "## Files you may change" in ex["prompt"] and "Issue report:" in ex["prompt"]
    assert ex["target"].startswith("RATIONALE: A conditional check was missing")
    assert "### FILE: geo/shapes.py (function circle_area)" in ex["target"]
    m = manifest(splits, excluded, {"test": True})
    assert sum(s["examples"] for s in m["splits"].values()) == 30
    bad = {"train": splits["train"], "val": splits["train"][:1], "test": []}
    with pytest.raises(AssertionError, match="leakage"):
        manifest(bad, [], {})


def test_run_local_writes_every_layer(tmp_path, monkeypatch):
    import svaga_ml.etl as etl

    monkeypatch.setattr(etl, "git_reader", lambda cache: reader({"geo/shapes.py": CLEAN}))
    m = run_local([instance()], tmp_path, tmp_path / "cache", {"test": True})
    for f in ("silver.jsonl", "exclusions.jsonl", "gold_train.jsonl", "gold_val.jsonl", "gold_test.jsonl",
              "gold_manifest.json"):
        assert (tmp_path / f).exists()
    assert sum(s["examples"] for s in m["splits"].values()) == 1


def test_token_check_decision_rule():
    from svaga_ml.token_check import decide, measure

    class FakeTok:
        def __call__(self, text, add_special_tokens=False):
            return {"input_ids": text.split()}

    texts = {"trajectories": ["w " * 9000, "w " * 9000, "w " * 100], "function_pairs": ["w " * 500] * 3}
    rows = measure(texts, lambda hf_id: FakeTok())
    assert {r["format"] for r in rows} == {"trajectories", "function_pairs"} and len(rows) == 10
    assert decide(rows) == "function_pairs"  # only a third of trajectories fit 8K
    assert decide([r for r in rows if r["format"] == "function_pairs"]) == "function_pairs"


# Real SWE-smith shape (davidhalter__parso ...func_pm_remove_loop__ijjy3pbs): the mutation also deletes the blank
# line after the function, and the hunk shows the next function's `def` as context. Before Nov 16 both made the
# ETL drop the instance (about 29,000 of 50,908 in all).
CLEAN_TREE = '''class Node:
    def get_previous_leaf(self):
        node = self
        while True:
            node = node.parent
            if node is None:
                return None

        while True:
            return node

    def get_next_leaf(self):
        return None
'''
BUGGY_TREE = CLEAN_TREE.replace('''        while True:
            node = node.parent
            if node is None:
                return None
''', "").replace("            return node\n\n    def get_next", "            return node\n    def get_next")


def test_blank_line_deletion_and_context_defs_do_not_exclude_a_single_function_bug():
    from svaga_ml.patches import patch_stats

    inst = {"instance_id": "o__parso.338a5760.func_pm_remove_loop__ijjy3pbs", "repo": "swesmith/o__parso.338a5760",
            "patch": make_patch("parso/tree.py", CLEAN_TREE, BUGGY_TREE), "FAIL_TO_PASS": "[]",
            "problem_statement": ""}
    assert "def get_next_leaf" in inst["patch"]  # appears as context
    assert patch_stats(inst["instance_id"], inst["patch"]).single_function
    row = silver_row(inst, lambda path: CLEAN_TREE)
    assert getattr(row, "function", None) == "Node.get_previous_leaf", row
    assert "while True:\n            node = node.parent" in row.fixed_function


def test_class_level_mutations_stay_excluded():
    from svaga_ml.patches import patch_stats

    p = make_patch("parso/tree.py", CLEAN_TREE, BUGGY_TREE)
    assert not patch_stats("o__p.1.func_pm_class_rm_funcs__x", p).single_function
