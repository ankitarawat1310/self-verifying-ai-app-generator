"""Week 2 and 3 verification features: triage classes, protected-file hashes, regression tests, contract
conformance, TypeScript repairs on the base model, and the optional Tier 2 critic."""

import json
import zipfile

from test_pipeline import CHECKS, REQUEST, FakeGate, api_fail, make, ok_result

from svaga_contracts import GateCheck, build_contract
from svaga_contracts.examples import INVENTORY_SPEC
from svaga_orch import critic, triage
from svaga_orch.emitter import Emitter
from svaga_orch.fixtures.inventory import RESPONSES
from svaga_orch.gate import GateFailure, GateResult
from svaga_orch.llm import ScriptedLLM
from svaga_orch.pipeline import Deps, Options, run_pipeline
from svaga_orch.repair_client import InProcessRepairClient
from svaga_orch.workspace import PROTECTED_FILES, render_contract_test


def ui_fail(message: str, nodeid: str = "test_ui_smoke.py::test_ac_6_add", flaky: bool = False):
    checks = [GateCheck(name=c, passed=True) for c in CHECKS[:4]] + [GateCheck(name="ui_smoke", passed=False, detail="0/1")]
    return GateResult(checks=checks, failures=[GateFailure(nodeid, message)], flaky=[nodeid] if flaky else [])


# ---- triage -----------------------------------------------------------------------------------------

def test_triage_classes():
    assert triage.classify(GateResult(infra_error="docker missing"))["class"] == "infrastructure"
    assert triage.classify(api_fail())["class"] == "app_defect"
    assert triage.classify(ui_fail("assert False", flaky=True))["class"] == "flaky"
    strict = "Error: strict mode violation: get_by_test_id('x-row').filter(has_text='100000') resolved to 3 elements"
    t = triage.classify(ui_fail(strict))
    assert t["class"] == "test_defect" and "more than one element" in t["reason"]
    assert triage.classify(api_fail(), ["tests/test_api.py"])["class"] == "protected_edit"


def test_flaky_failures_block_without_repair(tmp_path):
    res, em, llm = make(tmp_path, FakeGate([ui_fail("timeout", flaky=True)]))
    assert res.status == "blocked" and llm.calls["repair_agent"] == 0
    assert "no repair attempted" in next(e.message for e in em.events if e.stage == "triage")


STRICT = "strict mode violation: resolved to 2 elements"


def test_test_defect_goes_back_to_the_test_writer_not_to_repair(tmp_path):
    from svaga_orch.parsing import parse_files

    ui = parse_files(RESPONSES["test_writer"][1])["tests/test_ui_smoke.py"]
    fixed = f"RATIONALE: filter the row first.\n\n### FILE: tests/test_ui_smoke.py\n```python\n{ui.rstrip()}\n# row filtered\n```\n"
    responses = {**RESPONSES, "test_writer": [*RESPONSES["test_writer"], fixed]}
    res, em, llm = make(tmp_path, FakeGate([ui_fail(STRICT), ok_result()]), responses=responses)
    assert res.status == "succeeded" and llm.calls["repair_agent"] == 0 and llm.calls["test_writer"] == 3
    assert any(e.stage == "test_writer" and "Corrected the failing tests" in e.message for e in em.events)
    protected = json.loads((tmp_path / "run" / "protected.json").read_text())
    import hashlib
    now = hashlib.sha256((tmp_path / "run" / "app" / "tests" / "test_ui_smoke.py").read_bytes()).hexdigest()
    assert protected["tests/test_ui_smoke.py"] == now  # the corrected test is frozen again


def test_test_defect_blocks_when_the_correction_fails_or_repeats(tmp_path):
    res, em, llm = make(tmp_path / "a", FakeGate([ui_fail(STRICT)]))  # no answer recorded for the fix
    assert res.status == "blocked" and llm.calls["repair_agent"] == 0
    from svaga_orch.parsing import parse_files

    ui = parse_files(RESPONSES["test_writer"][1])["tests/test_ui_smoke.py"]
    fixed = f"### FILE: tests/test_ui_smoke.py\n```python\n{ui.rstrip()}\n# changed\n```\n"
    responses = {**RESPONSES, "test_writer": [*RESPONSES["test_writer"], fixed]}
    res, em, llm = make(tmp_path / "b", FakeGate([ui_fail(STRICT), ui_fail(STRICT)]), responses=responses)
    assert res.status == "blocked" and llm.calls["test_writer"] == 3  # one correction only, then blocked


