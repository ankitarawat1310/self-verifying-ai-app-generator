import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from svaga_contracts import build_contract
from svaga_contracts.examples import INVENTORY_SPEC
from svaga_orch.workspace import render_contract_test, render_schemas_py


@pytest.mark.parametrize("field_type", ["string", "text"])
@pytest.mark.parametrize("required", [True, False])
def test_text_constraints_agree_across_generated_layers(field_type, required):
    spec = INVENTORY_SPEC.model_copy(deep=True)
    spec.entities[0].fields[0].type = field_type
    spec.entities[0].fields[0].required = required
    contract = build_contract(spec)
    prop = contract.openapi["components"]["schemas"]["ItemCreate"]["properties"]["name"]
    assert prop.get("minLength") == (1 if required else None)
    assert ("CHECK (length(name) >= 1)" in contract.ddl) == required
    ns = {}
    exec(render_schemas_py(contract), ns)
    model = ns["ItemCreate"]
    assert model(name="Widget", quantity=1).name == "Widget"
    if required:
        for body in ({"name": "", "quantity": 1}, {"name": " \t\r\n", "quantity": 1}, {"quantity": 1}, {"name": None, "quantity": 1}):
            with pytest.raises(ValidationError):
                model(**body)
    else:
        assert model(name="", quantity=1).name == ""
        assert model(quantity=1).name is None


def test_generated_gate_checks_create_and_update_through_http():
    contract = build_contract(INVENTORY_SPEC)
    ns = {}
    exec(render_schemas_py(contract), ns)
    model = ns["ItemCreate"]
    app = FastAPI()
    rows = {}

    @app.post("/api/items", status_code=201)
    def create(body: model):
        rows[1] = {**body.model_dump(), "id": 1}
        return rows[1]

    @app.put("/api/items/{id}")
    def update(id: int, body: model):
        rows[id] = {**body.model_dump(), "id": id}
        return rows[id]

    @app.get("/api/items/{id}")
    def get(id: int):
        return rows[id]

    @app.delete("/api/items/{id}", status_code=204)
    def delete(id: int):
        del rows[id]

    checks = {}
    exec(render_contract_test(contract), checks)
    with TestClient(app) as client:
        checks["test_empty_required_text_returns_422"](client, "items", "name")
        for field, value in (("name", "   "), ("quantity", -2147483649), ("quantity", 2147483648)):
            checks["test_validation_boundaries_return_422"](client, "items", field, value)
    assert rows == {}


@pytest.mark.parametrize("minimum", [None, -1e15, 0, 10])
def test_integer_storage_limits_match_openapi_and_schema(minimum):
    spec = INVENTORY_SPEC.model_copy(deep=True)
    spec.entities[0].fields[1].minimum = minimum
    spec.acceptance = spec.acceptance[:1]
    contract = build_contract(spec)
    prop = contract.openapi["components"]["schemas"]["ItemCreate"]["properties"]["quantity"]
    low = max(-2147483648, minimum) if minimum is not None else -2147483648
    assert prop["minimum"] == low and prop["maximum"] == 2147483647
    ns = {}
    exec(render_schemas_py(contract), ns)
    model = ns["ItemCreate"]
    for value in (low, 2147483647):
        assert model(name="Valid", quantity=int(value)).quantity == value
    for value in (-2147483649, 2147483648, low - 1):
        with pytest.raises(ValidationError):
            model(name="Valid", quantity=int(value))
