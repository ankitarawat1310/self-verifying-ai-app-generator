import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "hef", Path(__file__).resolve().parents[1] / "eval" / "humanevalfix_smoke.py"
)
hef = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hef)

ROW = {
    "task_id": "Python/0",
    "import": "",
    "declaration": "def add(a, b):\n",
    "buggy_solution": "    return a - b\n",
    "test_setup": "",
    "test": "def check(candidate):\n    assert candidate(2, 3) == 5\n",
    "entry_point": "add",
}


def test_buggy_fails_and_fixed_passes():
    buggy = hef.buggy_program(ROW)
    ok, log = hef.run_tests(hef.test_program(ROW, buggy))
    assert not ok and "AssertionError" in log
    fixed = "def add(a, b):\n    return a + b\n"
    ok, _ = hef.run_tests(hef.test_program(ROW, fixed))
    assert ok
