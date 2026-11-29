import pytest
from pydantic import ValidationError

from svaga_contracts import AppSpec, GateCheck, build_contract
from svaga_contracts.examples import INVENTORY_SPEC
from svaga_orch.agents import check_tests
from svaga_orch.agents import test_writer as write_tests
from svaga_orch.gate import GateFailure, GateResult
from svaga_orch.llm import ScriptedLLM
from svaga_orch.parsing import ParseError
from svaga_orch.test_consistency import duplicate_status_conflicts
from svaga_orch.triage import classify

BAD = '''def test_duplicate(api, unique):
    name = unique("Item")
    api.post("/api/items", json={"name": name, "quantity": 5})
    response = api.post("/api/items", json={"name": name, "quantity": 3})
    assert response.status_code == 422
    response = api.post("/api/items", json={"name": unique("Item"), "quantity": -1})
    assert response.status_code == 422
'''
GOOD = BAD.replace('assert response.status_code == 422', 'assert response.status_code == 409', 1)


@pytest.mark.parametrize('description', [
    'A duplicate name or a quantity outside the valid range is rejected with 422',
    'Duplicate names return 400',
    'Return 422 when the name already exists',
])
def test_architect_rejects_contradictory_duplicate_rules(description):
    data = INVENTORY_SPEC.model_dump()
    data['acceptance'][4]['description'] = description
    with pytest.raises(ValidationError, match='duplicate unique values return 409'):
        AppSpec.model_validate(data)


@pytest.mark.parametrize('description', [
    'Duplicate names return 409; invalid quantity returns 422',
    'Duplicate names return 409 and invalid quantity returns 422',
    'Reject invalid quantity with 422',
])
def test_distinct_conflict_and_validation_rules_allowed(description):
    data = INVENTORY_SPEC.model_dump()
    data['acceptance'][4]['description'] = description
    AppSpec.model_validate(data)


def test_duplicate_assertion_rejected_but_invalid_quantity_preserved():
    contract = build_contract(INVENTORY_SPEC)
    with pytest.raises(ParseError, match='repeated POST'):
        check_tests({'tests/test_api.py': BAD}, contract)
    check_tests({'tests/test_api.py': GOOD}, contract)
    assert not duplicate_status_conflicts(BAD.replace('"quantity": 3', '"quantity": -1'), contract)
    assert not duplicate_status_conflicts(BAD.replace('"name": name, "quantity": 3', '"name": unique("Item"), "quantity": 3'), contract)


def test_duplicate_check_is_route_specific_and_clears_after_delete():
    contract = build_contract(INVENTORY_SPEC)
    assert not duplicate_status_conflicts(BAD.replace('response = api.post', 'api.delete("/api/items/1")\n    response = api.post',1),contract)
    assert not duplicate_status_conflicts(BAD.replace('response = api.post("/api/items"', 'response = api.post("/api/other"',1),contract)


def test_bad_test_goes_back_to_writer_before_building():
    def answer(src):return '### FILE: tests/test_api.py\n```python\n'+src+'```\n'
    llm=ScriptedLLM({'test_writer':[answer(BAD),answer(GOOD),'### FILE: tests/test_ui_smoke.py\n```python\ndef test_ui(page):\n    assert page is not None\n```']})
    out=write_tests(llm,build_contract(INVENTORY_SPEC))
    assert out.attempts==2 and 'assert response.status_code == 409' in out.files['tests/test_api.py']
    assert 'repeated POST' in out.rejections[0]


def test_runtime_conflict_is_test_defect_only_with_evidence():
    contract=build_contract(INVENTORY_SPEC)
    result=GateResult(checks=[GateCheck(name='contract',passed=True),GateCheck(name='api_tests',passed=False)],
                      failures=[GateFailure('test_api.py::test_duplicate','assert 409 == 422')])
    assert classify(result,contract=contract,api_test_source=BAD)['class']=='test_defect'
    result.failures[0].message='assert 500 == 422'
    assert classify(result,contract=contract,api_test_source=BAD)['class']=='app_defect'
    result.failures[0].message='assert 409 == 422'
    assert classify(result,contract=contract,api_test_source=GOOD)['class']=='app_defect'
    result.checks[0].passed=False
    assert classify(result,contract=contract,api_test_source=BAD)['class']=='app_defect'


def test_legacy_conflict_routes_to_test_writer_without_app_repair(tmp_path, monkeypatch):
    from test_pipeline import FakeGate, make, ok_result

    from svaga_orch import agents
    from svaga_orch.fixtures.inventory import RESPONSES
    original_check = agents.check_tests
    skipped = False
    def legacy_check(files, contract=None):
        nonlocal skipped
        if files.get('tests/test_api.py') == BAD and not skipped:
            skipped = True  # Simulate a previously frozen test that predates the new preflight guard.
            return
        return original_check(files, contract)
    monkeypatch.setattr(agents, 'check_tests', legacy_check)
    def answer(src):return '### FILE: tests/test_api.py\n```python\n'+src+'```\n'
    responses={**RESPONSES,'test_writer':[answer(BAD),RESPONSES['test_writer'][1],answer(GOOD)]}
    failed=GateResult(checks=[GateCheck(name='contract',passed=True),GateCheck(name='api_tests',passed=False)],
                      failures=[GateFailure('test_api.py::test_duplicate','assert 409 == 422')])
    result,em,llm=make(tmp_path,FakeGate([failed,ok_result()]),responses=responses)
    assert result.status=='succeeded' and result.repair_rounds==0
    assert llm.calls['repair_agent']==0 and llm.calls['test_writer']==3
    assert any(e.agent=='verifier' and e.detail.get('class')=='test_defect' for e in em.events)
    assert not any(e.agent=='repair_agent' for e in em.events)
