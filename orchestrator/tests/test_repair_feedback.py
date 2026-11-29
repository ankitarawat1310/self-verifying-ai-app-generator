from pathlib import Path

from svaga_contracts import RepairRequest, RepairResponse
from svaga_orch.repair_feedback import retry_unchanged


def test_saved_noop_retries_once_with_schema_and_feedback():
    snap = Path(__file__).parent / "data/seed_noop"
    req = RepairRequest.model_validate_json((snap / "repair_request.json").read_text())
    resp = RepairResponse.model_validate_json((snap / "repair_response.json").read_text())
    schema = "backend/app/schemas.py"
    req.context_files[schema] = (snap / "app" / schema).read_text()
    calls = []
    class Client:
        def repair(self, request):
            calls.append(request)
            return resp  # A second no-op must NOT loop again.
    records = []
    retry, result = retry_unchanged(Client(), req, resp,
        lambda path: (snap / "app" / path).read_text(),
        lambda r, s: records.append((r, s)))
    assert len(calls) == len(records) == 1
    assert "RETRY FEEDBACK" in retry.failure.log_excerpt
    assert "default=None" in retry.context_files[schema]
    assert retry.permitted_paths == req.permitted_paths
    assert schema not in retry.permitted_paths
    assert retry.remaining_budget == req.remaining_budget
    assert result == resp


def test_meaningful_change_and_protected_change_are_not_retried():
    req = RepairRequest(run_id="test", contract_sha256="x", snapshot_hash="x",
        language="python", permitted_paths=["backend/app/repository.py"],
        files={"backend/app/repository.py": "def f():\n    return None\n"},
        failure={"check": "api_tests"}, remaining_budget=1)
    class Client:
        def repair(self, req):
            raise AssertionError("Unexpected retry")
    for path, code in [("backend/app/repository.py", "def f():\n    return False\n"),
                        ("backend/app/schemas.py", "protected")]:
        resp = RepairResponse(changed_files=[path], files={path:code}, rationale="", model="seed")
        assert retry_unchanged(Client(), req, resp, req.files.__getitem__,
                              lambda *args: None) == (req, resp)


def test_blank_line_only_repair_retries_and_returns_second_change():
    path = "backend/app/repository.py"
    req = RepairRequest(run_id="test", contract_sha256="x", snapshot_hash="x",
        language="python", permitted_paths=[path], files={path: "def f():\n    return None\n"},
        failure={"check": "api_tests"}, remaining_budget=0)
    first = RepairResponse(changed_files=[path], files={path: "def f():\n\n    return None\n"},
                           rationale="", model="seed")
    second = RepairResponse(changed_files=[path], files={path: "def f():\n    return False\n"},
                            rationale="", model="seed")
    class Client:
        def repair(self, request):
            assert "no code change" in request.failure.log_excerpt
            return second
    assert retry_unchanged(Client(), req, first, req.files.__getitem__,
                          lambda *args: None)[1] == second
