"""Hand-written responses for the MVP request ("Inventory tracker ..."), in the exact format each agent
must produce. Used by ScriptedLLM in tests and by `python -m svaga_orch run --fixture inventory`."""

import json

from svaga_contracts.examples import INVENTORY_SPEC

ARCHITECT = (
    "RATIONALE: One Item entity with a unique name and a non-negative quantity covers the request; "
    "nothing was out of scope.\n\n```json\n" + json.dumps(INVENTORY_SPEC.model_dump(mode="json"), indent=2) + "\n```\n"
)

TEST_WRITER = '''RATIONALE: One API test per api rule plus a duplicate-name check; one browser test adds an item through the form.

### FILE: tests/test_api.py
```python
"""API tests written from the contract before any code existed."""


def create(api, unique, quantity=5):
    r = api.post("/api/items", json={"name": unique("Item"), "quantity": quantity})
    assert r.status_code == 201, r.text
    return r.json()


def test_ac_1_create_item(api, unique):
    """Creating an item with a name and quantity returns 201 and the new item with an id"""
    name = unique("Widget")
    r = api.post("/api/items", json={"name": name, "quantity": 3})
    assert r.status_code == 201
    body = r.json()
    assert body["name"] == name
    assert body["quantity"] == 3
    assert isinstance(body["id"], int)


def test_ac_2_list_items(api, unique):
    """Listing items returns every created item"""
    a = create(api, unique)
    b = create(api, unique)
    r = api.get("/api/items")
    assert r.status_code == 200
    ids = {i["id"] for i in r.json()}
    assert {a["id"], b["id"]} <= ids


def test_ac_3_update_item(api, unique):
    """Updating an item changes its quantity; getting it afterwards shows the new value"""
    item = create(api, unique, quantity=1)
    r = api.put(f"/api/items/{item['id']}", json={"name": item["name"], "quantity": 9})
    assert r.status_code == 200
    assert r.json()["quantity"] == 9
    assert api.get(f"/api/items/{item['id']}").json()["quantity"] == 9


def test_ac_4_delete_item(api, unique):
    """Deleting an item returns 204 and getting it afterwards returns 404"""
    item = create(api, unique)
    assert api.delete(f"/api/items/{item['id']}").status_code == 204
    assert api.get(f"/api/items/{item['id']}").status_code == 404


def test_ac_5_negative_quantity_rejected(api, unique):
    """A negative quantity or a missing name is rejected with 422"""
    r = api.post("/api/items", json={"name": unique("Bad"), "quantity": -1})
    assert r.status_code == 422


def test_ac_5_missing_name_rejected(api):
    """A negative quantity or a missing name is rejected with 422"""
    r = api.post("/api/items", json={"quantity": 2})
    assert r.status_code == 422


def test_duplicate_name_returns_409(api, unique):
    """The contract marks name as unique, so a duplicate returns 409"""
    item = create(api, unique)
    r = api.post("/api/items", json={"name": item["name"], "quantity": 1})
    assert r.status_code == 409
```

### FILE: tests/test_ui_smoke.py
```python
"""Browser test written from the contract's data-testid conventions."""

from playwright.sync_api import expect


def test_ac_6_add_item_through_form(page, unique):
    """A user can add an item through the form and see it in the list"""
    name = unique("Lamp")
    page.goto("/")
    page.get_by_test_id("items-input-name").fill(name)
    page.get_by_test_id("items-input-quantity").fill("7")
    page.get_by_test_id("items-submit").click()
    row = page.get_by_test_id("items-row").filter(has_text=name)
    expect(row).to_have_count(1)
    expect(row).to_contain_text("7")
```
'''

DATABASE = '''RATIONALE: Plain parameterized SQL per contract column; database errors propagate to the routes layer.

### FILE: backend/app/repository.py
```python
"""Data access for items. Every value goes through a %s placeholder."""

from .db import get_conn


def list_items() -> list[dict]:
    with get_conn() as conn:
        return conn.execute("SELECT * FROM items ORDER BY id DESC").fetchall()


def get_item(id: int) -> dict | None:
    with get_conn() as conn:
        return conn.execute("SELECT * FROM items WHERE id = %s", (id,)).fetchone()


def create_item(data: dict) -> dict:
    with get_conn() as conn:
        return conn.execute(
            "INSERT INTO items (name, quantity) VALUES (%s, %s) RETURNING *",
            (data["name"], data["quantity"]),
        ).fetchone()


def update_item(id: int, data: dict) -> dict | None:
    with get_conn() as conn:
        return conn.execute(
            "UPDATE items SET name = %s, quantity = %s WHERE id = %s RETURNING *",
            (data["name"], data["quantity"], id),
        ).fetchone()


def delete_item(id: int) -> bool:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM items WHERE id = %s", (id,))
        return cur.rowcount > 0
```

### FILE: backend/migrations/002_seed.sql
```sql
INSERT INTO items (name, quantity) VALUES ('Sample hammer', 4) ON CONFLICT DO NOTHING;
INSERT INTO items (name, quantity) VALUES ('Sample tape measure', 12) ON CONFLICT DO NOTHING;
```
'''

