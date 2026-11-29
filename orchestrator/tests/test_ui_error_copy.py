import pytest

from svaga_contracts import GateCheck, build_contract
from svaga_contracts.examples import INVENTORY_SPEC
from svaga_orch.agents import check_ui_tests
from svaga_orch.gate import GateFailure, GateResult
from svaga_orch.parsing import ParseError
from svaga_orch.triage import classify
from svaga_orch.ui_test_contract import unsupported_error_copy

BAD = '''def test_validation(page):
    error = page.get_by_test_id("items-error")
    expect(error).to_contain_text("name cannot be blank")
'''
GOOD = BAD.replace('to_contain_text("name cannot be blank")', 'to_be_visible()')


def test_preflight_rejects_unpromised_copy_but_allows_behavior():
    contract = build_contract(INVENTORY_SPEC)
    with pytest.raises(ParseError, match='not specified'):
        check_ui_tests(BAD, contract)
    check_ui_tests(GOOD, contract)
    check_ui_tests(BAD.replace('items-error', 'items-row'), contract)
    check_ui_tests(BAD.replace('to_contain_text("name cannot be blank")', 'not_to_have_text("")'), contract)


def test_explicit_contract_copy_is_preserved():
    spec = INVENTORY_SPEC.model_copy(deep=True)
    rule = next(r for r in spec.acceptance if r.kind == 'ui')
    rule.description = 'Show "name cannot be blank" when the name is empty'
    check_ui_tests(BAD, build_contract(spec))


@pytest.mark.parametrize('actual,expected', [
    ('Invalid name', 'test_defect'), ('<element(s) not found>', 'app_defect'), ('', 'app_defect')])
def test_runtime_triage_requires_observed_text(actual, expected):
    result = GateResult(checks=[GateCheck(name='ui_smoke',passed=False)], failures=[
        GateFailure('test_ui_smoke.py::test_validation',
                    "Locator expected to contain text 'name cannot be blank'\nActual value: " + actual)])
    assert classify(result, contract=build_contract(INVENTORY_SPEC), ui_test_source=BAD)['class'] == expected


def test_no_contract_does_not_guess():
    assert unsupported_error_copy(BAD, None) == {}


def test_legacy_copy_conflict_goes_to_test_writer_not_app_repair(tmp_path, monkeypatch):
    from test_pipeline import FakeGate, make, ok_result

    from svaga_orch import agents
    from svaga_orch.fixtures.inventory import RESPONSES
    original = agents.check_ui_tests
    skipped = False
    def legacy(source, contract=None):
        nonlocal skipped
        if source.strip() == BAD.strip() and not skipped:
            skipped = True
            return
        return original(source, contract)
    monkeypatch.setattr(agents, 'check_ui_tests', legacy)
    def answer(src):
        return '### FILE: tests/test_ui_smoke.py\n```python\n' + src + '```'
    failed = GateResult(checks=[GateCheck(name='ui_smoke',passed=False)], failures=[
        GateFailure('test_ui_smoke.py::test_validation',
                    "Locator expected to contain text 'name cannot be blank'\nActual value: Invalid name")])
    result, emitter, llm = make(tmp_path, FakeGate([failed, ok_result()]), responses={
        **RESPONSES, 'test_writer': [RESPONSES['test_writer'][0],answer(BAD),answer(GOOD)]})
    assert result.status == 'succeeded' and result.repair_rounds == 0
    assert llm.calls['repair_agent'] == 0
    assert any(e.detail.get('class') == 'test_defect' for e in emitter.events)
