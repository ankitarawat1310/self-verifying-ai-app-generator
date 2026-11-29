"""Failure judge (after batch 10): before repair, an LLM that sees the contract, the failing generated tests and the
errors (never the app code) decides whether the test or the app is wrong. A wrong test goes to the test writer."""


from svaga_contracts import GateCheck, build_contract
from svaga_contracts.examples import INVENTORY_SPEC
from svaga_orch import agents
from svaga_orch.emitter import Emitter
from svaga_orch.fixtures.inventory import RESPONSES
from svaga_orch.gate import GateFailure, GateResult
from svaga_orch.llm import AgentRoutedLLM, LLMResult, ScriptedLLM, llm_from_env
from svaga_orch.parsing import parse_files
from svaga_orch.pipeline import Deps, Options, run_pipeline
from svaga_orch.repair_client import InProcessRepairClient

CHECKS = ("backend_build", "frontend_build", "migrate", "contract", "api_tests", "ui_smoke")
UI_SRC = parse_files(RESPONSES["test_writer"][1])["tests/test_ui_smoke.py"]
ROW_COUNT = GateFailure("tests/test_ui_smoke.py::test_ac_6_add_item_through_form",
                        "AssertionError: Locator expected to have count '1'\nActual value: 9")


def _result(fail_check=None, failures=()):
    checks = [GateCheck(name=c, passed=(c != fail_check)) for c in CHECKS]
    return GateResult(checks=checks, failures=list(failures))


class _Gate:
    def __init__(self, results):
        self.results = list(results)
        self.runs = 0

    def run(self, app_dir):
        self.runs += 1
        return self.results.pop(0)


def _judge(text):
    return ScriptedLLM({"failure_judge": [text]})


def test_verdict_parsing_defaults_to_app():
    c = build_contract(INVENTORY_SPEC)
    v = agents.failure_judge(_judge("VERDICT: TEST\nREASON: it counts every row."), c, "tests/test_ui_smoke.py",
                             UI_SRC, [ROW_COUNT])
    assert v.fault == "test" and "counts every row" in v.reason
    assert agents.failure_judge(_judge("**VERDICT:** test\nREASON: x"), c, "t", UI_SRC, [ROW_COUNT]).fault == "test"
    assert agents.failure_judge(_judge("I think the app is fine"), c, "t", UI_SRC, [ROW_COUNT]).fault == "app"
    assert agents.failure_judge(ScriptedLLM({}), c, "t", UI_SRC, [ROW_COUNT]).fault == "app"  # model unreachable


def test_judge_sees_failing_tests_but_never_app_code():
    c = build_contract(INVENTORY_SPEC)
    llm = _judge("VERDICT: APP\nREASON: the row is missing.")
    agents.failure_judge(llm, c, "tests/test_ui_smoke.py", UI_SRC, [ROW_COUNT])
    prompt = llm.prompts["failure_judge"][0]
    assert "def test_ac_6_add_item_through_form" in prompt and "have count '1'" in prompt
    assert "routes.py" not in prompt and "App.tsx" not in prompt and "useState" not in prompt


def _run(tmp_path, judge_answer, gate_results, extra=None):
    responses = {k: list(v) for k, v in RESPONSES.items()}
    responses["failure_judge"] = [judge_answer]
    responses.update(extra or {})
    llm = ScriptedLLM(responses)
    em = Emitter("judge")
    gate = _Gate(gate_results)
    deps = Deps(llm=llm, emitter=em, gate_runner=gate, repair_client=InProcessRepairClient(llm),
                ui_repair_client=InProcessRepairClient(llm), options=Options())
    return run_pipeline("Inventory tracker: items with name and quantity", tmp_path / "run", deps), em, llm, gate


def test_test_verdict_sends_the_test_back_to_the_test_writer(tmp_path):
    fixed = UI_SRC.rstrip() + "\n\n# corrected: look for the created row only\n"
    fix = f"RATIONALE: count only the created row.\n\n### FILE: tests/test_ui_smoke.py\n```python\n{fixed}```\n"
    responses = {"test_writer": [*RESPONSES["test_writer"], fix]}
    result, em, llm, gate = _run(tmp_path, "VERDICT: TEST\nREASON: it counts every row; the table has seed rows.",
                                 [_result("ui_smoke", [ROW_COUNT]), _result()], responses)
    assert result.status == "succeeded" and gate.runs == 2
    verdict = next(e for e in em.events if e.agent == "failure_judge" and e.status == "succeeded")
    assert verdict.detail["verdict"] == "test" and "counts every row" in verdict.message
    assert llm.calls.get("repair_agent", 0) == 0  # the app was not touched
    assert "# corrected" in (tmp_path / "run/app/tests/test_ui_smoke.py").read_text()


