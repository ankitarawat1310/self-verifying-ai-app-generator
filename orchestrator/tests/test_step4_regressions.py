"""Regression tests from the first live-model run (qwen3-coder:30b, Nov 14). Each failure that reached the
gate in that run is now caught before the gate, or reaches the repair agent with the evidence it needs."""

import pytest

from svaga_contracts import AppSpec, GateCheck, build_contract
from svaga_contracts.examples import INVENTORY_SPEC
from svaga_orch import agents, localize
from svaga_orch.fixtures.inventory import RESPONSES
from svaga_orch.gate import GateFailure, GateResult, error_summary
from svaga_orch.llm import ScriptedLLM
from svaga_orch.parsing import ParseError
from svaga_orch.pipeline import failure_evidence
from svaga_orch.workspace import render_api_ts

CONTRACT = build_contract(INVENTORY_SPEC)
API_TS = render_api_ts(CONTRACT)

# From the live run: tests/test_api.py::test_ac_2_list_items asserted an exact count and failed with 8 == 2.
EXACT_LEN_TESTS = RESPONSES["test_writer"][0].replace(
    'ids = {i["id"] for i in r.json()}', 'assert len(r.json()) == 2\n    ids = {i["id"] for i in r.json()}'
)

# From the live run: update_item mixed %(name)s placeholders with a positional tuple and returned 500.
NAMED_PLACEHOLDERS = RESPONSES["database_agent"][0].replace(
    '"UPDATE items SET name = %s, quantity = %s WHERE id = %s RETURNING *"',
    '"UPDATE items SET name = %(name)s, quantity = %(quantity)s WHERE id = %s RETURNING *"',
)

# From the live run: App.tsx used ApiError without importing it (tsc error TS2304).
MISSING_IMPORT = RESPONSES["frontend_agent"][0].replace(
    'import { ApiError, itemsApi, type Item, type ItemInput } from "./api";',
    'import { itemsApi, type Item, type ItemInput } from "./api";',
)


def test_exact_list_length_assert_is_rejected_then_retried():
    llm = ScriptedLLM({"test_writer": [EXACT_LEN_TESTS, *RESPONSES["test_writer"]]})
    out = agents.test_writer(llm, CONTRACT)
    assert out.attempts == 2
    assert "seed rows" in llm.prompts["test_writer"][1]


def test_named_placeholders_are_rejected():
    with pytest.raises(ParseError, match="mix named"):
        agents.check_repository(NAMED_PLACEHOLDERS.split("```python\n", 1)[1])
    llm = ScriptedLLM({"database_agent": [NAMED_PLACEHOLDERS, RESPONSES["database_agent"][0]]})
    assert agents.database_agent(llm, CONTRACT).attempts == 2


def test_unimported_api_names_are_added_not_rejected():
    """The check still finds them; since batch 13-A the frontend agent adds the import instead of a retry."""
    src = MISSING_IMPORT.split("```tsx\n", 1)[1]
    with pytest.raises(ParseError, match="ApiError"):
        agents.check_api_imports(src, API_TS)
    agents.check_api_imports(RESPONSES["frontend_agent"][0].split("```tsx\n", 1)[1], API_TS)  # the good one passes
    llm = ScriptedLLM({"frontend_agent": [MISSING_IMPORT]})
    out = agents.frontend_agent(llm, CONTRACT, API_TS)
    assert out.attempts == 1 and "ApiError" in out.files["frontend/src/App.tsx"].split("\n", 3)[1]


def test_build_failure_message_shows_the_error_not_the_preamble():
    docker_log = "#6 [internal] load metadata\n" * 40 + (
        "#12 4.1 src/App.tsx(55,33): error TS2304: Cannot find name 'ApiError'.\n"
        "#12 ERROR: process \"/bin/sh -c npm run build\" did not complete successfully: exit code: 2\n"
    )
    summary = error_summary(docker_log)
    assert summary.startswith("#12 4.1 src/App.tsx(55,33): error TS2304")
    assert "load metadata" not in summary


def test_repair_sees_the_server_traceback_behind_a_500():
    result = GateResult(
        checks=[GateCheck(name="api_tests", passed=False, detail="3/6 passed")],
        failures=[GateFailure("tests/test_api.py::test_ac_3_update_item", "assert 500 == 200")],
        logs={"backend": "INFO: 172.18.0.5 PUT /api/items/7 500\nTraceback (most recent call last):\n"
                         "psycopg.ProgrammingError: query parameter missing: name\n"},
    )
    evidence = failure_evidence(result, "python")
    assert "assert 500 == 200" in evidence
    assert "query parameter missing: name" in evidence
    assert "query parameter missing" not in failure_evidence(result, "typescript")


