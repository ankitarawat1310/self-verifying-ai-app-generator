"""The MVP request and its expected AppSpec. Used in tests and as a few-shot example for the Architect."""

from .contract import AppSpec

MVP_REQUEST = "Inventory tracker: items with name and quantity; list, add, edit, delete"

INVENTORY_SPEC = AppSpec.model_validate(
    {
        "app_name": "Inventory Tracker",
        "summary": "Track items and how many of each are in stock. Users can list, add, edit and delete items.",
        "entities": [
            {
                "name": "Item",
                "plural": "items",
                "fields": [
                    {"name": "name", "type": "string", "required": True, "unique": True},
                    {"name": "quantity", "type": "integer", "required": True, "minimum": 0},
                ],
            }
        ],
        "acceptance": [
            {"id": "AC-1", "kind": "api", "description": "Creating an item with a name and quantity returns 201 and the new item with an id"},
            {"id": "AC-2", "kind": "api", "description": "Listing items returns every created item"},
            {"id": "AC-3", "kind": "api", "description": "Updating an item changes its quantity; getting it afterwards shows the new value"},
            {"id": "AC-4", "kind": "api", "description": "Deleting an item returns 204 and getting it afterwards returns 404"},
            {"id": "AC-5", "kind": "api", "description": "A negative quantity or a missing name is rejected with 422"},
            {"id": "AC-6", "kind": "ui", "description": "A user can add an item through the form and see it in the list"},
        ],
    }
)