def test_app_verdict_goes_to_repair_as_before(tmp_path):
    result, em, llm, gate = _run(tmp_path, "VERDICT: APP\nREASON: the created row never appears.",
                                 [_result("ui_smoke", [ROW_COUNT]), _result()])
    assert any(e.agent == "failure_judge" and e.detail.get("verdict") == "app" for e in em.events if e.detail)
    assert llm.calls.get("repair_agent", 0) >= 1


def test_contract_check_is_never_judged(tmp_path):
    fail = GateFailure("tests/test_contract.py::test_list_newest_first[items]", "assert [1, 2] == [2, 1]")
    result, em, llm, gate = _run(tmp_path, "VERDICT: TEST\nREASON: should not be asked.",
                                 [_result("contract", [fail]), _result()])
    assert llm.calls.get("failure_judge", 0) == 0


def test_judge_off_switch(tmp_path):
    responses = {k: list(v) for k, v in RESPONSES.items()}
    llm = ScriptedLLM(responses)
    deps = Deps(llm=llm, emitter=Emitter("x"), gate_runner=_Gate([_result("ui_smoke", [ROW_COUNT]), _result()]),
                repair_client=InProcessRepairClient(llm), ui_repair_client=InProcessRepairClient(llm),
                options=Options(failure_judge=False))
    run_pipeline("Inventory tracker: items with name and quantity", tmp_path / "run", deps)
    assert llm.calls.get("failure_judge", 0) == 0


class _Named:
    def __init__(self, name):
        self.model = name

    def chat(self, system, user, *, agent):
        return LLMResult(text=self.model, model=self.model)


def test_agents_route_to_their_model():
    llm = AgentRoutedLLM(_Named("local"), {"architect": _Named("strong"), "failure_judge": _Named("strong")})
    assert llm.chat("s", "u", agent="architect").model == "strong"
    assert llm.chat("s", "u", agent="failure_judge").model == "strong"
    assert llm.chat("s", "u", agent="frontend_agent").model == "local"


def test_planner_model_from_environment(monkeypatch):
    monkeypatch.setenv("SVAGA_LLM_BASE_URL", "http://localhost:11434/v1")
    monkeypatch.setenv("SVAGA_LLM_MODEL", "svaga-qwen3-coder:30b")
    monkeypatch.delenv("SVAGA_PLANNER_MODEL", raising=False)
    assert llm_from_env().model == "svaga-qwen3-coder:30b"
    monkeypatch.setenv("SVAGA_PLANNER_MODEL", "big-local")
    llm = llm_from_env()
    assert isinstance(llm, AgentRoutedLLM)
    assert {a: m.model for a, m in llm.routes.items()} == {
        "architect": "big-local", "test_writer": "big-local", "failure_judge": "big-local"}
    assert llm.routes["architect"].base_url == "http://localhost:11434/v1"
    monkeypatch.setenv("SVAGA_PLANNER_AGENTS", "architect")
    assert set(llm_from_env().routes) == {"architect"}


def test_judge_eval_scores_and_reports_harmful_mistakes(tmp_path):
    import json

    from svaga_orch.judge_eval import run

    c = build_contract(INVENTORY_SPEC).model_dump(mode="json")
    old = {**c, "spec": {**c["spec"], "acceptance": [
        {"id": "AC-1", "kind": "api", "description": "An invalid email format returns 422"}]}}  # rejected today
    case = {"test_path": "tests/test_ui_smoke.py", "test_src": UI_SRC,
            "failures": [{"nodeid": ROW_COUNT.nodeid, "message": ROW_COUNT.message}]}
    cases = tmp_path / "cases.jsonl"
    cases.write_text("\n".join(json.dumps({**case, "id": i, "label": lab, "contract": con})
                               for i, (lab, con) in enumerate([("test", c), ("app", c), ("app", old)])) + "\n")
    llm = ScriptedLLM({"failure_judge": ["VERDICT: TEST\nREASON: a", "VERDICT: TEST\nREASON: b", "VERDICT: APP\nREASON: c"]})
    s = run(cases, llm, tmp_path / "out")
    assert s["correct"] == 2 and s["test_bugs_caught"] == "1 of 1"
    assert s["app_bugs_called_test (harmful)"] == "1 of 2"
    assert "✗" in (tmp_path / "out/summary.md").read_text(encoding="utf-8")