# ---- second live run (Nov 14, runs/mvp2): the Test writer twice left out tests/test_ui_smoke.py ----

from svaga_orch.llm import LLMResult, RecordingLLM  # noqa: E402

BOTH_FILES = RESPONSES["test_writer"][0] + "\n" + RESPONSES["test_writer"][1].split("\n", 2)[2]


def test_test_writer_asks_for_one_file_per_call():
    llm = ScriptedLLM({"test_writer": list(RESPONSES["test_writer"])})
    out = agents.test_writer(llm, CONTRACT)
    assert set(out.files) == {"tests/test_api.py", "tests/test_ui_smoke.py"}
    assert llm.calls["test_writer"] == 2 and out.attempts == 1


def test_extra_file_in_one_call_is_rejected_then_retried():
    llm = ScriptedLLM({"test_writer": [BOTH_FILES, *RESPONSES["test_writer"]]})
    out = agents.test_writer(llm, CONTRACT)
    assert out.attempts == 2
    assert "not asked for" in llm.prompts["test_writer"][1]


class CutOffOnce:
    """First answer stops at the output limit, the second is complete."""

    def __init__(self, answers):
        self.answers = list(answers)
        self.prompts = []

    def chat(self, system, user, *, agent):
        self.prompts.append(user)
        text = self.answers.pop(0)
        cut = len(self.prompts) == 1
        return LLMResult(text=text[: len(text) // 2] if cut else text, model="m", tokens=1,
                         finish_reason="length" if cut else "stop")


def test_cut_off_answer_gets_a_shorter_answer_request():
    api = RESPONSES["test_writer"][0]
    llm = CutOffOnce([api, api, RESPONSES["test_writer"][1]])
    agents.test_writer(llm, CONTRACT)
    assert "cut off at the output limit" in llm.prompts[1]


def test_recording_llm_saves_every_call(tmp_path):
    llm = RecordingLLM(ScriptedLLM({"test_writer": list(RESPONSES["test_writer"])}), tmp_path / "llm")
    agents.test_writer(llm, CONTRACT)
    saved = sorted(p.name for p in (tmp_path / "llm").iterdir())
    assert saved == ["001-test_writer.json", "002-test_writer.json"]
    assert "tests/test_ui_smoke.py" in (tmp_path / "llm" / "002-test_writer.json").read_text()


# ---- third live run (Nov 14, runs/mvp3): routes read dict rows by position, KeyError: 0 on every route ----

from repair_service.core import parse_response  # noqa: E402
from svaga_contracts import FailureEvidence, RepairRequest  # noqa: E402
from svaga_orch.emitter import Emitter  # noqa: E402
from svaga_orch.pipeline import Deps, Options, run_pipeline  # noqa: E402
from svaga_orch.repair_client import InProcessRepairClient  # noqa: E402

POSITIONAL_ROUTES = RESPONSES["backend_agent"][0].replace(
    "        return repository.create_item(body.model_dump())",
    "        item = repository.create_item(body.model_dump())\n"
    "        return Item(id=item[0], name=item[1], quantity=item[2], created_at=item[3])",
)


def test_positional_row_access_is_rejected_then_retried():
    src = POSITIONAL_ROUTES.split("### FILE: backend/app/routes.py\n```python\n", 1)[1]
    with pytest.raises(ParseError, match="dicts keyed by column"):
        agents.check_routes(src)
    agents.check_routes(RESPONSES["backend_agent"][0].split("### FILE: backend/app/routes.py\n```python\n", 1)[1])
    llm = ScriptedLLM({"backend_agent": [POSITIONAL_ROUTES, RESPONSES["backend_agent"][0]]})
    repo = RESPONSES["database_agent"][0].split("```python\n", 1)[1].split("\n```", 1)[0]
    assert agents.backend_agent(llm, CONTRACT, repo).attempts == 2


class _FailOnce:
    def __init__(self):
        self.calls = 0

    def run(self, app_dir):
        self.calls += 1
        if self.calls == 1:
            return GateResult(checks=[GateCheck(name="api_tests", passed=False, detail="1/6")],
                              failures=[GateFailure("t::a", "assert 500 == 201")], logs={"backend": "KeyError: 0"})
        return GateResult(checks=[GateCheck(name=c, passed=True) for c in ("backend_build", "api_tests")])


def test_python_repair_sees_db_py_read_only(tmp_path):
    llm = ScriptedLLM(RESPONSES)
    deps = Deps(llm=llm, emitter=Emitter("r"), gate_runner=_FailOnce(), repair_client=InProcessRepairClient(llm),
                options=Options())
    assert run_pipeline("Inventory tracker app", tmp_path / "run", deps).status == "succeeded"
    prompt = llm.prompts["repair_agent"][0]
    ro = prompt.split("## Read-only context", 1)[1]
    assert "### backend/app/db.py" in ro and "dict_row" in ro


def test_repair_rationale_falls_back_to_prose():
    req = RepairRequest(run_id="r", contract_sha256="c", snapshot_hash="s", language="python",
                        permitted_paths=["a.py"], files={"a.py": "x"},
                        failure=FailureEvidence(check="api_tests"), remaining_budget=0)
    text = ("The routes read rows by position, but rows are dicts. So every route raises KeyError. "
            "Return the dicts directly. Extra sentence.\n\n### FILE: a.py\n```python\ny\n```\n")
    resp = parse_response(text, req, "m", 1)
    assert resp.rationale.startswith("The routes read rows by position") and "Extra sentence" not in resp.rationale


# ---- fourth live run (Nov 15, runs/mvp4): API passed after repair; the browser tests had test bugs ----

MVP4_UI_TESTS = '''
from playwright.sync_api import expect

def test_ac_6_add(page, unique):
    item_name = unique("Test Item")
    page.get_by_test_id("items-input-name").fill(item_name)
    expect(page.get_by_test_id("items-row").get_by_text(item_name)).to_be_visible()

def test_ac_7_duplicate(page, unique):
    page.get_by_test_id("items-input-name").fill(unique("Duplicate Item"))
    page.get_by_test_id("items-submit").click()
    page.get_by_test_id("items-input-name").fill("Duplicate Item")

def test_ac_8_edit(page, unique):
    expect(page.get_by_test_id("items-row").get_by_text("15")).to_be_visible()
'''

MVP4_INPUT = '''
            <input
              data-testid="items-input-quantity"
              type="number"
              min="0"
              value={quantity}
              required
            />
'''


def test_row_literal_search_is_rejected_but_variables_are_fine():
    with pytest.raises(ParseError, match="searches every row for a literal"):
        agents.check_ui_tests(MVP4_UI_TESTS)
    agents.check_ui_tests(MVP4_UI_TESTS.split("def test_ac_7")[0])  # AC-6 alone uses a variable: accepted


def test_retyped_unique_value_is_rejected():
    only_dup = "from playwright.sync_api import expect\n" + "def test_ac_7" + MVP4_UI_TESTS.split("def test_ac_7")[1].split("def test_ac_8")[0]
    with pytest.raises(ParseError, match="retypes \"Duplicate Item\""):
        agents.check_ui_tests(only_dup)


def test_html_validation_attributes_are_rejected():
    with pytest.raises(ParseError, match="HTML validation attribute"):
        agents.check_no_html_validation(MVP4_INPUT)
    agents.check_no_html_validation('<input data-testid="items-input-name" value={name} />')
    assert "no HTML validation" in " ".join(CONTRACT.ui["items"]["rules"])


def test_rationale_fallback_skips_numbered_lists():
    req = RepairRequest(run_id="r", contract_sha256="c", snapshot_hash="s", language="typescript",
                        permitted_paths=["a.tsx"], files={"a.tsx": "x"},
                        failure=FailureEvidence(check="ui_smoke"), remaining_budget=0)
    text = ("Looking at the failing tests, I can see the issue. In App.tsx: 1. The rows lack the row test id. "
            "2. The error element is missing.\n\n### FILE: a.tsx\n```tsx\ny\n```\n")
    resp = parse_response(text, req, "m", 1)
    assert "rows lack the row test id" in resp.rationale


# ---- fifth live run (Nov 15, runs/mvp5, passed): the test-id check accepted items-row-${item.id} ----

def test_test_id_suffix_is_rejected_then_retried():
    good = RESPONSES["frontend_agent"][0]
    suffixed = good.replace('data-testid="items-row"', "data-testid={`items-row-${item.id}`}")
    assert suffixed != good
    llm = ScriptedLLM({"frontend_agent": [suffixed, good]})
    out = agents.frontend_agent(llm, CONTRACT, API_TS)
    assert out.attempts == 2 and "never add a suffix" in llm.prompts["frontend_agent"][1]
    assert out.rejections and "items-row" in out.rejections[0]


# ---- batch-1 (Nov 15, 5 FullStack-Bench apps x 3): 1 of 15 passed ----

from pathlib import Path  # noqa: E402

from svaga_orch.workspace import PYTHON_REPAIRABLE, render_schemas_py  # noqa: E402

POLICY_SPEC = AppSpec.model_validate({
    "app_name": "Insurance", "summary": "Policies with dates and premiums.",
    "entities": [{"name": "Policy", "plural": "policies", "fields": [
        {"name": "policy_number", "type": "string", "unique": True},
        {"name": "start_date", "type": "date"},
        {"name": "premium_amount", "type": "number", "minimum": 0},
        {"name": "market_cap", "type": "number"},
        {"name": "active", "type": "boolean"},
        {"name": "notes", "type": "text", "required": False}]}],
    "acceptance": [{"id": "AC-1", "kind": "api", "description": "Create returns 201 with the policy"}],
})


def test_generated_schemas_accept_db_dates_and_reject_wrong_types():
    """fsb-000025/000003: model-written schemas typed dates as str (500 on every create) and numbers as Decimal."""
    import datetime

    from pydantic import ValidationError

    ns: dict = {}
    exec(render_schemas_py(build_contract(POLICY_SPEC)), ns)
    row = {"id": 1, "created_at": datetime.datetime(2024, 1, 1), "policy_number": "P-1",
           "start_date": datetime.date(2023, 1, 1), "premium_amount": 100000.0, "market_cap": 2.5e12,
           "active": True, "notes": None}
    out = ns["Policy"].model_validate(row).model_dump(mode="json")
    assert out["start_date"] == "2023-01-01" and out["premium_amount"] == 100000.0
    create = ns["PolicyCreate"]
    create.model_validate({"policy_number": "P", "start_date": "2024-01-31", "premium_amount": 5,
                           "market_cap": 1, "active": False})
    for bad in ({"premium_amount": "5"}, {"active": "yes"}, {"start_date": "31/01/2024"}, {"premium_amount": -1}):
        with pytest.raises(ValidationError):
            create.model_validate({"policy_number": "P", "start_date": "2024-01-31", "premium_amount": 5,
                                   "market_cap": 1, "active": False, **bad})


def test_numbers_are_double_precision():
    """fsb-000001: NUMERIC(12,2) overflowed on a market cap in the seed data."""
    assert "market_cap DOUBLE PRECISION NOT NULL" in build_contract(POLICY_SPEC).ddl


def test_backend_agent_writes_routes_only_against_generated_schemas():
    old_style = RESPONSES["backend_agent"][0].replace(
        "### FILE: backend/app/routes.py",
        "### FILE: backend/app/schemas.py\n```python\nclass Item: pass\n```\n\n### FILE: backend/app/routes.py")
    llm = ScriptedLLM({"backend_agent": [old_style, RESPONSES["backend_agent"][0]]})
    repo = RESPONSES["database_agent"][0].split("```python\n", 1)[1].split("\n```", 1)[0]
    out = agents.backend_agent(llm, CONTRACT, repo)
    assert out.attempts == 2 and set(out.files) == {"backend/app/routes.py"}
    assert "class ItemCreate(BaseModel)" in llm.prompts["backend_agent"][0]


def test_seed_with_on_conflict_per_row_is_rejected():
    """fsb-000025 run 3: ON CONFLICT DO NOTHING after every row broke the migration in all three gates."""
    spec = AppSpec.model_validate({
        "app_name": "Insurance", "summary": "Customers.", "entities": [{"name": "Customer", "plural": "customers",
        "fields": [{"name": n, "type": "string"} for n in ("first_name", "last_name", "email", "phone", "address")]}],
        "acceptance": [{"id": "AC-1", "kind": "api", "description": "Create returns 201"}]})
    bad = (Path(__file__).parent / "data" / "batch1_fsb000025_seed.sql").read_text()
    with pytest.raises(ParseError, match="not valid SQL"):
        agents.check_seed(bad, build_contract(spec))
    agents.check_seed(RESPONSES["database_agent"][0].split("```sql\n", 1)[1].split("\n```", 1)[0], CONTRACT)


def test_seed_is_repairable_and_schemas_are_not():
    assert "backend/migrations/002_seed.sql" in PYTHON_REPAIRABLE
    assert "backend/app/schemas.py" not in PYTHON_REPAIRABLE


def test_css_assertions_are_rejected():
    """fsb-000022: a UI test asserted a row's background colour."""
    with pytest.raises(ParseError, match="CSS"):
        agents.check_ui_tests('def test_x(page):\n    expect(row).to_have_css("background-color", "rgb(255, 182, 193)")\n')


# ---- batch-2 (Nov 15, same 5 apps x 3): 0 of 15 passed ----
# Colour requests became ui acceptance rules the test writer could not test; retries repeated the same mistake.

def test_styling_acceptance_rules_are_rejected_and_colours_go_to_theme():
    spec = INVENTORY_SPEC.model_dump(mode="json")
    bad = {**spec, "acceptance": [*spec["acceptance"],
                                  {"id": "AC-99", "kind": "ui", "description": "The UI uses a whitesmoke background"}]}
    with pytest.raises(ValueError, match="theme"):
        AppSpec.model_validate(bad)
    themed = AppSpec.model_validate({**spec, "theme": {"background": "whitesmoke", "primary": "#008B8B", "text": "null"}})
    assert themed.theme.background == "whitesmoke" and themed.theme.text is None
    with pytest.raises(ValueError, match="CSS colour"):
        AppSpec.model_validate({**spec, "theme": {"background": "url(evil)"}})


def test_retry_carries_the_previous_answer_and_accepts_edit_blocks():
    good = RESPONSES["frontend_agent"][0]
    src = good.split("```tsx\n", 1)[1].split("\n```", 1)[0]
    line = next(x for x in src.splitlines() if 'data-testid="items-row"' in x)
    bad_line = line.replace('data-testid="items-row"', "data-testid={`items-row-${item.id}`}")
    broken = good.replace(line, bad_line)
    assert broken != good
    edit = (f"RATIONALE: exact test id.\n\n### EDIT: frontend/src/App.tsx\n<<<<<<< SEARCH\n"
            f"{bad_line}\n=======\n{line}\n>>>>>>> REPLACE\n")
    llm = ScriptedLLM({"frontend_agent": [broken, edit]})
    out = agents.frontend_agent(llm, CONTRACT, API_TS)
    assert out.attempts == 2
    retry_prompt = llm.prompts["frontend_agent"][1]
    assert "## Your previous answer" in retry_prompt and "<<<<<<< SEARCH" in retry_prompt
    assert out.files["frontend/src/App.tsx"].strip() == src.strip()


def test_edit_block_that_does_not_match_is_a_rejection():
    good = RESPONSES["frontend_agent"][0]
    suffixed = good.replace('data-testid="items-row"', "data-testid={`items-row-${item.id}`}")
    bad_edit = "### EDIT: frontend/src/App.tsx\n<<<<<<< SEARCH\nnot in the file\n=======\nx\n>>>>>>> REPLACE\n"
    llm = ScriptedLLM({"frontend_agent": [suffixed, bad_edit, good]})
    out = agents.frontend_agent(llm, CONTRACT, API_TS)
    assert out.attempts == 3 and "appears 0 times" in out.rejections[1]


def test_failed_agent_reports_its_rejections_to_the_batch_summary(tmp_path):
    from svaga_orch.batch import summarize_run

    good = RESPONSES["frontend_agent"][0]
    suffixed = good.replace('data-testid="items-row"', "data-testid={`items-row-${item.id}`}")
    responses = {**RESPONSES, "frontend_agent": [suffixed, suffixed, suffixed]}
    em = Emitter("run-x")
    res = run_pipeline("inventory", tmp_path / "run", Deps(llm=ScriptedLLM(responses), emitter=em, gate_runner=None,
                                                         repair_client=None, options=Options()))
    assert res.status == "failed"
    row = summarize_run({"id": "r"}, 1, res, em.events, 1.0)
    assert row["failed_agent"] == "frontend_agent"
    assert row["pre_gate_rejections"].count("frontend: missing exact test id") == 3


# ---- batch-3 (Nov 16, same 5 apps x 3): 0 of 15; 13 runs failed in the Frontend agent ----
# The model's edit blocks had a placeholder path, code fences and several SEARCH pairs under one header; the
# parser applied only the first pair or none. Checks also reported one problem at a time.

def _edit_answer(*pairs, header="### EDIT: <path>", fences=True):
    out = [header]
    for search, replace in pairs:
        out += ["```tsx"] if fences else []
        out += ["<<<<<<< SEARCH", search, "=======", replace, ">>>>>>> REPLACE"]
        out += ["```"] if fences else []
    return "\n".join(out)


def test_edit_parser_tolerates_what_the_model_actually_wrote():
    good = RESPONSES["frontend_agent"][0]
    broken = good.replace('data-testid="items-row"', "data-testid={`items-row-${item.id}`}").replace(
        'data-testid="items-form"', 'data-testid="items-form-x"')
    edit = _edit_answer(("data-testid={`items-row-${item.id}`}", 'data-testid="items-row"'),
                        ('data-testid="items-form-x"', 'data-testid="items-form"'))
    llm = ScriptedLLM({"frontend_agent": [broken, edit]})
    out = agents.frontend_agent(llm, CONTRACT, API_TS)
    assert out.attempts == 2
    assert "### EDIT: frontend/src/App.tsx" in llm.prompts["frontend_agent"][1]  # real path in the example


def test_incomplete_edit_block_is_reported():
    with pytest.raises(agents.ParseError, match="incomplete"):
        agents.parse_edit_blocks("### EDIT: x\n<<<<<<< SEARCH\nwhole file cut off here")
    assert agents.parse_edit_blocks("### FILE: a.py\n```python\nx = 1\n```") == []


def test_edit_search_tolerates_trailing_spaces():
    assert agents._replace_once("a = 1   \nb = 2\n", "a = 1\nb = 2", "a = 3\nb = 4", "f") == "a = 3\nb = 4\n"


def test_frontend_reports_every_problem_at_once():
    good = RESPONSES["frontend_agent"][0]
    src = good.split("```tsx\n", 1)[1].split("\n```", 1)[0]
    input_line = next(line for line in src.splitlines() if "<input" in line)
    both = good.replace('data-testid="items-row"', "data-testid={`items-row-${item.id}`}").replace(
        input_line, input_line.replace("<input", "<input required", 1))
    with pytest.raises(agents.AgentError) as e:
        agents.frontend_agent(ScriptedLLM({"frontend_agent": [both] * 3}), CONTRACT, API_TS)
    first = e.value.output.rejections[0]
    assert first.startswith("Fix all of these:") and "data-testid" in first and "HTML validation" in first
    from svaga_orch.batch import label_rejection, split_problems

    labels = [label_rejection(p) for p in split_problems(first)]
    assert labels == ["frontend: missing exact test id", "frontend: HTML validation attribute"]


def test_unique_call_inside_an_assertion_is_rejected():
    bad = ('def test_ac_1(api, unique):\n    r = api.post("/api/c", json={"name": unique("Company")})\n'
           '    assert r.json()["name"] == unique("Company")\n')
    with pytest.raises(agents.ParseError, match="line 3"):
        agents.check_tests({"tests/test_api.py": bad})
    ok = ('def test_ac_1(api, unique):\n    name = unique("Company")\n    a = unique("Company")\n'
          '    r = api.post("/api/c", json={"name": name})\n    assert r.json()["name"] == name\n')
    agents.check_tests({"tests/test_api.py": ok})
    with pytest.raises(agents.ParseError):
        agents.check_unique_in_assertions('expect(page.get_by_text("x")).to_have_text(unique("W"))\n', "t.py")


# ---- batch-4 (Nov 17, same 5 apps x 3): 0 of 15, but 11 reached the gate ----

def test_optional_fields_must_not_reach_inputs_as_null():
    spec = INVENTORY_SPEC.model_dump(mode="json")
    spec["entities"][0]["fields"].append({"name": "notes", "type": "string", "required": False})
    spec["entities"][0]["fields"].append({"name": "active", "type": "boolean", "required": False})
    contract = build_contract(AppSpec.model_validate(spec))
    bad = '<input value={form.notes} />\n<input type="checkbox" checked={form.active} />'
    with pytest.raises(agents.ParseError, match="line 1.*line 2"):
        agents.check_nullable_inputs(bad, contract)
    agents.check_nullable_inputs("<input value={form.notes ?? ''} />\n<input checked={form.active ?? false} />", contract)


def test_named_placeholders_allowed_unless_mixed():
    agents.check_repository('def f(c, d):\n    c.execute("UPDATE t SET name = %(name)s WHERE id = %(id)s", d)\n')
    agents.check_repository('def f(c):\n    c.execute("UPDATE t SET name = %s WHERE id = %s", ("a", 1))\n')
    with pytest.raises(agents.ParseError, match="mix named"):
        agents.check_repository('def f(c, d):\n    c.execute("UPDATE t SET name = %(name)s WHERE id = %s", d)\n')


def test_tests_may_not_expect_status_codes_the_contract_never_returns():
    bad = ('def test_ac_8(api, unique):\n    c = api.post("/api/items", json={}).json()\n'
           '    r = api.delete(f"/api/items/{c[\'id\']}")\n    assert r.status_code == 409\n')
    with pytest.raises(agents.ParseError, match="expects status 409"):
        agents.check_tests({"tests/test_api.py": bad}, CONTRACT)
    ok = bad.replace("409", "204")
    agents.check_tests({"tests/test_api.py": ok}, CONTRACT)
    with pytest.raises(agents.ParseError, match="select_option"):
        agents.check_ui_tests('def test_x(page):\n    page.get_by_test_id("a").select_option("1")\n')


def test_rules_about_negative_values_need_a_minimum():
    spec = INVENTORY_SPEC.model_dump(mode="json")
    spec["entities"][0]["fields"][1]["minimum"] = None
    with pytest.raises(ValueError, match="minimum"):
        AppSpec.model_validate(spec)


# ---- batch-5 (Nov 17): 8 runs failed in the Database agent on mixed placeholders ----

def test_database_retry_with_whole_functions_under_an_edit_heading():
    mixed = RESPONSES["database_agent"][0].replace(
        '"UPDATE items SET name = %s, quantity = %s WHERE id = %s RETURNING *"',
        '"UPDATE items SET name = %(name)s, quantity = %(quantity)s WHERE id = %s RETURNING *"')
    src = mixed.split("```python\n", 1)[1].split("\n```", 1)[0]
    fn = next(f for f in ("update_item",) if f"def {f}" in src)
    fixed = localize.function_source(src, fn)[0].replace("%(name)s", "%s").replace("%(quantity)s", "%s")
    edit = f"### EDIT: backend/app/repository.py\n```python\n{fixed}```\n"
    out = agents.database_agent(ScriptedLLM({"database_agent": [mixed, edit]}), CONTRACT)
    assert out.attempts == 2 and "%(" not in out.files["backend/app/repository.py"]
    assert "lines [" in out.rejections[0]


def test_frontend_select_and_css_locators_are_rejected():
    with pytest.raises(agents.ParseError, match="CSS selectors"):
        agents.check_ui_tests('def test_x(page):\n    expect(page.locator(".pagination-controls")).to_be_visible()\n')
    good = RESPONSES["frontend_agent"][0]
    with_select = good.replace("<input", "<select", 1)
    with pytest.raises(agents.AgentError) as e:
        agents.frontend_agent(ScriptedLLM({"frontend_agent": [with_select] * 3}), CONTRACT, API_TS)
    assert "<select>" in e.value.output.rejections[0]


# ---- batch 6 --------------------------------------------------------------------------------------

def test_retyping_a_unique_value_in_the_same_test_is_rejected():
    import pytest

    from svaga_orch.agents import check_retyped_unique
    from svaga_orch.parsing import ParseError

    bad = ('def test_list(api, unique):\n    data = {"report_name": unique("Report1")}\n'
           '    api.post("/api/reports", json=data)\n    names = [r["report_name"] for r in api.get("/api/reports").json()]\n'
           '    assert "Report1" in names\n')
    with pytest.raises(ParseError, match="retypes \"Report1\""):
        check_retyped_unique(bad, "tests/test_api.py")
    ok = ('def test_a(api, unique):\n    email = unique("email")\n    data = {"email": email}\n'
          '    assert api.post("/api/c", json=data).json()["email"] == email\n\n\n'
          'def test_b(api):\n    assert api.post("/api/c", json={"first_name": "Jane"}).status_code == 201\n'
          'def test_c(api, unique):\n    n = unique("Jane")\n    assert n\n')
    check_retyped_unique(ok, "tests/test_api.py")  # keys, subscripts and other tests are fine


def test_runtime_unique_mismatch_is_a_test_defect():
    from svaga_orch import triage
    from svaga_orch.gate import GateFailure

    msg = "AssertionError: assert 'Report1' in ['Report2-a941ad6e', 'Report1-2e874a1f', 'Q4 Earnings Report']"
    assert "unique()" in triage.test_defect_reason(GateFailure("t::x", msg))
    assert triage.test_defect_reason(GateFailure("t::x", "assert 'open' == 'in progress'")) is None


def test_replay_routes_like_the_pipeline():
    from svaga_contracts import FailureEvidence, RepairRequest
    from svaga_orch.experiments import routes_to_base

    def req(lang, keys):
        return RepairRequest(run_id="r", contract_sha256="c", snapshot_hash="s", language=lang, permitted_paths=keys,
                             files={k: "x" for k in keys}, context_files={},
                             failure=FailureEvidence(check="api_tests", failing_tests=[], log_excerpt=""), remaining_budget=1)

    assert not routes_to_base(req("python", ["backend/app/routes.py (function create_items)"]))
    assert routes_to_base(req("python", ["backend/app/routes.py"]))  # whole-file fallback: base model
    assert routes_to_base(req("typescript", ["frontend/src/App.tsx (lines 1-20)"]))


def _two_entity_contract():
    from svaga_contracts import AppSpec, build_contract
    from svaga_contracts.examples import INVENTORY_SPEC

    data = INVENTORY_SPEC.model_dump(mode="json")
    second = {**data["entities"][0], "name": "Supplier", "plural": "suppliers"}
    data["entities"] = [data["entities"][0], second]
    return build_contract(AppSpec.model_validate(data))


def _section_answer(contract, plural, extra="", path=None, typed=True):
    from svaga_orch.agents import section_name, section_path

    conv = contract.ui[plural]
    ids = [conv["section"], conv["form"], conv["submit"], conv["list"], conv["row"], conv["error"], *conv["inputs"].values(), conv["id"]]
    body = "\n".join(f'      <div data-testid="{i}" />' for i in ids)
    state = "useState<Item[]>([])" if typed else "useState([])"
    return (f"RATIONALE: ok.\n\n### FILE: {path or section_path(plural)}\n```tsx\n"
            f'import {{ useState }} from "react";\nimport type {{ Item }} from "../api";\n{extra}'
            f"export default function {section_name(plural)}() {{\n  const [rows, setRows] = {state};\n"
            f"  void setRows;\n  const first: Item | undefined = rows[0];\n"
            f"  return (\n    <section>\n{{first ? first.name : null}}\n{body}\n    </section>\n  );\n}}\n```\n")


def test_multi_entity_frontend_is_written_one_module_per_entity():
    from svaga_orch.agents import frontend_agent
    from svaga_orch.llm import ScriptedLLM
    from svaga_orch.workspace import render_api_ts

    c = _two_entity_contract()
    llm = ScriptedLLM({"frontend_agent": [_section_answer(c, p) for p in ("items", "suppliers")]})
    out = frontend_agent(llm, c, render_api_ts(c))
    assert llm.calls["frontend_agent"] == 2
    assert set(out.files) == {"frontend/src/App.tsx", "frontend/src/sections/ItemsSection.tsx",
                              "frontend/src/sections/SuppliersSection.tsx"}
    app = out.files["frontend/src/App.tsx"]
    assert 'import ItemsSection from "./sections/ItemsSection";' in app
    assert 'import SuppliersSection from "./sections/SuppliersSection";' in app
    assert app.index("<ItemsSection />") < app.index("<SuppliersSection />")
    assert 'from "../api"' in out.files["frontend/src/sections/ItemsSection.tsx"]


def test_section_may_have_top_level_imports_types_and_helpers():
    from svaga_orch.agents import frontend_agent
    from svaga_orch.llm import ScriptedLLM
    from svaga_orch.workspace import render_api_ts

    c = _two_entity_contract()
    extra = "type FormState = { name: string };\nconst emptyForm: FormState = { name: '' };\nvoid emptyForm;\n\n"
    llm = ScriptedLLM({"frontend_agent": [_section_answer(c, "items", extra=extra), _section_answer(c, "suppliers")]})
    out = frontend_agent(llm, c, render_api_ts(c))
    assert llm.calls["frontend_agent"] == 2 and not out.rejections


def test_section_written_under_app_tsx_is_accepted_as_the_section():
    from svaga_orch.agents import frontend_agent
    from svaga_orch.llm import ScriptedLLM
    from svaga_orch.workspace import render_api_ts

    c = _two_entity_contract()
    llm = ScriptedLLM({"frontend_agent": [_section_answer(c, "items", path="frontend/src/App.tsx"),
                                          _section_answer(c, "suppliers")]})
    out = frontend_agent(llm, c, render_api_ts(c))
    assert "export default function ItemsSection" in out.files["frontend/src/sections/ItemsSection.tsx"]
    assert "export default function App" in out.files["frontend/src/App.tsx"]


def test_untyped_state_list_is_sent_back_before_the_gate():
    """Batch 9 (local 30B): `useState([])` is never[]; setting customers into it failed to compile in 3 runs."""
    import shutil
    from pathlib import Path

    import pytest

    from svaga_orch.agents import frontend_agent
    from svaga_orch.llm import ScriptedLLM
    from svaga_orch.workspace import render_api_ts

    web = Path(__file__).resolve().parents[2] / "platform/web/node_modules/typescript/bin/tsc"
    if not web.is_file() or not shutil.which("node"):
        pytest.skip("needs the platform/web TypeScript toolchain")
    c = _two_entity_contract()
    llm = ScriptedLLM({"frontend_agent": [_section_answer(c, "items", typed=False), _section_answer(c, "items"),
                                          _section_answer(c, "suppliers")]})
    out = frontend_agent(llm, c, render_api_ts(c))
    assert llm.calls["frontend_agent"] == 3
    assert "TypeScript compilation failed" in out.rejections[0]
    assert "sections/ItemsSection.tsx" in out.rejections[0]
