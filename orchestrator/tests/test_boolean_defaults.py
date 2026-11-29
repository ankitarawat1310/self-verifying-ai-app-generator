import pytest

from svaga_contracts import AppSpec, build_contract
from svaga_contracts.examples import INVENTORY_SPEC
from svaga_orch.workspace import render_schemas_py


@pytest.mark.parametrize("default", [False, True])
def test_boolean_default_agrees_across_compiled_layers(default):
    data=INVENTORY_SPEC.model_dump()
    data["entities"][0]["fields"].append({"name":"active", "type":"boolean", "required":True, "default":default})
    c=build_contract(AppSpec.model_validate(data))
    scope={}
    exec(render_schemas_py(c), scope)
    model=scope["ItemCreate"]
    assert model(name="item",quantity=1).active is default
    assert model(name="item",quantity=1,active=not default).active is not default
    with pytest.raises(ValueError):
        model(name="item",quantity=1,active=None)
    with pytest.raises(ValueError):
        model(name="item",quantity=1,active="false")
    schema=c.openapi["components"]["schemas"]["ItemCreate"]
    assert schema["properties"]["active"]["default"] is default
    assert "active" not in schema["required"]
