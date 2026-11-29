import pytest

from svaga_contracts import GateCheck, build_contract
from svaga_contracts.examples import INVENTORY_SPEC
from svaga_orch.agents import check_ui_tests
from svaga_orch.gate import GateFailure, GateResult
from svaga_orch.parsing import ParseError
from svaga_orch.triage import classify
from svaga_orch.ui_test_contract import empty_text_filters

BAD = "def test_empty(page):\n    title = ''\n    expect(page.get_by_test_id('items-row').filter(has_text=title)).to_have_count(0)\n"

def test_reject_empty_filter_before_generation():
    with pytest.raises(ParseError, match="matches every row"):
        check_ui_tests(BAD, build_contract(INVENTORY_SPEC))

def test_literal_alias_and_reassignment():
    assert empty_text_filters(BAD.replace("title = ''", "title = '   '"))
    assert empty_text_filters(BAD.replace('has_text=title', 'has_text=""'))
    assert not empty_text_filters(BAD.replace("title = ''", "title = unique('Item')"))
    assert not empty_text_filters(BAD.replace("title = ''", "title = ''\n    title = unique('Item')"))

def test_runtime_routes_only_matching_failure_to_writer():
    contract=build_contract(INVENTORY_SPEC)
    line=BAD.splitlines()[-1].strip()
    result=GateResult(checks=[GateCheck(name='ui_smoke',passed=False)], failures=[GateFailure('test_ui_smoke.py::test_empty', '>       '+line+'\nAssertionError: count')])
    assert classify(result,contract=contract,ui_test_source=BAD)['class']=='test_defect'
    result.failures[0].message='>       expect(error).to_be_visible()\nAssertionError'
    assert classify(result,contract=contract,ui_test_source=BAD)['class']=='app_defect'
