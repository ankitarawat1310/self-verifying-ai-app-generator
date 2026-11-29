"""Batch 8 fixes: links between tables are enforced by the database (a missing linked row returns 422), and
generated API tests may not assert list order, which only the fixed contract test checks."""

import pytest

from svaga_contracts import AppSpec, build_contract, link_fields
from svaga_orch.agents import (
    check_conflicts_need_unique,
    check_contract_routes,
    check_no_order_assertions,
    check_retyped_unique,
    check_seed,
    check_tests,
    check_unique_in_assertions,
)
from svaga_orch.parsing import ParseError
from svaga_orch.workspace import render_contract_test

SPEC = AppSpec.model_validate({
    "app_name": "Finance", "summary": "Companies and their financial records",
    "entities": [
        {"name": "FinancialRecord", "plural": "financial_records", "fields": [
            {"name": "company_id", "type": "integer", "minimum": 1},
            {"name": "revenue", "type": "number", "minimum": 0}]},
        {"name": "Company", "plural": "companies", "fields": [{"name": "name", "type": "string", "unique": True}]},
    ],
    "acceptance": [
        {"id": "AC-1", "kind": "api", "description": "Listing companies returns newest first"},
        {"id": "AC-2", "kind": "ui", "description": "A user can add a company through the form"}],
    "theme": None})


def test_link_fields_found_by_name():
    assert link_fields(SPEC) == {("financial_records", "company_id"): "companies"}


def test_ddl_adds_foreign_key_after_all_tables():
    ddl = build_contract(SPEC).ddl
    fk = ("ALTER TABLE financial_records ADD CONSTRAINT financial_records_company_id_fkey FOREIGN KEY (company_id) "
          "REFERENCES companies(id) ON DELETE CASCADE;")
    assert fk in ddl
    assert ddl.index(fk) > ddl.index("CREATE TABLE IF NOT EXISTS companies")


def test_unlinked_and_self_named_fields_are_not_links():
    spec = AppSpec.model_validate({**SPEC.model_dump(), "entities": [
        {"name": "Company", "plural": "companies", "fields": [
            {"name": "company_id", "type": "integer"},  # its own name: not a link
            {"name": "tax_id", "type": "integer"},  # no Tax entity
            {"name": "name", "type": "string"}]}]})
    assert link_fields(spec) == {}
    assert "FOREIGN KEY" not in build_contract(spec).ddl


def test_contract_test_creates_linked_rows():
    src = render_contract_test(build_contract(SPEC))
    assert '{"financial_records": {"company_id": "companies"}}' in src
    assert "_body(plural)" not in src
    compile(src, "test_contract.py", "exec")


def test_seed_link_must_point_at_an_earlier_row():
    contract = build_contract(SPEC)
    check_seed("INSERT INTO companies (name) VALUES ('A'), ('B');\n"
               "INSERT INTO financial_records (company_id, revenue) VALUES (2, 1.5);", contract)
    with pytest.raises(ParseError, match="companies has only 0 rows"):
        check_seed("INSERT INTO financial_records (company_id, revenue) VALUES (1, 1.5);\n"
                   "INSERT INTO companies (name) VALUES ('A');", contract)
    with pytest.raises(ParseError, match="company_id=3"):
        check_seed("INSERT INTO companies (name) VALUES ('A'), ('B');\n"
                   "INSERT INTO financial_records (company_id, revenue) VALUES (3, 1.5);", contract)


BATCH8_ORDER_TEST = '''
def test_ac_2_list_companies(api, unique):
    name1 = unique("Company")
    name2 = unique("Company")
    api.post("/api/companies", json={"name": name1})
    api.post("/api/companies", json={"name": name2})
    company_names = [c["name"] for c in api.get("/api/companies").json()]
    name1_index = company_names.index(name1)
    name2_index = company_names.index(name2)
    assert name1_index < name2_index
'''


@pytest.mark.parametrize("src", [
    BATCH8_ORDER_TEST,
    "def test_a(api):\n    names = ['b', 'a']\n    assert names.index('a') > names.index('b')\n",
    "def test_a(api):\n    ids = [r['id'] for r in api.get('/api/items').json()]\n    assert ids == sorted(ids, reverse=True)\n",
])
def test_order_assertions_rejected(src):
    with pytest.raises(ParseError, match="asserts list order"):
        check_no_order_assertions(src, "tests/test_api.py")
    with pytest.raises(ParseError, match="asserts list order"):
        check_tests({"tests/test_api.py": src})


