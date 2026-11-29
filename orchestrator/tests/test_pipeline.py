"""Pipeline routing tests with recorded model responses and a fake gate (no Postgres, Node or Docker needed)."""

import os
import zipfile

import pytest

from svaga_contracts import GateCheck
from svaga_orch.emitter import Emitter
from svaga_orch.fixtures.inventory import RESPONSES
from svaga_orch.gate import GateFailure, GateResult, LocalGateRunner
from svaga_orch.llm import ScriptedLLM
from svaga_orch.pipeline import Deps, Options, run_pipeline
from svaga_orch.repair_client import InProcessRepairClient

REQUEST = "Inventory tracker: items with name and quantity; list, add, edit, delete"
CHECKS = ("backend_build", "frontend_build", "migrate", "api_tests", "ui_smoke")


def ok_result():
    return GateResult(checks=[GateCheck(name=c, passed=True, detail="ok") for c in CHECKS])


def api_fail():
    checks = [GateCheck(name=c, passed=True) for c in CHECKS[:3]] + [GateCheck(name="api_tests", passed=False, detail="2/7")]
    return GateResult(checks=checks, failures=[GateFailure("tests/test_api.py::test_ac_1", "assert 200 == 201")])


class FakeGate:
    def __init__(self, results):
        self.results = list(results)
        self.calls = 0

    def run(self, app_dir):
        self.calls += 1
        return self.results.pop(0)


def make(tmp_path, gate, responses=None, **opts):
    llm = ScriptedLLM(responses or RESPONSES)
    em = Emitter("run-1")
    deps = Deps(llm=llm, emitter=em, gate_runner=gate, repair_client=InProcessRepairClient(llm), options=Options(**opts))
    return run_pipeline(REQUEST, tmp_path / "run", deps), em, llm


def test_pass_first_time_produces_bundle(tmp_path):
    res, em, llm = make(tmp_path, FakeGate([ok_result()]))
    assert res.status == "succeeded" and res.bundle_path.exists() and res.repair_rounds == 0
    names = zipfile.ZipFile(res.bundle_path).namelist()
    assert "inventory-tracker/verification_report.json" in names
    assert "inventory-tracker/tests/test_api.py" in names
    assert llm.calls["repair_agent"] == 0
    # events are numbered without gaps and every one after the architect carries the contract hash
    assert [e.seq for e in em.events] == list(range(len(em.events)))
    assert all("contract_sha256" in e.detail for e in em.events if e.stage not in ("queued", "architect"))


def test_test_writer_never_sees_code(tmp_path):
    _, _, llm = make(tmp_path, FakeGate([ok_result()]))
    prompt = llm.prompts["test_writer"][0]
    assert "repository" not in prompt and "APIRouter" not in prompt and "App.tsx" not in prompt


def test_failure_is_repaired_then_packaged(tmp_path):
    res, em, _ = make(tmp_path, FakeGate([api_fail(), ok_result()]), plant_bug=True)
    assert res.status == "succeeded" and res.repair_rounds == 1
    repaired = [e for e in em.events if e.stage == "repair" and e.status == "succeeded"]
    assert repaired and "backend/app/routes.py" in repaired[0].detail["diffs"]
    routes = (tmp_path / "run" / "app" / "backend/app/routes.py").read_text()
    assert "status_code=201" in routes


def test_budget_exhausted_blocks_release(tmp_path):
    responses = {**RESPONSES, "repair_agent": RESPONSES["repair_agent"] * 2}
    res, em, _ = make(tmp_path, FakeGate([api_fail(), api_fail(), api_fail()]), responses=responses)
    assert res.status == "blocked" and res.bundle_path is None
    assert em.events[-1].status == "blocked" and "unresolved after 2" in em.events[-1].message
    assert not (tmp_path / "run" / "bundle.zip").exists()


def test_protected_file_edit_blocks_release(tmp_path):
    evil = "RATIONALE: just change the test\n\n### FILE: tests/test_api.py\n```python\ndef test_ok():\n    pass\n```\n"
    responses = {**RESPONSES, "repair_agent": [evil]}
    gate = FakeGate([api_fail()])
    res, em, _ = make(tmp_path, gate, responses=responses)
    assert res.status == "blocked" and gate.calls == 1
    assert any(e.status == "blocked" and e.stage == "repair" for e in em.events)
    # the protected test file is untouched
    assert "def test_ac_1_create_item" in (tmp_path / "run" / "app" / "tests/test_api.py").read_text()


def test_infrastructure_failure_is_not_repaired(tmp_path):
    res, em, llm = make(tmp_path, FakeGate([GateResult(infra_error="docker was not found on PATH")]))
    assert res.status == "blocked" and llm.calls["repair_agent"] == 0


def test_bad_model_output_is_retried_then_fails(tmp_path):
    responses = {**RESPONSES, "architect": ["not json", "still not json", "no json either"]}
    res, em, _ = make(tmp_path, FakeGate([]), responses=responses)
    assert res.status == "failed" and "architect failed after 3 attempts" in res.error


@pytest.mark.skipif(not os.environ.get("SVAGA_GATE_PG_ADMIN_URL"), reason="needs Postgres, Node and Chrome")
def test_end_to_end_local_gate(tmp_path):
    """Real gate: Postgres, uvicorn, tsc + vite build, pytest and a Chromium browser test."""
    res, em, _ = make(tmp_path, LocalGateRunner(cache_dir=tmp_path / "cache"), plant_bug=True)
    assert res.status == "succeeded", [e.message for e in em.events if e.stage == "gate"]
    assert res.repair_rounds == 1


