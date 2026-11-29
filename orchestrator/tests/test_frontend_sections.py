"""Frontend refactor (after batch 9): one section module per entity under frontend/src/sections, imported by a
generated App.tsx. Repair and the localizer must treat those modules as the frontend code."""

from svaga_contracts import GateCheck, RepairResponse
from svaga_orch import localize
from svaga_orch.emitter import Emitter
from svaga_orch.fixtures.inventory import RESPONSES
from svaga_orch.gate import GateFailure, GateResult
from svaga_orch.llm import ScriptedLLM
from svaga_orch.pipeline import Deps, Options, run_pipeline
from svaga_orch.repair_client import InProcessRepairClient
from svaga_orch.workspace import AppWorkspace, is_typescript_repairable

SECTION = "frontend/src/sections/CustomersSection.tsx"
SRC = "\n".join(f"line {i}" for i in range(1, 61)) + "\n"
CHECKS = ("backend_build", "frontend_build", "migrate", "api_tests", "ui_smoke")


def test_section_modules_are_repairable_frontend_files(tmp_path):
    assert is_typescript_repairable("frontend/src/App.tsx")
    assert is_typescript_repairable(SECTION)
    assert not is_typescript_repairable("frontend/src/api.ts")
    assert not is_typescript_repairable("frontend/src/sections/../api.ts")
    assert not is_typescript_repairable("frontend/src/sections/x/Y.tsx")
    w = AppWorkspace(tmp_path)
    w.write("frontend/src/App.tsx", "app")
    assert w.typescript_files() == ["frontend/src/App.tsx"]
    w.write(SECTION, SRC)
    w.write("frontend/src/sections/PoliciesSection.tsx", SRC)
    assert w.typescript_files() == [SECTION, "frontend/src/sections/PoliciesSection.tsx"]


def test_compiler_errors_are_traced_to_the_section_file():
    log = ("#13 0.970 src/sections/CustomersSection.tsx(30,18): error TS2345: Argument of type 'Customer[]' is "
           "not assignable to parameter of type 'SetStateAction<never[]>'.\n")
    plan = localize.plan_typescript_files({"frontend/src/App.tsx": "import X from './sections/X';\n",
                                           SECTION: SRC, "frontend/src/sections/PoliciesSection.tsx": SRC},
                                          "frontend_build", [], log)
    assert list(plan.files) == [f"{SECTION} (lines 18-42)"]
    assert any("TS2345" in h for h in plan.hints)
    new = localize.apply_repair(lambda p: SRC, {f"{SECTION} (lines 18-42)": "fixed\n"}, list(plan.files))
    assert list(new) == [SECTION] and "fixed" in new[SECTION] and "line 17" in new[SECTION]


def test_browser_failure_goes_to_the_section_with_the_test_ids():
    customers = SRC + '<tr data-testid="customers-row">\n'
    policies = SRC + '<tr data-testid="policies-row">\n'
    failure = GateFailure("test_ui_smoke.py::test_ac_7",
                          'waiting for get_by_test_id("customers-row").filter(has_text="x")')
    plan = localize.plan_typescript_files({SECTION: customers, "frontend/src/sections/PoliciesSection.tsx": policies},
                                          "ui_smoke", [failure], "")
    assert [localize.target_path(k) for k in plan.files] == [SECTION]


def _ui_fail():
    checks = [GateCheck(name=c, passed=True) for c in CHECKS[:4]] + [GateCheck(name="ui_smoke", passed=False)]
    return GateResult(checks=checks, failures=[GateFailure(
        "tests/test_ui_smoke.py::test_ac_1", 'waiting for get_by_test_id("items-row").filter(has_text="x")')])


class _Gate:
    def __init__(self, results):
        self.results = list(results)

    def run(self, app_dir):
        return self.results.pop(0)


def test_answer_for_a_line_range_not_asked_is_a_failed_round_not_a_block(tmp_path):
    """Batch 9, fsb-000023: a TypeScript repair answered for lines 500-540 of App.tsx and the run was blocked as a
    protected-file violation. App.tsx is repairable: this is a wrong answer, and the next round may still fix it."""

    class WrongRange:
        model = "base"

        def repair(self, req):
            key = "frontend/src/App.tsx (lines 500-540)"
            return RepairResponse(changed_files=[key], files={key: "x"}, rationale="r", model="base")

    llm = ScriptedLLM(RESPONSES)
    em = Emitter("wrong-range")
    deps = Deps(llm=llm, emitter=em, gate_runner=_Gate([_ui_fail(), _ui_fail(), _ui_fail()]),
                repair_client=InProcessRepairClient(llm), ui_repair_client=WrongRange(), options=Options())
    result = run_pipeline("Inventory tracker: items with name and quantity", tmp_path / "run", deps)
    done = em.events[-1].message
    assert result.status == "blocked" and "protected" not in done and "after 2 repair rounds" in done
    assert sum(1 for e in em.events if e.agent == "repair_agent" and "not asked for" in e.message) == 2
