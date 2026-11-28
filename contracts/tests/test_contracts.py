import pytest
import sqlglot
from openapi_spec_validator import validate
from pydantic import ValidationError

from svaga_contracts import (
    AppSpec,
    Event,
    FailureEvidence,
    RepairRequest,
    RepairResponse,
    build_contract,
    compute_build_hash,
)
from svaga_contracts.examples import INVENTORY_SPEC


def test_inventory_contract_compiles_to_valid_openapi_and_ddl():
    c = build_contract(INVENTORY_SPEC)
    validate(c.openapi)  # raises if not a valid OpenAPI 3.1 document
    assert set(c.openapi["paths"]) == {"/api/items", "/api/items/{id}"}
    parsed = sqlglot.parse(c.ddl, read="postgres")
    assert len(parsed) == 1
    assert "quantity INTEGER NOT NULL CHECK (quantity >= 0)" in c.ddl
    assert "name VARCHAR(255) NOT NULL UNIQUE" in c.ddl


def test_contract_hash_is_stable_and_changes_with_spec():
    a = build_contract(INVENTORY_SPEC)
    b = build_contract(INVENTORY_SPEC)
    assert a.sha256 == b.sha256
    changed = INVENTORY_SPEC.model_copy(deep=True)
    changed.entities[0].fields[1].minimum = 1
    assert build_contract(changed).sha256 != a.sha256


@pytest.mark.parametrize("bad_name", ["Name", "1qty", "id", "select", "x" * 41])
def test_bad_field_names_rejected(bad_name):
    data = INVENTORY_SPEC.model_dump()
    data["entities"][0]["fields"][0]["name"] = bad_name
    with pytest.raises(ValidationError):
        AppSpec.model_validate(data)


def test_minimum_only_on_numeric_fields():
    data = INVENTORY_SPEC.model_dump()
    data["entities"][0]["fields"][0]["minimum"] = 0  # name is a string
    with pytest.raises(ValidationError):
        AppSpec.model_validate(data)


def test_event_requires_core_fields():
    e = Event(run_id="r1", seq=0, stage="architect", agent="architect", status="started", message="go")
    assert e.schema_version == "1" and e.attempt == 1
    with pytest.raises(ValidationError):
        Event(run_id="r1", seq=0, stage="nonsense", agent="x", status="started", message="go")


def _request(**kw):
    base = dict(
        run_id="r1",
        contract_sha256="c",
        snapshot_hash="s",
        language="python",
        permitted_paths=["backend/app/routes.py"],
        files={"backend/app/routes.py": "x = 1\n"},
        failure=FailureEvidence(check="api_tests", failing_tests=["t::a"]),
        remaining_budget=0,
    )
    base.update(kw)
    return RepairRequest(**base)


def test_repair_request_rejects_unpermitted_files():
    with pytest.raises(ValidationError):
        _request(files={"tests/test_api.py": "x"})


def test_repair_response_permission_check():
    req = _request()
    ok = RepairResponse(changed_files=["backend/app/routes.py"], files={"backend/app/routes.py": "y"}, rationale="r", model="m")
    assert ok.check_permitted(req) == []
    bad = RepairResponse(changed_files=["tests/test_api.py"], files={"tests/test_api.py": "y"}, rationale="r", model="m")
    assert bad.check_permitted(req) == ["tests/test_api.py"]
    with pytest.raises(ValidationError):
        RepairResponse(changed_files=["a"], files={"b": "y"}, rationale="r", model="m")


def test_build_hash_depends_on_content_not_order():
    h1, _ = compute_build_hash({"a": b"1", "b": b"2"})
    h2, _ = compute_build_hash({"b": b"2", "a": b"1"})
    h3, _ = compute_build_hash({"a": b"1", "b": b"3"})
    assert h1 == h2 != h3


def test_ui_conventions_cover_every_field():
    c = build_contract(INVENTORY_SPEC)
    items = c.ui["items"]
    assert items["inputs"] == {"name": "items-input-name", "quantity": "items-input-quantity"}
    assert items["row"] == "items-row"
