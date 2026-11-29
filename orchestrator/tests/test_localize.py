"""Fault localizer and splicer, on code shaped like the generated apps and failures from batch 4."""

import pytest

from svaga_orch import localize
from svaga_orch.gate import GateFailure

ROUTES = '''from fastapi import APIRouter, HTTPException, Response
from . import repository
from .schemas import Customer, CustomerCreate

router = APIRouter()


@router.post("/api/customers", response_model=Customer, status_code=201)
def create_customers(body: CustomerCreate):
    return repository.create_customer(body.model_dump())


@router.delete("/api/customers/{id}", status_code=204)
def delete_customers(id: int):
    if not repository.delete_customer(id):
        raise HTTPException(404, "Not found")
    return Response(status_code=204)
'''

REPO = '''from .db import get_conn


def create_customer(data: dict) -> dict:
    with get_conn() as conn:
        return conn.execute("INSERT INTO customers (name) VALUES (%s) RETURNING *", (data["name"],)).fetchone()


def delete_customer(id: int) -> bool:
    with get_conn() as conn:
        return conn.execute("DELETE FROM customers WHERE id = %s", (id,)).rowcount > 0
'''

SOURCES = {"backend/app/routes.py": ROUTES, "backend/app/repository.py": REPO}


def test_the_route_the_test_called_last_comes_first():
    msg = ('def test_ac_8(api, unique):\n    c = api.post("/api/customers", json={"name": unique("C")}).json()\n'
           "    r = api.delete(f\"/api/customers/{c['id']}\")\n>   assert r.status_code == 409\nE   assert 204 == 409")
    cands = localize.localize_python(SOURCES, [GateFailure("test_api.py::test_ac_8", msg)], "")
    # the asserted route, then the repository function it calls, before any other route the test touched
    assert [(c.path, c.name) for c in cands[:3]] == [("backend/app/routes.py", "delete_customers"),
                                                     ("backend/app/repository.py", "delete_customer"),
                                                     ("backend/app/routes.py", "create_customers")]


def test_pytest_where_line_names_the_asserted_call():
    """Mutation experiment: the bug was in repository.delete_x, the test also called POST and GET."""
    msg = ("AssertionError: assert 404 == 204\n +    where <Response [404 Not Found]> = delete('/api/customers/4')\n"
           "    r = api.post(f\"/api/{plural}\", json=_body(plural))\n"
           "    assert api.get(f\"/api/{plural}/{row['id']}\").status_code == 200\n"
           ">       assert api.delete(f\"/api/{plural}/{row['id']}\").status_code == 204\nE   assert 404 == 204")
    plan = localize.plan_python(SOURCES, [GateFailure("test_contract.py::test_x[customers]", msg)], "")
    assert list(plan.files) == ["backend/app/routes.py (function delete_customers)",
                                "backend/app/repository.py (function delete_customer)"]


def test_traceback_frame_wins():
    log = ('Traceback (most recent call last):\n  File "/app/app/routes.py", line 10, in create_customers\n'
           '  File "/app/app/repository.py", line 6, in create_customer\nKeyError: \'name\'')
    cands = localize.localize_python(SOURCES, [GateFailure("t::x", "assert 500 == 201")], log)
    assert cands[0].reason.startswith("traceback") and cands[0].name in ("create_customer", "create_customers")


def test_contract_test_parameter_resolves_the_route():
    msg = 'r = api.post(f"/api/{plural}", json=_body(plural))\nE   AssertionError: create should return 201, got 200'
    cands = localize.localize_python(
        SOURCES, [GateFailure("test_contract.py::test_create_get_delete_status_codes[customers]", msg)], "")
    assert cands[0].name == "create_customers"