BACKEND = '''RATIONALE: Routes follow the OpenAPI paths and codes exactly against the generated schemas; unique and check violations map to 409 and 422.

### FILE: backend/app/routes.py
```python
import psycopg
from fastapi import APIRouter, HTTPException, Response

from . import repository
from .schemas import Item, ItemCreate

router = APIRouter()


@router.get("/api/items", response_model=list[Item])
def list_items():
    return repository.list_items()


@router.post("/api/items", response_model=Item, status_code=201)
def create_item(body: ItemCreate):
    try:
        return repository.create_item(body.model_dump())
    except psycopg.errors.UniqueViolation:
        raise HTTPException(409, "An item with this name already exists")
    except psycopg.errors.CheckViolation:
        raise HTTPException(422, "Invalid value")


@router.get("/api/items/{id}", response_model=Item)
def get_item(id: int):
    item = repository.get_item(id)
    if item is None:
        raise HTTPException(404, "Item not found")
    return item


@router.put("/api/items/{id}", response_model=Item)
def update_item(id: int, body: ItemCreate):
    try:
        item = repository.update_item(id, body.model_dump())
    except psycopg.errors.UniqueViolation:
        raise HTTPException(409, "An item with this name already exists")
    except psycopg.errors.CheckViolation:
        raise HTTPException(422, "Invalid value")
    if item is None:
        raise HTTPException(404, "Item not found")
    return item


@router.delete("/api/items/{id}", status_code=204)
def delete_item(id: int):
    if not repository.delete_item(id):
        raise HTTPException(404, "Item not found")
    return Response(status_code=204)
```
'''

FRONTEND = '''RATIONALE: One section with a form that switches between create and edit, and a table of items; every contract test id is present.

### FILE: frontend/src/App.tsx
```tsx
import { useEffect, useState, type FormEvent } from "react";
import { ApiError, itemsApi, type Item, type ItemInput } from "./api";

type FormState = { name: string; quantity: string };
const empty: FormState = { name: "", quantity: "" };

function explain(e: unknown): string {
  if (e instanceof ApiError) {
    if (e.status === 422) return "The input is invalid.";
    if (e.status === 409) return "An item with that name already exists.";
    if (e.status === 404) return "That item no longer exists.";
  }
  return "Something went wrong. Please try again.";
}

export default function App() {
  const [items, setItems] = useState<Item[]>([]);
  const [form, setForm] = useState<FormState>(empty);
  const [editing, setEditing] = useState<number | null>(null);
  const [error, setError] = useState("");

  async function load() {
    setItems(await itemsApi.list());
  }

  useEffect(() => {
    load().catch(() => setError("Could not load items."));
  }, []);

  async function onSubmit(ev: FormEvent) {
    ev.preventDefault();
    setError("");
    const body: ItemInput = { name: form.name, quantity: Number(form.quantity) };
    try {
      if (editing === null) await itemsApi.create(body);
      else await itemsApi.update(editing, body);
      setForm(empty);
      setEditing(null);
      await load();
    } catch (e) {
      setError(explain(e));
    }
  }

  function onEdit(item: Item) {
    setEditing(item.id);
    setForm({ name: item.name, quantity: String(item.quantity) });
  }

  async function onDelete(id: number) {
    setError("");
    try {
      await itemsApi.remove(id);
      await load();
    } catch (e) {
      setError(explain(e));
    }
  }

  return (
    <main>
      <h1>Inventory Tracker</h1>
      <section data-testid="items-section">
        <h2>Items</h2>
        <form data-testid="items-form" onSubmit={onSubmit}>
          <label>
            Name
            <input
              data-testid="items-input-name"
              value={form.name}
              onChange={(e) => setForm({ ...form, name: e.target.value })}
            />
          </label>
          <label>
            Quantity
            <input
              data-testid="items-input-quantity"
              type="number"
              value={form.quantity}
              onChange={(e) => setForm({ ...form, quantity: e.target.value })}
            />
          </label>
          <button type="submit" data-testid="items-submit">
            {editing === null ? "Add item" : "Save changes"}
          </button>
        </form>
        <div className="error" data-testid="items-error">
          {error}
        </div>
        <table data-testid="items-list">
          <thead>
            <tr>
              <th>ID</th>
              <th>Name</th>
              <th>Quantity</th>
              <th></th>
            </tr>
          </thead>
          <tbody>
            {items.map((item) => (
              <tr key={item.id} data-testid="items-row">
                <td data-testid="items-id">{item.id}</td>
                <td>{item.name}</td>
                <td>{item.quantity}</td>
                <td>
                  <button type="button" data-testid="items-edit" onClick={() => onEdit(item)}>
                    Edit
                  </button>{" "}
                  <button type="button" data-testid="items-delete" onClick={() => onDelete(item.id)}>
                    Delete
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </main>
  );
}
```
'''

# Repair answer for the planted bug: put back status_code=201 on create.
_ROUTES = BACKEND.split("### FILE: backend/app/routes.py\n```python\n", 1)[1].split("\n```", 1)[0]
REPAIR = (
    "RATIONALE: test_ac_1 and the create helper expect 201 but create_item returned 200; "
    "the contract says POST /api/items returns 201, so the route's status code is fixed.\n\n"
    "### FILE: backend/app/routes.py\n```python\n" + _ROUTES + "\n```\n"
)

# The Test writer answers in two calls, one file each.
_API_PART, _UI_PART = TEST_WRITER.split("### FILE: tests/test_ui_smoke.py", 1)
TEST_WRITER_API = _API_PART.rstrip() + "\n"
TEST_WRITER_UI = "RATIONALE: One browser test adds an item through the form and finds its row.\n\n### FILE: tests/test_ui_smoke.py" + _UI_PART

RESPONSES = {
    "architect": [ARCHITECT],
    "test_writer": [TEST_WRITER_API, TEST_WRITER_UI],
    "database_agent": [DATABASE],
    "backend_agent": [BACKEND],
    "frontend_agent": [FRONTEND],
    "repair_agent": [REPAIR],
}
