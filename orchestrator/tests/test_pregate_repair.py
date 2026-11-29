"""Pre-gate repair: a database or backend answer that a Python pre-gate check rejects goes to the repair model
(the fine-tuned Seed) first. Built on the batch 11-A pattern: update functions mixing %(name)s and %s."""

from svaga_contracts import RepairResponse, build_contract
from svaga_contracts.examples import INVENTORY_SPEC
from svaga_orch import agents, pregate_repair
from svaga_orch.emitter import Emitter
from svaga_orch.fixtures.inventory import RESPONSES
from svaga_orch.llm import ScriptedLLM
from svaga_orch.parsing import parse_files
from svaga_orch.pipeline import Deps, Options, run_pipeline
from svaga_orch.repair_client import InProcessRepairClient

GOOD = parse_files(RESPONSES["database_agent"][0])
REPO = GOOD["backend/app/repository.py"]
BROKEN_UPDATE = '''def update_item(id: int, data: dict) -> dict | None:
    with get_conn() as conn:
        return conn.execute(
            "UPDATE items SET name = %(name)s, quantity = %(quantity)s WHERE id = %s RETURNING *",
            (id,) + tuple(data.values()),
        ).fetchone()
'''


def _broken_answer() -> str:
    from svaga_orch import localize

    src, a, b = localize.function_source(REPO, "update_item")
    lines = REPO.splitlines()
    broken = "\n".join(lines[:a - 1] + BROKEN_UPDATE.rstrip().splitlines() + lines[b:]) + "\n"
    files = {**GOOD, "backend/app/repository.py": broken}
    return "RATIONALE: r.\n\n" + "\n\n".join(f"### FILE: {p}\n```\n{s.rstrip()}\n```" for p, s in files.items())


def _reason(answer):
    try:
        agents.check_repository(parse_files(answer)["backend/app/repository.py"])
    except Exception as e:  # noqa: BLE001
        return str(e)
    raise AssertionError("the broken answer should be rejected")


class FakeSeed:
    """Answers like the repair service: the asked unit, fixed (or not)."""

    model = "svaga-repair-seed"

    def __init__(self, fixed: bool = True):
        self.fixed = fixed
        self.requests = []

    def repair(self, req):
        self.requests.append(req)
        key = next(iter(req.files))
        body = REPO_UPDATE if self.fixed else req.files[key]
        return RepairResponse(changed_files=[key], files={key: body}, rationale="positional placeholders",
                              model=self.model)


from svaga_orch import localize as _loc  # noqa: E402

REPO_UPDATE = _loc.function_source(REPO, "update_item")[0]


def test_rejected_function_is_located_by_the_check_message():
    answer = _broken_answer()
    p = pregate_repair.plan(parse_files(answer), _reason(answer))
    assert list(p.files) == ["backend/app/repository.py (function update_item)"]
    assert "%(name)s" in p.files["backend/app/repository.py (function update_item)"]


def test_repair_request_looks_like_a_training_example():
    answer = _broken_answer()
    seed = FakeSeed()
    a = pregate_repair.attempt(seed, "database_agent", answer, _reason(answer), run_id="r", contract_sha256="c")
    req = seed.requests[0]
    assert req.language == "python" and req.failure.check == "pre_gate"
    assert req.failure.log_excerpt.startswith("Issue report:")
    assert list(req.files) == ["backend/app/repository.py (function update_item)"]
    assert a.text and "%(name)s" not in parse_files(a.text)["backend/app/repository.py"]
    assert parse_files(a.text)["backend/migrations/002_seed.sql"] == GOOD["backend/migrations/002_seed.sql"]


def test_fixed_answer_is_accepted_without_a_model_retry():
    contract = build_contract(INVENTORY_SPEC)
    llm = ScriptedLLM({"database_agent": [_broken_answer()]})  # only one answer: a retry would raise
    reports = []

    class Fixer:
        def __call__(self, agent, text, reason):
            return pregate_repair.attempt(FakeSeed(), agent, text, reason, run_id="r", contract_sha256="c")

        def report(self, record):
            reports.append(record)

    out = agents.database_agent(llm, contract, fixer=Fixer())
    assert llm.calls["database_agent"] == 1
    assert "%(name)s" not in out.files["backend/app/repository.py"]
    assert out.pre_gate_repairs[0]["fixed"] and reports[0]["units"] == ["backend/app/repository.py (function update_item)"]


def test_unfixed_answer_falls_back_to_the_agent_retry():
    contract = build_contract(INVENTORY_SPEC)
    llm = ScriptedLLM({"database_agent": [_broken_answer(), RESPONSES["database_agent"][0]]})

    class Fixer:
        def __call__(self, agent, text, reason):
            return pregate_repair.attempt(FakeSeed(fixed=False), agent, text, reason, run_id="r", contract_sha256="c")

    out = agents.database_agent(llm, contract, fixer=Fixer())
    assert llm.calls["database_agent"] == 2
    assert out.pre_gate_repairs == [{"reason": out.pre_gate_repairs[0]["reason"],
                                     "units": ["backend/app/repository.py (function update_item)"],
                                     "model": "svaga-repair-seed", "fixed": False,
                                     "error": "the repair returned the code unchanged",
                                     "answer": out.pre_gate_repairs[0]["answer"]}]


