import pytest
from fastapi import HTTPException

from repair_service import app as service
from svaga_contracts import RepairRequest, RepairResponse


def test_selected_repair_model_is_per_request(monkeypatch):
    monkeypatch.setenv("REPAIR_MODELS", "repair-a,repair-b")
    seen = []
    def chat(system, user, model):
        seen.append(model)
        return "code", model, 1
    def repair(req, callback):
        _, model, _ = callback("system", "user")
        return RepairResponse(changed_files=["a.py"], files={"a.py": "pass"}, rationale="test", model=model)
    monkeypatch.setattr(service, "ollama_chat", chat)
    monkeypatch.setattr(service, "repair", repair)
    req = RepairRequest(run_id="test", contract_sha256="x", snapshot_hash="y", language="python",
                        permitted_paths=["a.py"], files={"a.py": "broken"},
                        failure={"check": "api_tests"}, remaining_budget=1)
    assert service.repair_endpoint(req, "repair-b").model == "repair-b"
    assert service.repair_endpoint(req, "repair-a").model == "repair-a"
    with pytest.raises(HTTPException) as exc:
        service.repair_endpoint(req, "not-enabled")
    assert exc.value.status_code == 422
    assert seen == ["repair-b", "repair-a"]
