import pytest

from svaga_contracts import GateCheck, build_contract
from svaga_contracts.examples import INVENTORY_SPEC
from svaga_orch.agents import check_ui_tests
from svaga_orch.gate import GateFailure, GateResult
from svaga_orch.parsing import ParseError
from svaga_orch.triage import classify
from svaga_orch.ui_test_contract import unscoped_zero_row_counts

C=build_contract(INVENTORY_SPEC)
BAD="def test_invalid(page):\n    expect(page.get_by_test_id('items-row')).to_have_count(0)\n"

def test_reject_unfiltered_zero():
    with pytest.raises(ParseError, match="entire table"):
        check_ui_tests(BAD,C)

def test_aliases_and_safe_scoped_assertions():
    assert unscoped_zero_row_counts("def test_bad(page):\n    rows=page.get_by_test_id('items-row')\n    zero=0\n    expect(rows).to_have_count(zero)",C)
    assert not unscoped_zero_row_counts(BAD.replace("'items-row')", "'items-row').filter(has_text=title)"),C)
    assert not unscoped_zero_row_counts(BAD.replace('to_have_count(0)', 'to_have_count(before)'),C)
    assert not unscoped_zero_row_counts(BAD.replace('items-row','other-element'),C)

def test_classify_only_matching_failure():
    result=GateResult(checks=[GateCheck(name='ui_smoke',passed=False)],failures=[GateFailure('test_ui.py::test_invalid','> '+BAD.splitlines()[1].strip())])
    assert classify(result,contract=C,ui_test_source=BAD)['class']=='test_defect'
    result.failures[0].message='> expect(error).to_be_visible()'
    assert classify(result,contract=C,ui_test_source=BAD)['class']=='app_defect'
