import json

from test_pipeline import FakeGate, api_fail, ok_result

from svaga_orch.batch import build_summary, fetch_fullstack_bench, in_scope, label_rejection, run_batch
from svaga_orch.emitter import Emitter
from svaga_orch.fixtures.inventory import RESPONSES
from svaga_orch.llm import ScriptedLLM
from svaga_orch.pipeline import Deps, Options, run_pipeline
from svaga_orch.repair_client import InProcessRepairClient

ROWS = [
    {"id": "000003", "instruction": "Please implement a multi-company dashboard.", "application_type": "ERP Platforms",
     "Category": {"primary_category": "Data Management", "subcategories": ["CRUD Operations"]}},
    {"id": "000002", "instruction": "A brochure site.", "application_type": "Company Brochure Sites",
     "Category": {"primary_category": "Content Presentation", "subcategories": ["Static Page Generation"]}},
    {"id": "000009", "instruction": "A snake game with scores.", "application_type": "Browser-Based Games",
     "Category": {"primary_category": "Data Management", "subcategories": ["CRUD Operations"]}},
    {"id": "000001", "instruction": "Please implement a stock report site.", "application_type": "Analytics Platforms/Dashboards",
     "Category": {"primary_category": "Data Management", "subcategories": ["CRUD Operations", "API Integration"]}},
]


class FakeResponse:
    def __init__(self, data):
        self.data = data

    def raise_for_status(self):
        pass

    def json(self):
        return self.data


def fake_get(url, params=None, timeout=None):
    rows = ROWS if params["offset"] == 0 else []
    return FakeResponse({"rows": [{"row": r} for r in rows]})


def test_fullstack_bench_selection_is_in_scope_and_ordered():
    assert [in_scope(r) for r in ROWS] == [True, False, False, True]
    picked = fetch_fullstack_bench(5, get=fake_get)
    assert [p["id"] for p in picked] == ["fsb-000001", "fsb-000003"]
    assert [p["id"] for p in fetch_fullstack_bench(0, ids=["000002"], get=fake_get)] == ["fsb-000002"]


def test_rejection_labels():
    assert label_rejection("tests/test_api.py line 4: asserts an exact list length") == "tests: exact list length"
    assert label_rejection("App.tsx is missing these exact data-testid values") == "frontend: missing exact test id"
    assert label_rejection("something new") == "other"


def test_batch_summary_counts_runs_repairs_and_checks(tmp_path):
    gates = {"a": [[ok_result()], [api_fail(), ok_result()]], "b": [[api_fail(), api_fail(), api_fail()], [ok_result()]]}

    def run_one(req, run_dir):
        k = int(run_dir.name.split("-")[1]) - 1
        responses = {**RESPONSES, "repair_agent": RESPONSES["repair_agent"] * 2}
        if req["id"] == "a" and k == 0:  # one pre-gate rejection to count
            bad = RESPONSES["frontend_agent"][0].replace('data-testid="items-row"', 'data-testid="items-row-x"')
            responses["frontend_agent"] = [bad, RESPONSES["frontend_agent"][0]]
        llm = ScriptedLLM(responses)
        em = Emitter(f"{req['id']}-{k}")
        deps = Deps(llm=llm, emitter=em, gate_runner=FakeGate(gates[req["id"]][k]),
                    repair_client=InProcessRepairClient(llm), options=Options())
        return run_pipeline(req["request"], run_dir, deps), em.events

    reqs = [{"id": "a", "request": "Inventory tracker app"}, {"id": "b", "request": "Inventory tracker app"}]
    s = run_batch(reqs, 2, tmp_path / "batch", run_one)
    assert s["runs"] == 4 and s["passed"] == 3 and s["statuses"] == {"succeeded": 3, "blocked": 1}
    assert s["per_request"]["b"]["blocked"] == 1
    assert s["repairs"]["attempted"] == 3 and s["repairs"]["fixed"] == 1  # a/run-2 fixed; b/run-1 twice not
    assert s["pre_gate_rejections"] == {"frontend: missing exact test id": 1}
    assert s["first_failed_check"]["api_tests"] == 2
    lines = (tmp_path / "batch" / "results.jsonl").read_text().splitlines()
    assert len(lines) == 4 and json.loads(lines[0])["request_id"] == "a"
    assert "3 of 4 runs passed" in (tmp_path / "batch" / "summary.md").read_text()
    assert build_summary([], [], 1)["runs"] == 0