def test_pipeline_sends_the_rejection_to_the_repair_client_and_logs_it(tmp_path):
    from test_failure_judge import _Gate, _result

    responses = {k: list(v) for k, v in RESPONSES.items()}
    responses["database_agent"] = [_broken_answer()]
    llm = ScriptedLLM(responses)
    em = Emitter("pregate")
    seed = FakeSeed()
    deps = Deps(llm=llm, emitter=em, gate_runner=_Gate([_result()]), repair_client=seed,
                ui_repair_client=InProcessRepairClient(llm), options=Options())
    result = run_pipeline("Inventory tracker: items with name and quantity", tmp_path / "run", deps)
    assert result.status == "succeeded" and len(seed.requests) == 1
    done = [e for e in em.events if e.detail.get("pre_gate") and e.status == "succeeded"]
    assert done and done[0].model == "svaga-repair-seed" and "update_item" in done[0].message
    assert "%(name)s" not in (tmp_path / "run/app/backend/app/repository.py").read_text()


def test_off_switch_keeps_the_old_retry(tmp_path):
    from test_failure_judge import _Gate, _result

    responses = {k: list(v) for k, v in RESPONSES.items()}
    responses["database_agent"] = [_broken_answer(), RESPONSES["database_agent"][0]]
    llm = ScriptedLLM(responses)
    seed = FakeSeed()
    deps = Deps(llm=llm, emitter=Emitter("x"), gate_runner=_Gate([_result()]), repair_client=seed,
                ui_repair_client=InProcessRepairClient(llm), options=Options(pre_gate_repair=False))
    run_pipeline("Inventory tracker: items with name and quantity", tmp_path / "run", deps)
    assert not seed.requests and llm.calls["database_agent"] == 2


def test_works_through_the_real_repair_service_prompt_and_parser():
    """The same request and answer path as the Seed service (repair_service.core), with a scripted model."""
    answer = _broken_answer()
    key = "backend/app/repository.py (function update_item)"
    llm = ScriptedLLM({"repair_agent": [f"RATIONALE: use %s.\n\n### FILE: {key}\n```python\n{REPO_UPDATE}```\n"]})
    a = pregate_repair.attempt(InProcessRepairClient(llm), "database_agent", answer, _reason(answer),
                               run_id="r", contract_sha256="c")
    prompt = llm.prompts["repair_agent"][0]
    assert "## Failed check: pre_gate" in prompt and "Issue report:" in prompt and f"### {key}" in prompt
    assert a.error is None and "%(name)s" not in parse_files(a.text)["backend/app/repository.py"]


def test_batch_summary_counts_pre_gate_repairs(tmp_path):
    from test_failure_judge import _Gate, _result

    from svaga_orch.batch import build_summary, render_markdown, summarize_run

    responses = {k: list(v) for k, v in RESPONSES.items()}
    responses["database_agent"] = [_broken_answer()]
    llm = ScriptedLLM(responses)
    em = Emitter("pregate")
    deps = Deps(llm=llm, emitter=em, gate_runner=_Gate([_result()]), repair_client=FakeSeed(),
                ui_repair_client=InProcessRepairClient(llm), options=Options())
    result = run_pipeline("Inventory tracker: items with name and quantity", tmp_path / "run", deps)
    row = summarize_run({"id": "x", "request": "r"}, 1, result, em.events, 1.0)
    assert row["pre_gate_repairs"] == [{"fixed": True, "model": "svaga-repair-seed"}]
    assert row["failed_agent"] is None
    s = build_summary([row], [{"id": "x", "request": "r"}], 1)
    assert s["pre_gate_repairs"] == {"attempted": 1, "fixed": 1}
    assert "pre-gate (Python functions the checks rejected, repair model): 1 of 1" in render_markdown(s)


def test_routes_by_position_and_syntax_errors_are_located():
    routes = ("from fastapi import APIRouter\nrouter = APIRouter()\n\n\ndef get_items(id: int):\n"
              "    row = repository.get_item(id)\n    return {'id': row[0]}\n")
    reason = "routes.py indexes a row by position (`row[0]`). Repository rows are dicts."
    p = pregate_repair.plan({"backend/app/routes.py": routes}, reason)
    assert list(p.files) == ["backend/app/routes.py (function get_items)"]
    broken = "def a():\n    return 1\n\ndef b(:\n    pass\n"
    p = pregate_repair.plan({"backend/app/repository.py": broken},
                            "backend/app/repository.py is not valid Python: line 4: invalid syntax")
    assert list(p.files) == ["backend/app/repository.py (lines 1-5)"]
    assert pregate_repair.plan({"backend/app/repository.py": broken}, "seed.sql inserts into 'x'") is None


def test_replay_finds_recorded_rejections_and_scores_the_repair(tmp_path):
    import json

    from svaga_orch.pregate_repair import replay

    llm_dir = tmp_path / "batch/fsb-1/run-1/llm"
    llm_dir.mkdir(parents=True)
    (llm_dir / "004-database_agent.json").write_text(json.dumps({"answer": _broken_answer()}))
    (llm_dir / "005-database_agent.json").write_text(json.dumps({"answer": RESPONSES["database_agent"][0]}))
    s = replay([tmp_path / "batch"], FakeSeed(), tmp_path / "out", "seed")
    assert s == {"label": "seed", "cases": 1, "fixed": 1, "model": "svaga-repair-seed"}
    row = json.loads((tmp_path / "out/results.jsonl").read_text())
    assert row["units"] == ["backend/app/repository.py (function update_item)"] and row["answer"]


def test_each_rejected_function_is_its_own_request():
    two = _broken_answer().replace(
        "def create_item(", 'def helper(data):\n    return ("SELECT %(a)s WHERE id = %s", data)\n\n\ndef create_item(', 1)
    reason = _reason(two)
    seed = FakeSeed(fixed=False)
    pregate_repair.attempt(seed, "database_agent", two, reason, run_id="r", contract_sha256="c")
    assert [list(r.files) for r in seed.requests][:1] == [["backend/app/repository.py (function helper)"]] or \
        all(len(r.files) == 1 for r in seed.requests)
    assert all(len(r.files) == 1 for r in seed.requests) and len(seed.requests) >= 1
