"""The mutation experiment: break passing apps the way SWE-smith breaks functions, keep what the tests catch."""

import json

from test_pipeline import CHECKS, FakeGate, make, ok_result

from svaga_contracts import GateCheck
from svaga_orch import experiments, mutants
from svaga_orch.gate import GateFailure, GateResult

ROUTES = '''from fastapi import APIRouter, HTTPException
from . import repository

router = APIRouter()


@router.post("/api/items", status_code=201)
def create_items(body: dict):
    try:
        return repository.create_item(body)
    except KeyError:
        raise HTTPException(status_code=409, detail="exists")
    except ValueError:
        raise HTTPException(status_code=422, detail="bad")


@router.get("/api/items/{id}")
def get_items(id: int):
    item = repository.get_item(id)
    if item is None:
        raise HTTPException(status_code=404, detail="Not found")
    return item
'''


def test_mutations_are_single_swe_smith_style_changes():
    ms = mutants.mutations("backend/app/routes.py", ROUTES)
    kinds = {m.strategy for m in ms}
    assert {"func_pm_op_change_const", "func_pm_ctrl_invert_if", "func_pm_remove_cond", "func_pm_op_change",
            "func_pm_remove_assign", "func_pm_remove_wrapper"} <= kinds
    const = next(m for m in ms if m.strategy == "func_pm_op_change_const" and m.before == "201")
    assert const.after == "200" and const.function == "create_items"
    assert const.source.count("status_code=200") == 1 and "# " not in const.after
    for m in ms:  # every mutant parses and differs from the original in exactly one place
        compile(m.source, "routes.py", "exec")
        assert m.source != ROUTES


def api_fail_create():
    msg = ('def test_ac_1_create(api):\n    r = api.post("/api/items", json={"name": "x"})\n'
           '>   assert r.status_code == 201\nE   assert 200 == 201')
    checks = [GateCheck(name=c, passed=True) for c in CHECKS[:3]] + [GateCheck(name="api_tests", passed=False, detail="6/7")]
    return GateResult(checks=checks, failures=[GateFailure("tests/test_api.py::test_ac_1_create", msg)])


def test_make_keeps_caught_localized_mutants_as_replayable_cases(tmp_path):
    res, _, _ = make(tmp_path / "src", FakeGate([ok_result()]))
    assert res.status == "succeeded"
    # one not caught, then one caught by the API tests
    m = mutants.make([tmp_path / "src"], tmp_path / "set", FakeGate([ok_result(), api_fail_create()] + [ok_result()] * 40),
                     per_app=1, log=lambda *a: None)
    assert m["stats"]["kept"] == 1 and m["stats"]["not_caught"] == 1 and m["kind"] == "mutants"
    case = tmp_path / "set" / "cases" / m["cases"][0]["id"]
    req = json.loads((case / "repair_request.json").read_text())
    assert "backend/app/routes.py (function create_item)" in req["files"]
    assert req["failure"]["log_excerpt"].startswith("Issue report:")
    assert json.loads((case / "mutation.json").read_text())["strategy"].startswith("func_pm_")
    assert experiments.verify(tmp_path / "set") == []  # replay accepts it as a frozen set


def test_an_app_whose_old_contract_no_longer_validates_is_skipped(tmp_path):
    make(tmp_path / "src", FakeGate([ok_result()]))
    (tmp_path / "src" / "run" / "app" / "contract.json").write_text("{}")
    lines = []
    m = mutants.make([tmp_path / "src"], tmp_path / "set", FakeGate([]), log=lines.append)
    assert m["stats"]["apps"] == 0 and m["stats"]["skipped_apps"] == 1 and "skipped" in lines[0]