def test_python_plan_matches_the_training_format_and_splices_back():
    msg = 'api.post("/api/customers", json={})\nE assert 200 == 201'
    plan = localize.plan_python(SOURCES, [GateFailure("t::a", msg)], "")
    key = "backend/app/routes.py (function create_customers)"
    assert plan.mode == "function" and key in plan.files
    assert "backend/app/routes.py (outline of the rest of the file)" in plan.context
    assert "# ... (the function you may change) ..." in plan.context["backend/app/routes.py (outline of the rest of the file)"]
    fixed = plan.files[key].replace("status_code=201", "status_code=201") + ""
    fixed = fixed.replace("return repository.create_customer(body.model_dump())",
                          "row = repository.create_customer(body.model_dump())\n    return row")
    out = localize.apply_repair(SOURCES.__getitem__, {key: fixed})
    assert "row = repository.create_customer" in out["backend/app/routes.py"]
    assert "def delete_customers" in out["backend/app/routes.py"]  # the rest is untouched
    with pytest.raises(localize.SpliceError):
        localize.apply_repair(SOURCES.__getitem__, {key: "def create_customers(:\n"})


def test_typescript_windows_hints_and_splice():
    src = "\n".join(f"line {i}" for i in range(1, 101))
    log = ("#13 1.2 src/App.tsx(40,15): error TS2322: Type 'string | null | undefined' is not assignable to type "
           "'string | number | readonly string[] | undefined'.\n#13 1.2 src/App.tsx(45,3): error TS2322: same")
    plan = localize.plan_typescript(src, "frontend_build", [], log)
    assert list(plan.files) == ["frontend/src/App.tsx (lines 28-57)"] and "?? ''" in plan.hints[0]
    out = localize.apply_repair(lambda p: src, {"frontend/src/App.tsx (lines 28-57)": "NEW"})
    lines = out["frontend/src/App.tsx"].splitlines()
    assert lines[26] == "line 27" and lines[27] == "NEW" and lines[28] == "line 58" and len(lines) == 71


def test_ui_failure_windows_follow_the_test_ids():
    src = 'a\n<tr data-testid="claims-row">\nb\n' * 1
    f = GateFailure("test_ui_smoke.py::t", 'expect(page.get_by_test_id("claims-row")).to_be_visible()')
    plan = localize.plan_typescript(src, "ui_smoke", [f], "")
    assert plan.mode == "window"


def test_whole_file_keys_and_target_paths():
    assert localize.target_path("frontend/src/App.tsx (lines 3-9)") == "frontend/src/App.tsx"
    assert localize.target_path("backend/app/routes.py (function f)") == "backend/app/routes.py"
    assert localize.apply_repair(lambda p: "", {"backend/app/routes.py": "x = 1\n"}) == {"backend/app/routes.py": "x = 1\n"}


def test_pipeline_repairs_one_function_then_falls_back_to_whole_files(tmp_path):
    from test_pipeline import CHECKS, FakeGate, make, ok_result

    from svaga_contracts import GateCheck
    from svaga_orch.fixtures.inventory import RESPONSES
    from svaga_orch.gate import GateResult

    def fail():
        checks = [GateCheck(name=c, passed=True) for c in CHECKS[:3]] + [GateCheck(name="api_tests", passed=False)]
        msg = 'r = api.post("/api/items", json={"name": unique("W"), "quantity": 1})\nE   assert 200 == 201'
        return GateResult(checks=checks, failures=[GateFailure("tests/test_api.py::test_ac_1", msg)])

    function_answer = ('RATIONALE: create returned 200.\n\n### FILE: backend/app/routes.py (function create_item)\n'
                       '```python\n@router.post("/api/items", response_model=Item, status_code=200)\n'
                       'def create_item(body: ItemCreate):\n    return repository.create_item(body.model_dump())\n```\n')
    responses = {**RESPONSES, "repair_agent": [function_answer, RESPONSES["repair_agent"][0]]}
    res, em, _ = make(tmp_path, FakeGate([fail(), fail(), ok_result()]), responses=responses, plant_bug=True)
    assert res.status == "succeeded" and res.repair_rounds == 2
    plans = [e.detail for e in em.events if e.agent == "fault_localizer"]
    assert plans[0]["mode"] == "function" and plans[0]["units"][0] == "backend/app/routes.py (function create_item)"
    assert plans[1]["mode"] == "file"  # the localized round did not fix it
    first = next(e for e in em.events if e.agent == "repair_agent" and e.status == "succeeded")
    assert first.detail["changed_files"] == ["backend/app/routes.py"]