def test_membership_and_positions_without_comparison_allowed():
    check_no_order_assertions(
        "def test_a(api):\n    names = ['a', 'b']\n    assert 'a' in names\n    i = names.index('a')\n"
        "    assert names[i] == 'a'\n", "tests/test_api.py")


def test_unique_in_request_body_inside_assert_allowed():
    check_unique_in_assertions(
        'def test_a(api, unique):\n    assert api.post("/api/policies", json={"customer_id": 999999, '
        '"policy_number": unique("POL")}).status_code == 422\n', "tests/test_api.py")


@pytest.mark.parametrize("src", [
    'def test_a(api, unique):\n    assert api.get("/api/x/1").json()["name"] == unique("X")\n',
    'def test_a(page, unique):\n    expect(page.get_by_test_id("r")).to_contain_text(unique("X"))\n',
])
def test_compared_unique_still_rejected(src):
    with pytest.raises(ParseError, match="calls unique"):
        check_unique_in_assertions(src, "tests/test_api.py")


CONTRACT = build_contract(SPEC)


@pytest.mark.parametrize("line", [
    'api.get("/api/companies/report")',
    'api.get("/api/consolidated_reports")',
    'api.post("/api/companies/1")',
])
def test_routes_outside_contract_rejected(line):
    with pytest.raises(ParseError, match="is not a contract route"):
        check_contract_routes(f"def test_a(api):\n    r = {line}\n", CONTRACT)


def test_contract_routes_allowed():
    check_contract_routes(
        'def test_a(api):\n    c = api.post("/api/companies", json={}).json()\n'
        '    api.get(f"/api/companies/{c[\'id\']}")\n    api.get("/api/companies/987654321")\n'
        '    api.delete(f"/api/financial_records/{c[\'id\']}")\n    api.get("/openapi.json")\n', CONTRACT)


def test_valid_body_expecting_422_rejected():
    src = ('def test_a(api, unique):\n    r = api.post("/api/companies", json={"name": "not-an-email"})\n'
           '    assert r.status_code == 422\n')
    with pytest.raises(ParseError, match="body the contract accepts"):
        check_tests({"tests/test_api.py": src}, CONTRACT)


def test_missing_link_and_bad_values_may_expect_422():
    check_tests({"tests/test_api.py":
        'def test_a(api, unique):\n'
        '    assert api.post("/api/financial_records", json={"company_id": 999999, "revenue": 1.0}).status_code == 422\n'
        '    r = api.post("/api/financial_records", json={"company_id": 1, "revenue": -1.0})\n'
        '    assert r.status_code == 422\n'
        '    assert api.post("/api/companies", json={"name": ""}).status_code == 422\n'}, CONTRACT)


def test_format_rule_rejected_by_contract():
    data = SPEC.model_dump()
    data["acceptance"][0] = {"id": "AC-1", "kind": "api",
                             "description": "Creating a company with an invalid email format returns 422"}
    with pytest.raises(Exception, match="format validation"):
        AppSpec.model_validate(data)


def test_plain_prefix_inside_to_contain_text_allowed():
    check_retyped_unique('def test_a(page, unique):\n    t = unique("Quarterly Report")\n'
                         '    expect(row).to_contain_text("Quarterly Report")\n', "tests/test_ui_smoke.py")
    with pytest.raises(ParseError, match="retypes"):
        check_retyped_unique('def test_a(page, unique):\n    t = unique("Q")\n'
                             '    expect(page.get_by_test_id("r").filter(has_text="Q")).to_be_visible()\n',
                             "tests/test_ui_smoke.py")


def test_409_from_entity_without_unique_field_rejected():
    # financial_records has no unique field; companies does (name)
    with pytest.raises(ParseError, match="has no unique field"):
        check_conflicts_need_unique(
            'def test_a(api):\n    r = api.post("/api/financial_records", json={})\n    assert r.status_code == 409\n',
            CONTRACT)
    check_conflicts_need_unique(
        'def test_a(api):\n    r = api.post("/api/companies", json={})\n    assert r.status_code == 409\n', CONTRACT)


def test_duplicate_rule_on_non_unique_field_rejected_by_contract():
    data = SPEC.model_dump()
    data["acceptance"][0] = {"id": "AC-1", "kind": "api",
                             "description": "Creating a financial record with a duplicate revenue returns 409"}
    with pytest.raises(Exception, match="is not unique"):
        AppSpec.model_validate(data)
    data["acceptance"][0]["description"] = "Creating a company with a duplicate name returns 409"
    AppSpec.model_validate(data)
