from fastapi.testclient import TestClient

from repair_service import app as app_module
from repair_service.core import build_prompt, repair
from svaga_contracts import FailureEvidence, RepairRequest


def _req():
    return RepairRequest(
        run_id="r1",
        contract_sha256="c",
        snapshot_hash="s",
        language="python",
        permitted_paths=["backend/app/routes.py"],
        files={"backend/app/routes.py": "status_code=200\n"},
        context_files={"tests/test_api.py": "def test_x(): ..."},
        failure=FailureEvidence(check="api_tests", failing_tests=["test_api.py::test_ac_1"], log_excerpt="assert 200 == 201"),
        remaining_budget=1,
    )


ANSWER = "RATIONALE: create returned 200; the contract says 201.\n\n### FILE: backend/app/routes.py\n```python\nstatus_code=201\n```\n"


def test_prompt_contains_failure_and_files():
    p = build_prompt(_req())
    assert "assert 200 == 201" in p and "backend/app/routes.py" in p and "Read-only context" in p


def test_repair_parses_answer():
    resp = repair(_req(), lambda s, u, model=None: (ANSWER, "m", 10))
    assert resp.changed_files == ["backend/app/routes.py"]
    assert resp.files["backend/app/routes.py"] == "status_code=201\n"
    assert "201" in resp.rationale


def test_service_rejects_protected_file_edits(monkeypatch):
    bad = "RATIONALE: x\n\n### FILE: tests/test_api.py\n```python\npass\n```\n"
    monkeypatch.setattr(app_module, "ollama_chat", lambda s, u, model=None: (bad, "m", 1))
    client = TestClient(app_module.app)
    r = client.post("/repair", json=_req().model_dump(mode="json"))
    assert r.status_code == 422 and "protected" in r.json()["detail"]


def test_service_happy_path(monkeypatch):
    monkeypatch.setattr(app_module, "ollama_chat", lambda s, u, model=None: (ANSWER, "m", 1))
    client = TestClient(app_module.app)
    r = client.post("/repair", json=_req().model_dump(mode="json"))
    assert r.status_code == 200 and r.json()["changed_files"] == ["backend/app/routes.py"]


# ---- TypeScript windows answered with edit blocks (batch 6: 6 of 7 rewritten ranges could not be placed) ----

def _window_req():
    from svaga_contracts import FailureEvidence, RepairRequest

    files = {"frontend/src/App.tsx (lines 10-13)": '      <tr\n        data-testid="items-row"\n        style={{}}\n      >',
             "frontend/src/App.tsx (lines 40-41)": '      <button data-testid="items-save">Save</button>\n      <span/>'}
    return RepairRequest(run_id="r", contract_sha256="c", snapshot_hash="s", language="typescript",
                         permitted_paths=[*files, "frontend/src/App.tsx"], files=files, context_files={},
                         failure=FailureEvidence(check="ui_smoke", failing_tests=["t"], log_excerpt="x"),
                         remaining_budget=1)


def test_window_prompt_asks_for_edit_blocks():
    from repair_service.core import build_prompt

    assert "### EDIT:" in build_prompt(_window_req()) and "Do not rewrite the ranges" in build_prompt(_window_req())


def test_window_edit_blocks_are_applied_to_the_right_range():
    from repair_service.core import parse_response

    answer = ("RATIONALE: fix.\n\n### EDIT: frontend/src/App.tsx\n<<<<<<< SEARCH\n"
              '<button data-testid="items-save">Save</button>\n=======\n'
              '<button type="submit" data-testid="items-save">Save</button>\n>>>>>>> REPLACE\n')
    resp = parse_response(answer, _window_req(), "m", 1)
    assert resp.changed_files == ["frontend/src/App.tsx (lines 40-41)"]
    assert resp.files["frontend/src/App.tsx (lines 40-41)"].startswith('      <button type="submit"')  # indent kept


def test_window_edit_that_matches_nothing_is_a_parse_error():
    import pytest

    from repair_service.core import RepairParseError, parse_response

    answer = "### EDIT: frontend/src/App.tsx\n<<<<<<< SEARCH\nnot there\n=======\nx\n>>>>>>> REPLACE\n"
    with pytest.raises(RepairParseError, match="matches none of the ranges"):
        parse_response(answer, _window_req(), "m", 1)