def test_fix_tests_may_not_drop_tests():
    import pytest

    from svaga_contracts import build_contract as bc
    from svaga_orch.agents import AgentError, fix_tests

    src = "def test_a(page):\n    assert True\n\n\ndef test_b(page):\n    assert True\n"
    drop = "### FILE: tests/test_ui_smoke.py\n```python\ndef test_a(page):\n    assert 1\n```\n"
    llm = ScriptedLLM({"test_writer": [drop] * 3})
    with pytest.raises(AgentError, match="removed or renamed"):
        fix_tests(llm, bc(INVENTORY_SPEC), "tests/test_ui_smoke.py", src, ["test_ui_smoke.py::test_a"], "x", "err")


# ---- protected files ----------------------------------------------------------------------------

def test_protected_hashes_are_recorded_and_checked_before_every_gate(tmp_path):
    class TamperingGate(FakeGate):
        def run(self, app_dir):
            result = super().run(app_dir)
            (app_dir / "tests" / "test_api.py").write_text("def test_ok():\n    pass\n")  # something edits a test
            return result

    responses = {**RESPONSES, "repair_agent": RESPONSES["repair_agent"] * 2}
    gate = TamperingGate([api_fail(), ok_result()])
    res, em, _ = make(tmp_path, gate, responses=responses)
    protected = json.loads((tmp_path / "run" / "protected.json").read_text())
    assert "tests/test_api.py" in protected and "contract.json" in protected and "tests/test_contract.py" in protected
    assert res.status == "blocked" and gate.calls == 1  # the second gate never ran on tampered tests
    assert any("Protected files changed" in e.message for e in em.events)


def test_protected_list_covers_contract_tests_and_template():
    for f in ("contract.json", "backend/app/schemas.py", "tests/test_ui_smoke.py", "tests/conftest.py",
              "compose.gate.yml", "backend/app/db.py"):
        assert f in PROTECTED_FILES


# ---- regression tests and report ----------------------------------------------------------------

def test_fixed_failures_are_kept_as_regression_tests_in_the_report(tmp_path):
    res, _, _ = make(tmp_path, FakeGate([api_fail(), ok_result()]), plant_bug=True)
    z = zipfile.ZipFile(res.bundle_path)
    report = json.loads(z.read("inventory-tracker/verification_report.json"))
    assert report["regression_tests"] == ["tests/test_api.py::test_ac_1"]
    assert "tests/test_api.py" in report["protected_file_hashes"]
    assert report["advisory_findings"] == []


# ---- contract conformance -----------------------------------------------------------------------

def test_conformance_test_is_generated_from_the_contract(tmp_path):
    src = render_contract_test(build_contract(INVENTORY_SPEC))
    compile(src, "test_contract.py", "exec")
    assert "test_duplicate_unique_value_returns_409" in src and '"items"' in src
    res, _, _ = make(tmp_path, FakeGate([ok_result()]))
    assert (tmp_path / "run" / "app" / "tests" / "test_contract.py").exists()


# ---- TypeScript repairs on the base model -------------------------------------------------------

def test_typescript_failures_go_to_the_ui_repair_client(tmp_path):
    calls = []

    class Recording:
        def __init__(self, name, inner):
            self.name, self.inner = name, inner

        def repair(self, req):
            calls.append((self.name, req.language))
            return self.inner.repair(req)

    good_tsx = RESPONSES["frontend_agent"][0].split("RATIONALE:", 1)[1].split("\n", 1)[1]
    responses = {**RESPONSES, "repair_agent": ["RATIONALE: rewrote the UI." + "\n" + good_tsx]}
    llm = ScriptedLLM(responses)
    em = Emitter("run-ts")
    base = InProcessRepairClient(llm)
    deps = Deps(llm=llm, emitter=em, gate_runner=FakeGate([ui_fail("assert False"), ok_result()]),
                repair_client=Recording("python", base), ui_repair_client=Recording("typescript", base),
                options=Options())
    res = run_pipeline(REQUEST, tmp_path / "run", deps)
    assert calls == [("typescript", "typescript")] and res.status == "succeeded"


# ---- Tier 2 critic ------------------------------------------------------------------------------

