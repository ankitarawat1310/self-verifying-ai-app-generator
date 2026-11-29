"""Generated schemas and SQL exercised against disposable PostgreSQL, without an LLM."""
import datetime

import psycopg
import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from svaga_contracts import AppSpec, build_contract
from svaga_orch.workspace import render_schemas_py


def contract():
    return build_contract(AppSpec.model_validate({
        "app_name": "Checkout register", "summary": "Equipment checkout and customer records",
        "entities": [
            {"name": "Customer", "plural": "customers", "fields": [{"name": "name", "type": "string"}]},
            {"name": "Checkout", "plural": "checkouts", "fields": [
                {"name": "equipment_name", "type": "string"},
                {"name": "checkout_date", "type": "date"},
                {"name": "returned", "type": "boolean"},
                {"name": "return_date", "type": "date", "required": False},
                {"name": "notes", "type": "text", "required": False},
                {"name": "quantity", "type": "integer", "minimum": 0}]}],
        "acceptance": [{"id": "AC-1", "kind": "api", "description": "Create and list records"}]}))


def test_multiple_entities_have_independent_routes_and_tables(database_url):
    c = contract()
    assert set(c.openapi['paths']) == {'/api/customers', '/api/customers/{id}', '/api/checkouts', '/api/checkouts/{id}'}
    with psycopg.connect(database_url, autocommit=True) as db:
        db.execute(c.ddl)
        db.execute("INSERT INTO customers(name) VALUES ('Demo customer')")
        assert db.execute('SELECT count(*) FROM customers').fetchone()[0] == 1
        assert db.execute('SELECT count(*) FROM checkouts').fetchone()[0] == 0
        # This is independent multi-entity support, NOT a claim of relationship support.
        assert db.execute("SELECT count(*) FROM information_schema.table_constraints WHERE constraint_type='FOREIGN KEY' AND table_schema='public'").fetchone()[0] == 0


def test_dates_optional_values_and_boolean_roundtrip(database_url):
    c = contract()
    ns = {}
    exec(render_schemas_py(c), ns)
    model = ns['CheckoutCreate']
    body = dict(equipment_name='Laptop', checkout_date='2026-11-21', returned=False, quantity=1)
    validated = model(**body)
    assert validated.notes is None and validated.return_date is None
    schema = c.openapi['components']['schemas']['CheckoutCreate']
    Draft202012Validator(schema).validate(validated.model_dump(mode='json'))
    with psycopg.connect(database_url, autocommit=True) as db:
        db.execute(c.ddl)
        row = db.execute('INSERT INTO checkouts(equipment_name, checkout_date, returned, quantity) VALUES (%s,%s,%s,%s) RETURNING id,checkout_date,returned,return_date,notes',
                         (validated.equipment_name, validated.checkout_date, validated.returned, validated.quantity)).fetchone()
        assert row[1:] == (datetime.date(2026,11,21), False, None, None)
        db.execute("UPDATE checkouts SET returned=true, return_date=%s, notes=%s WHERE id=%s", ('2026-11-22','Returned safely',row[0]))
        assert db.execute('SELECT returned,return_date,notes FROM checkouts WHERE id=%s',(row[0],)).fetchone() == (True,datetime.date(2026,11,22),'Returned safely')
    for patch in ({'checkout_date':'2026-02-30'}, {'returned':'false'}, {'return_date':'yesterday'}, {'equipment_name':' \t\n'}, {'quantity':2147483648}):
        with pytest.raises(ValidationError):
            model(**{**body,**patch})


@pytest.mark.parametrize('name', ['', '   ', '\t\r\n'])
def test_database_rejects_blank_required_text(database_url, name):
    with psycopg.connect(database_url, autocommit=True) as db:
        db.execute(contract().ddl)
        with pytest.raises(psycopg.errors.CheckViolation):
            db.execute('INSERT INTO customers(name) VALUES (%s)',(name,))


def test_numeric_maximum_enforced_by_database_on_insert_and_update(database_url):
    spec=contract().spec.model_copy(deep=True)
    quantity=next(f for f in spec.entities[1].fields if f.name=='quantity')
    quantity.minimum,quantity.maximum=1,3
    c=build_contract(spec)
    with psycopg.connect(database_url,autocommit=True) as db:
        db.execute(c.ddl)
        for value in (1,3):
            db.execute("INSERT INTO checkouts(equipment_name,checkout_date,returned,quantity) VALUES ('Device','2026-11-22',false,%s)",(value,))
        for value in (0,4):
            with pytest.raises(psycopg.errors.CheckViolation):
                db.execute("INSERT INTO checkouts(equipment_name,checkout_date,returned,quantity) VALUES ('Bad','2026-11-22',false,%s)",(value,))
            with pytest.raises(psycopg.errors.CheckViolation):
                db.execute('UPDATE checkouts SET quantity=%s',(value,))
        assert db.execute('SELECT quantity FROM checkouts ORDER BY quantity').fetchall()==[(1,),(3,)]