def test_failing_app_is_frozen_with_its_repair_case(tmp_path):
    import json

    from svaga_contracts import RepairRequest, RepairResponse

    res, em, _ = make(tmp_path, FakeGate([api_fail(), ok_result()]), plant_bug=True)
    assert res.status == "succeeded"
    snap = tmp_path / "run" / "snapshots" / "round-1"
    # the frozen app is the failing version; the live app was repaired afterwards
    assert "status_code=200" in (snap / "app/backend/app/routes.py").read_text()
    assert "status_code=201" in (tmp_path / "run" / "app/backend/app/routes.py").read_text()
    assert not (snap / "app/frontend/node_modules").exists()
    failure = json.loads((snap / "failure.json").read_text())
    assert failure["failed_check"] == "api_tests" and failure["failures"][0]["nodeid"].endswith("test_ac_1")
    req = RepairRequest.model_validate_json((snap / "repair_request.json").read_text())
    assert req.permitted_paths and req.failure.check == "api_tests"
    RepairResponse.model_validate_json((snap / "repair_response.json").read_text())
    assert json.loads((snap / "outcome.json").read_text())["next_gate_passed"] is True
    gate_failed = next(e for e in em.events if e.stage == "gate" and e.status == "failed")
    assert gate_failed.detail["snapshot"] == "snapshots/round-1"


def test_infrastructure_failure_is_not_snapshotted(tmp_path):
    make(tmp_path, FakeGate([GateResult(infra_error="docker was not found on PATH")]))
    assert not (tmp_path / "run" / "snapshots").exists()


def ui_fail():
    checks = [GateCheck(name=c, passed=True) for c in CHECKS[:4]] + [GateCheck(name="ui_smoke", passed=False, detail="0/1")]
    return GateResult(checks=checks, failures=[GateFailure("tests/test_ui_smoke.py::test_ac_6", "not found")],
                      logs={"browser": '{"test_ids_on_page": {"items-row-1": 1}}'})


def test_outcome_scores_the_repair_target_not_the_whole_gate(tmp_path):
    import json

    responses = {**RESPONSES, "repair_agent": RESPONSES["repair_agent"] * 2}
    res, em, llm = make(tmp_path, FakeGate([api_fail(), ui_fail(), ui_fail()]), responses=responses)
    o = json.loads((tmp_path / "run" / "snapshots" / "round-1" / "outcome.json").read_text())
    assert o["target_check"] == "api_tests" and o["target_fixed"] is True and o["next_gate_passed"] is False
    assert o["previously_failing_still_failing"] == []
    # the UI repair got the browser state; the Python repair did not
    assert "items-row-1" in llm.prompts["repair_agent"][1]
    assert "browser state" not in llm.prompts["repair_agent"][0]


@pytest.mark.skipif(not os.environ.get("SVAGA_GATE_PG_ADMIN_URL"), reason="needs Postgres, Node and Chrome")
def test_failed_browser_test_leaves_browser_state(tmp_path):
    """Real local gate: break the row test id after generation; the gate must hand back what the page showed."""
    res, _, _ = make(tmp_path, FakeGate([ok_result()]))
    app = tmp_path / "run" / "app"
    tsx = app / "frontend/src/App.tsx"
    tsx.write_text(tsx.read_text().replace('data-testid="items-row"', "data-testid={`items-row-${item.id}`}"))
    result = LocalGateRunner(cache_dir=tmp_path / "cache").run(app)
    assert not result.passed and result.first_failed.name == "ui_smoke"
    assert '"items-row-' in result.logs["browser"] and "test_ids_on_page" in result.logs["browser"]


@pytest.mark.skipif(not os.environ.get("SVAGA_GATE_PG_ADMIN_URL"), reason="needs Postgres, Node and Chrome")
def test_broken_seed_fails_migrate_with_the_database_error(tmp_path):
    """batch-1: migrate failures reached repair without the Postgres error. Now the backend log goes along."""
    from svaga_orch.pipeline import failure_evidence

    make(tmp_path, FakeGate([ok_result()]))
    app = tmp_path / "run" / "app"
    (app / "backend/migrations/002_seed.sql").write_text(
        "INSERT INTO items (name, quantity) VALUES ('a', 1) ON CONFLICT DO NOTHING, ('b', 2);\n")
    result = LocalGateRunner(cache_dir=tmp_path / "cache").run(app)
    assert result.first_failed.name == "migrate"
    evidence = failure_evidence(result, "python")
    assert "SyntaxError" in evidence and "backend server log" in evidence


def test_localizer_event_matches_request_sent_to_repair(tmp_path):
    llm = ScriptedLLM(RESPONSES)
    em = Emitter("inspect-repair")
    captured = []
    inner = InProcessRepairClient(llm)

    class Capture:
        def repair(self, req):
            captured.append(req.model_dump(mode="json"))
            return inner.repair(req)

    deps = Deps(llm=llm, emitter=em, gate_runner=FakeGate([api_fail(), ok_result()]),
                repair_client=Capture(), options=Options(plant_bug=True))
    result = run_pipeline(REQUEST, tmp_path / "run", deps)
    assert result.status == "succeeded"
    event = next(e for e in em.events if e.agent == "fault_localizer")
    assert event.detail["repair_request"] == captured[0]
    assert any("status_code=200" in code for code in captured[0]["files"].values())
