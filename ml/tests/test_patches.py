from svaga_ml.patches import parse_diff, patch_stats, reverse_diff, strategy

BUG_PATCH = """diff --git a/pkg/mod.py b/pkg/mod.py
index 1111111..2222222 100644
--- a/pkg/mod.py
+++ b/pkg/mod.py
@@ -10,7 +10,7 @@ def total(items):
     result = 0
     for x in items:
-        result += x
+        result -= x
     return result
"""

MULTI = BUG_PATCH + """diff --git a/pkg/other.py b/pkg/other.py
index 3333333..4444444 100644
--- a/pkg/other.py
+++ b/pkg/other.py
@@ -1,3 +1,3 @@ def other():
-    return 1
+    return 2
"""


def test_strategy_from_instance_id():
    assert strategy("marshmallow-code__apispec.8b421526.func_pm_remove_assign__kdkrbg6a") == "func_pm_remove_assign"
    assert strategy("oauthlib__oauthlib.1fd52536.combine_file__09vlzwgc") == "combine_file"


def test_reverse_diff_swaps_direction():
    fix = reverse_diff(BUG_PATCH)
    assert "-        result -= x" in fix and "+        result += x" in fix
    lines = fix.splitlines()
    assert lines[2] == "--- a/pkg/mod.py" and lines[3] == "+++ b/pkg/mod.py"
    assert "@@ -10,7 +10,7 @@ def total(items):" in fix
    assert reverse_diff(fix) == BUG_PATCH  # reversing twice is the identity


def test_single_function_detection():
    s = patch_stats("x__y.abc.func_pm_op_change__aaa", BUG_PATCH)
    assert s.single_function and s.functions == ["total"] and s.hunks == 1
    assert not patch_stats("x__y.abc.combine_file__aaa", BUG_PATCH).single_function
    multi = patch_stats("x__y.abc.func_pm_op_change__aaa", MULTI)
    assert multi.files_changed == 2 and not multi.single_function


def test_parse_diff_paths():
    files = parse_diff(MULTI)
    assert [f.new_path for f in files] == ["pkg/mod.py", "pkg/other.py"]
