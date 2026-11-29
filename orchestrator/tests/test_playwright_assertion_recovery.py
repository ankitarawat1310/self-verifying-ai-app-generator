import pytest

from svaga_contracts import build_contract
from svaga_contracts.examples import INVENTORY_SPEC
from svaga_orch.agents import check_playwright_assertions, fix_tests
from svaga_orch.llm import ScriptedLLM
from svaga_orch.parsing import ParseError


@pytest.mark.parametrize('expression', ['expect(page.get_by_test_id("items-list").inner_text()).to_equal(baseline)', 'expect(value).to_equal(baseline)'])
def test_invalid_playwright_assertion(expression):
    with pytest.raises(ParseError):
        check_playwright_assertions('from playwright.sync_api import expect\n' + expression)

def test_valid_assertions():
    check_playwright_assertions('from playwright.sync_api import expect\nexpect(page.get_by_test_id("items-list")).to_have_text(baseline)\nassert actual == baseline')

def test_ambiguous_test_edit_recovers_with_complete_file():
    src = 'from playwright.sync_api import expect\n\ndef test_a(page):\n    assert True\n\ndef test_b(page):\n    assert True\n'
    bad = '### EDIT: tests/test_ui_smoke.py\n<<<<<<< SEARCH\n    assert True\n=======\n    assert 1 == 1\n>>>>>>> REPLACE\n'
    corrected = src.replace('def test_a(page):\n    assert True', 'def test_a(page):\n    assert 1 == 1')
    good = '### FILE: tests/test_ui_smoke.py\n```python\n' + corrected + '```'
    llm = ScriptedLLM({'test_writer': [bad, good]})
    result = fix_tests(llm, build_contract(INVENTORY_SPEC), 'tests/test_ui_smoke.py', src, ['test_ui_smoke.py::test_a'], 'test defect', 'error')
    assert result.attempts == 2
    assert 'Return complete corrected files' in llm.prompts['test_writer'][1]
    assert result.files['tests/test_ui_smoke.py'].strip() == corrected.strip()