# ---- batch 5: answers under the bare file heading ------------------------------------------------------------

def test_a_unit_answered_under_the_bare_file_heading_is_spliced_not_written_over_the_file():
    key = "backend/app/routes.py (function create_customers)"
    new = SOURCES["backend/app/routes.py"].split("def create_customers", 1)[0].rsplit("@router", 1)[0]
    fixed_fn = ('@router.post("/api/customers", response_model=Customer, status_code=201)\n'
                "def create_customers(body: CustomerCreate):\n    return repository.create_customer(body.model_dump())\n")
    out = localize.apply_repair(SOURCES.__getitem__, {"backend/app/routes.py": fixed_fn}, [key])
    assert "def delete_customers" in out["backend/app/routes.py"] and new in out["backend/app/routes.py"]


def test_two_functions_under_one_file_heading_are_split_by_name():
    units = ["backend/app/routes.py (function create_customers)", "backend/app/routes.py (function delete_customers)"]
    both = localize.function_source(ROUTES, "create_customers")[0] + "\n\n" + \
        localize.function_source(ROUTES, "delete_customers")[0].replace("404", "410")
    out = localize.apply_repair(SOURCES.__getitem__, {"backend/app/routes.py": both}, units)
    assert "410" in out["backend/app/routes.py"] and out["backend/app/routes.py"].count("def ") == 2


def test_a_fragment_that_matches_no_unit_is_refused():
    words = ["const items = useState([])", "<tr data-testid=\"items-row\">", "<button onClick={save}>Save</button>",
             "setError(String(e))", "return <main>{rows}</main>"]
    src = "\n".join(f"{words[(i // 40) % 5]} // {i}" for i in range(200))
    units = ["frontend/src/App.tsx (lines 10-20)", "frontend/src/App.tsx (lines 100-110)"]
    with pytest.raises(localize.SpliceError, match="fragment"):
        localize.apply_repair(lambda p: src, {"frontend/src/App.tsx": "something else entirely"}, units)
    near = "\n".join(src.splitlines()[99:110]).replace("// 105", "// 105 fixed")
    out = localize.apply_repair(lambda p: src, {"frontend/src/App.tsx": near}, units)
    assert "// 105 fixed" in out["frontend/src/App.tsx"] and "// 150" in out["frontend/src/App.tsx"]
    with pytest.raises(localize.SpliceError, match="less than half"):
        localize.apply_repair(lambda p: src, {"frontend/src/App.tsx": "tiny"}, ["frontend/src/App.tsx"])


def test_issue_report_matches_the_training_form():
    from svaga_contracts import build_contract
    from svaga_contracts.examples import INVENTORY_SPEC

    contract = build_contract(INVENTORY_SPEC)
    rule = contract.spec.acceptance[0]
    n = rule.id.split("-")[1]
    msg = ('def test_ac_x(api):\n    """Creating returns 201"""\n    r = api.post("/api/items", json={})\n'
           ">   assert r.status_code == 201\nE   assert 200 == 201\nE    +  where 200 = <Response [200]>")
    report = localize.issue_report([GateFailure(f"tests/test_api.py::test_ac_{n}_create", msg)], contract)
    assert report.startswith("Issue report:\n") and rule.description in report and "Observed: assert 200 == 201" in report
    no_rule = localize.issue_report([GateFailure("test_contract.py::test_missing_id_returns_404[items]", msg)], None)
    assert "Expected behaviour: Creating returns 201" in no_rule
