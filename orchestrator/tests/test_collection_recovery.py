import subprocess

import pytest

from svaga_orch.agents import check_fixture_timing
from svaga_orch.gate import GateResult, run_test_checks
from svaga_orch.parsing import ParseError
from svaga_orch.triage import classify


def exercise(tmp_path, first, second, code):
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_api.py").write_text("")
    calls = []
    def run(args, junit):
        calls.append(args)
        junit.write_text(first if len(calls) == 1 else second)
        return subprocess.CompletedProcess(args, 1 if len(calls) == 1 else code, "output", "")
    result = GateResult()
    run_test_checks(result, tests, tmp_path, run, lambda check: None)
    return result, calls


def test_collection_error_routes_to_test_writer_without_invalid_rerun(tmp_path):
    xml = '<testsuite><testcase name="test_api"><error message="collection failure">NameError: unique</error></testcase></testsuite>'
    result, calls = exercise(tmp_path, xml, '<testsuite/>', 5)
    assert calls == [["test_api.py"]]
    assert result.failures[0].nodeid == "test_api.py"
    assert result.flaky == []
    assert classify(result)["class"] == "test_defect"


@pytest.mark.parametrize("report,code", [
    ('<testsuite/>', 5),
    ('<testsuite/>', 0),
    ('<testsuite><testcase classname="test_api" name="test_a"><skipped/></testcase></testsuite>', 0),
    ('<testsuite><testcase classname="test_api" name="test_other"/></testsuite>', 0),
    ('<testsuite><testcase classname="test_api" name="test_a"/></testsuite>', 4),
    ('broken xml', 0),
])
def test_rerun_requires_matching_executed_pass(tmp_path, report, code):
    first = '<testsuite><testcase classname="test_api" name="test_a"><failure message="bad"/></testcase></testsuite>'
    result, calls = exercise(tmp_path, first, report, code)
    assert not result.flaky
    assert not result.passed
    assert 'exit code:' in result.logs['api_tests_rerun']


@pytest.mark.parametrize("source", [
    'payload = unique("BR")',
    '@pytest.mark.parametrize("payload", [unique("BR")])\ndef test_a(api): pass',
    'def test_a(payload=unique("BR")): pass',
])
def test_unique_is_rejected_during_collection(source):
    with pytest.raises(ParseError, match="fixture"):
        check_fixture_timing(source, "tests/test_api.py")


def test_unique_allowed_in_fixture_injected_body():
    check_fixture_timing('def test_a(api, unique):\n    value = unique("BR")', 'tests/test_api.py')


def test_collection_correction_after_seed_does_not_spend_second_repair(tmp_path):
    from test_pipeline import FakeGate, api_fail, make, ok_result

    from svaga_contracts import GateCheck
    from svaga_orch.fixtures.inventory import RESPONSES
    from svaga_orch.gate import GateFailure
    from svaga_orch.parsing import parse_files
    api = parse_files(RESPONSES['test_writer'][0])['tests/test_api.py']
    fixed = 'RATIONALE: Correct fixture timing.\n\n### FILE: tests/test_api.py\n```python\n' + api.rstrip() + '\n# fixture timing corrected\n```\n'
    responses = {**RESPONSES, 'test_writer': [*RESPONSES['test_writer'], fixed]}
    collection = GateResult(checks=[GateCheck(name='api_tests', passed=False)],
        failures=[GateFailure('test_api.py', "collection failure\nNameError: name 'unique' is not defined")])
    result, emitter, llm = make(tmp_path, FakeGate([api_fail(), collection, ok_result()]), responses=responses, plant_bug=True)
    assert result.status == 'succeeded'
    assert result.repair_rounds == 1
    assert llm.calls['test_writer'] == 3
    assert any(e.stage == 'test_writer' and 'Corrected the failing tests' in e.message for e in emitter.events)
