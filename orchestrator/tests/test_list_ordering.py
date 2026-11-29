import pytest
from pydantic import ValidationError

from svaga_contracts import AppSpec
from svaga_contracts.examples import INVENTORY_SPEC


@pytest.mark.parametrize("description", [
    "Listing items returns every item in the order they were added",
    "Listing items returns oldest first",
    "Listing items returns ascending id order",
])
def test_conflicting_order_rejected(description):
    data = INVENTORY_SPEC.model_dump()
    data["acceptance"][0]["description"] = description
    with pytest.raises(ValidationError, match="contradicts list ordering"):
        AppSpec.model_validate(data)

@pytest.mark.parametrize("description", [
    "Listing items returns newest first by descending id",
    "Listing items returns reverse chronological order",
    "Listing items returns every saved item",
])
def test_supported_order_allowed(description):
    data = INVENTORY_SPEC.model_dump()
    data["acceptance"][0]["description"] = description
    AppSpec.model_validate(data)
