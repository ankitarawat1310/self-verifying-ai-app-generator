import pytest

from svaga_contracts import GateCheck
from svaga_orch.agents import check_no_html_validation
from svaga_orch.gate import GateFailure, GateResult
from svaga_orch.localize import plan_typescript
from svaga_orch.parsing import ParseError


@pytest.mark.parametrize('attribute', ['required', 'min={0}', 'max="10"', 'pattern="[a-z]+"'])
def test_constraints_after_arrow_handler_are_rejected(attribute):
    src = '<input onChange={(e) => setForm({...form, name: e.target.value})} ' + attribute + ' />'
    with pytest.raises(ParseError, match='HTML validation'):
        check_no_html_validation(src)


def test_attribute_words_inside_values_and_handlers_are_not_constraints():
    check_no_html_validation('<input title="required > min" onChange={(e) => f({required: true})} />')


def test_browser_repair_includes_handler_and_state():
    src = 'const [error, setError] = useState(null);\nconst submit = () => setError("invalid");\n' + '\n' * 90
    src += '<form onSubmit={submit}><div data-testid="items-error">{error}</div></form>'
    plan = plan_typescript(src, 'ui_smoke', [GateFailure('test_validation', 'get_by_test_id("items-error")')], '')
    assert 'const submit' in next(iter(plan.files.values()))
    assert any('noValidate' in h for h in plan.hints)


def test_blank_line_repair_rejected_and_next_attempt_expands_context(tmp_path):
    from test_pipeline import FakeGate, make, ok_result

    from svaga_orch.fixtures.inventory import RESPONSES
    from svaga_orch.parsing import parse_files
    source = parse_files(RESPONSES['frontend_agent'][0])['frontend/src/App.tsx']
    answer = 'RATIONALE: fix\n### FILE: frontend/src/App.tsx\n```tsx\n' + source.replace('\n\n', '\n', 1) + '\n```'
    failed = GateResult(checks=[GateCheck(name='ui_smoke', passed=False)],
                        failures=[GateFailure('test_validation', 'get_by_test_id("items-error")')])
    meaningful = answer.replace('<form ', '<form noValidate ', 1)
    result, emitter, _ = make(tmp_path, FakeGate([failed, failed, ok_result()]),
                              responses={**RESPONSES, 'repair_agent': [answer, meaningful]})
    assert result.status == 'succeeded'
    assert any('blank lines' in e.message for e in emitter.events)
    plans = [e.detail for e in emitter.events if e.agent == 'fault_localizer']
    assert [p['mode'] for p in plans] == ['window', 'file']