CRITIC_ANSWER = ('RATIONALE: one possible issue.\n{"findings": [{"severity": "medium", "file": "backend/app/routes.py", '
                 '"rule": "AC-2", "finding": "update does not check the unique name before writing"}, '
                 '{"severity": "weird", "finding": "x"}, "not a dict"]}')


def test_critic_findings_are_advisory_and_reported(tmp_path):
    responses = {**RESPONSES, "critic": [CRITIC_ANSWER]}
    res, em, _ = make(tmp_path, FakeGate([ok_result()]), responses=responses, critic=True)
    assert res.status == "succeeded"
    report = json.loads(zipfile.ZipFile(res.bundle_path).read("inventory-tracker/verification_report.json"))
    assert [f["severity"] for f in report["advisory_findings"]] == ["medium", "low"]
    assert any(e.stage == "critic" and e.status == "succeeded" for e in em.events)


def test_critic_failure_never_blocks_the_release(tmp_path):
    responses = {**RESPONSES, "critic": ["no json at all"]}
    res, em, _ = make(tmp_path, FakeGate([ok_result()]), responses=responses, critic=True)
    assert res.status == "succeeded"
    assert any(e.stage == "critic" and e.status == "failed" for e in em.events)
    assert critic.parse_findings('{"findings": []}') == []


def test_gate_reruns_failed_tests_once_and_records_flaky(tmp_path):
    import subprocess

    from svaga_orch.gate import run_test_checks

    tests = tmp_path / "tests"
    tests.mkdir()
    for f in ("test_contract.py", "test_api.py", "test_ui_smoke.py"):
        (tests / f).write_text("")
    junit_fail = ('<testsuite><testcase classname="test_api" name="test_a"><failure message="boom"/></testcase>'
                  '<testcase classname="test_api" name="test_b"/></testsuite>')
    junit_pass = '<testsuite><testcase classname="test_api" name="test_a"/></testsuite>'
    calls = []

    def fake_pytest(args, junit):
        calls.append(args)
        if args == ["test_contract.py"]:
            junit.write_text('<testsuite><testcase classname="test_contract" name="t"/></testsuite>')
            return subprocess.CompletedProcess(args, 0, "", "")
        if args == ["test_api.py"]:
            junit.write_text(junit_fail)
            return subprocess.CompletedProcess(args, 1, "", "")
        junit.write_text(junit_pass)  # the re-run of the failed test passes
        return subprocess.CompletedProcess(args, 0, "", "")

    res = GateResult()
    run_test_checks(res, tests, tmp_path, fake_pytest, lambda check: None)
    assert calls == [["test_contract.py"], ["test_api.py"], ["test_api.py::test_a"]]
    assert res.flaky == ["test_api.py::test_a"] and not res.checks[-1].passed
    assert triage.classify(res)["class"] == "flaky"


# ---- snapshot repair experiment -----------------------------------------------------------------

def test_snapshot_experiment_freeze_replay_compare(tmp_path):
    from svaga_orch import experiments

    # one real failing run produces a snapshot with a repair request
    responses = {**RESPONSES, "repair_agent": RESPONSES["repair_agent"] * 2}
    res, _, _ = make(tmp_path / "batch" / "r1", FakeGate([api_fail(), ok_result()]), responses=responses, plant_bug=True)
    assert res.status == "succeeded"
    m = experiments.freeze([tmp_path / "batch"], tmp_path / "set")
    assert len(m["cases"]) == 1 and experiments.verify(tmp_path / "set") == []

    llm = ScriptedLLM({"repair_agent": RESPONSES["repair_agent"] * 2})
    s1 = experiments.replay(tmp_path / "set", "base-30b", InProcessRepairClient(llm), FakeGate([ok_result()]),
                            tmp_path / "out-a")
    assert s1["target_fixed"] == 1 and s1["regressions"] == 0
    s2 = experiments.replay(tmp_path / "set", "model-b", InProcessRepairClient(llm), FakeGate([api_fail()]),
                            tmp_path / "out-b")
    assert s2["target_fixed"] == 0
    table = experiments.compare([tmp_path / "out-a", tmp_path / "out-b"])
    assert table.index("base-30b") < table.index("model-b")

    # editing a frozen case is detected
    case = tmp_path / "set" / "cases" / "case-0001" / "app" / "backend" / "app" / "routes.py"
    case.write_text(case.read_text() + "\n# edited\n")
    assert experiments.verify(tmp_path / "set") == ["case-0001"]
