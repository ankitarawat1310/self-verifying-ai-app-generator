"""The SVAGA pipeline as a LangGraph state machine.

architect -> test_writer -> db_builder -> backend_builder -> frontend_builder -> gate
gate --pass--> [critic, optional Tier 2, findings only] --> package
gate --fail--> triage --app defect, budget left--> repair -> gate
                      --test defect, first time--> test_fix (the test writer corrects the test) -> gate
                      --infrastructure / flaky / test defect again / protected edit / no budget--> blocked

Every node emits events (started, then succeeded / failed / blocked) for the Thinking panel.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from svaga_contracts import Contract, FailureEvidence, RepairRequest, build_contract

from . import agents, critic, localize, snapshots
from . import triage as triage_mod
from .emitter import Emitter
from .gate import GateResult
from .llm import LLM
from .packager import package
from .repair_client import RepairClient, RepairError
from .repair_feedback import retry_unchanged
from .workspace import (
    PROTECTED_FILES,
    PYTHON_REPAIRABLE,
    AppWorkspace,
    is_typescript_repairable,
    render_api_ts,
)


@dataclass
class Options:
    max_repair_rounds: int = 2
    max_test_fixes: int = 1  # a test the gate shows is wrong goes back to the test writer once, then blocks
    plant_bug: bool = False  # demo only: break routes.py so the repair loop has something to fix
    snapshots: bool = True  # freeze every failing app for the repair experiment
    critic: bool = False  # Tier 2: optional LLM review after the gate passes; findings only, never blocks
    # Before repairing a failing generated test (api_tests, ui_smoke), ask an LLM whether the test or the app is
    # wrong. A wrong test goes to the test writer (within max_test_fixes); the contract's own tests are never judged.
    failure_judge: bool = True
    # A database or backend answer rejected by a Python pre-gate check (mixed SQL placeholders, rows indexed by
    # position, syntax) goes to the repair agent (the fine-tuned model) before the writing agent retries.
    pre_gate_repair: bool = True


@dataclass
class Deps:
    llm: LLM
    emitter: Emitter
    gate_runner: object  # has .run(app_dir) -> GateResult
    repair_client: RepairClient  # Python repairs: the fine-tuned model behind the repair API (week 3)
    options: Options = field(default_factory=Options)
    ui_repair_client: RepairClient | None = None  # TypeScript repairs: the base model (SWE-smith-py has no TS)


class State(TypedDict, total=False):
    request: str
    run_dir: str
    contract: Contract
    gate: GateResult
    repair_round: int
    triage: dict
    status: str
    error: str
    bundle_path: str
    build_hash: str
    protected: dict
    protected_violations: list
    failed_tests: list
    critic_findings: list
    repair_history: list
    test_fixes: int


@dataclass
class PipelineResult:
    run_id: str
    status: str  # succeeded | blocked | failed
    run_dir: Path
    bundle_path: Path | None = None
    build_hash: str | None = None
    contract_sha256: str | None = None
    repair_rounds: int = 0
    error: str | None = None


def _sha(files: dict[str, str]) -> str:
    h = hashlib.sha256()
    for k in sorted(files):
        h.update(k.encode() + b"\0" + files[k].encode() + b"\0")
    return h.hexdigest()


def _diff(old: str, new: str, path: str, limit: int = 4000) -> str:
    d = "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True), f"a/{path}", f"b/{path}"))
    return d[:limit]


def failure_evidence(result: GateResult, language: str, limit: int = 7000) -> str:
    """What the repair agent sees: failing tests (or the build errors) and, for Python, the server log.

    A test that gets a 500 only shows `assert 500 == 200`; the traceback that explains it is in the
    backend's own log, so it is appended for Python failures.
    """
    failed = result.first_failed
    if result.failures:
        parts = ["\n\n".join(f"{f.nodeid}\n{f.message}" for f in result.failures)]
    else:
        parts = [failed.detail if failed else ""]
    browser = result.logs.get("browser", "")
    if browser and language == "typescript":
        parts.append("--- browser state at failure (URL, console errors, data-testid values on the page, HTML) ---\n"
                     + browser[-(limit // 2):])
    server = result.logs.get("backend", "")
    if server and language == "python":
        budget = max(1000, limit - sum(len(p) for p in parts) - 60)
        parts.append("--- backend server log (last lines) ---\n" + server[-budget:])
    return "\n\n".join(parts)[-limit:]


def repair_log(result: GateResult, language: str, plan, contract: Contract, log: str) -> str:
    """The evidence text of a repair request (also used by the mutation experiment, so both send the same)."""
    log = log[-7000:]  # the end of the evidence (tracebacks, server log) matters most
    if language == "python" and result.failures:
        # Same opening as the training examples ("Issue report:"), then the raw evidence.
        report = localize.issue_report(result.failures, contract)
        if report:  # keep the report whole; trim the raw output instead (the excerpt is capped at 7000)
            log = report + "\n\nTest output:\n" + log[-(6900 - len(report)):]
    if plan.hints:
        hints = "\n\nHints for these errors:\n" + "\n".join(f"- {h}" for h in plan.hints)
        log = log[-(7000 - len(hints)):] + hints
    return log


def _python_files(text: str) -> dict[str, str]:
    from .parsing import parse_files

    try:
        return {k: v for k, v in parse_files(text).items() if k.endswith(".py")}
    except Exception:  # noqa: BLE001
        return {}


# Generated test files the failure judge may send back to the test writer. The contract check is never judged.
JUDGED_TESTS = {"api_tests": "tests/test_api.py", "ui_smoke": "tests/test_ui_smoke.py"}


def build_graph(deps: Deps):
    em = deps.emitter
    llm = deps.llm

    def ws(state: State) -> AppWorkspace:
        return AppWorkspace(Path(state["run_dir"]) / "app")

    def run_agent(stage: str, agent: str, start_msg: str, fn, done_msg) -> agents.AgentOutput:
        em.emit(stage, agent, "started", start_msg)
        try:
            out = fn()
        except agents.AgentError as e:
            failed = e.output
            em.emit(stage, agent, "failed", str(e)[:500],
                    model=failed.model if failed else None, tokens=failed.tokens if failed else None,
                    attempt=failed.attempts if failed else None,
                    detail={"attempts": failed.attempts, "rejections": failed.rejections} if failed else {})
            raise
        em.emit(
            stage, agent, "succeeded", done_msg(out),
            model=out.model, tokens=out.tokens, rationale=out.rationale, attempt=out.attempts,
            artifact_hash=_sha(out.files) if out.files else None,
            detail={"files": sorted(out.files), "attempts": out.attempts, "rejections": out.rejections},
        )
        return out

    # ---- generation ---------------------------------------------------------------------------
    def architect(state: State) -> State:
        out = run_agent(
            "architect", "architect", "Turning the request into an app contract",
            lambda: agents.architect(llm, state["request"]),
            lambda o: (f"Contract ready: {len(o.spec.entities)} entit{'y' if len(o.spec.entities) == 1 else 'ies'}, "
                       f"{len(o.spec.acceptance)} acceptance rules"),
        )
        contract = build_contract(out.spec)
        em.contract_sha256 = contract.sha256
        w = ws(state)
        w.init_from_template(contract)
        em.emit(
            "architect", "architect", "progress", "Contract frozen: OpenAPI and SQL compiled from the spec",
            artifact_hash=contract.sha256,
            detail={"spec": contract.spec.model_dump(mode="json"), "routes": sorted(contract.openapi["paths"])},
        )
        return {"contract": contract}

    def test_writer(state: State) -> State:
        out = run_agent(
            "test_writer", "test_writer", "Writing tests from the contract (no code exists yet)",
            lambda: agents.test_writer(llm, state["contract"]),
            lambda o: f"Wrote {sum(s.count('def test_') for s in o.files.values())} tests in {len(o.files)} files",
        )
        ws(state).write_many(out.files)
        return {}

    class PreGateFixer:
        """Called by an agent when a Python pre-gate check rejects its answer; reports every attempt as events under
        the builder's stage, with detail.pre_gate set. A repair that does not pass is a progress event, not a
        failure: the agent's own retry follows and decides the run."""

        def __init__(self, state: State, stage: str):
            self.state = state
            self.stage = stage

        def __call__(self, agent: str, text: str, reason: str):
            if not deps.options.pre_gate_repair or deps.repair_client is None:
                return None
            from . import pregate_repair

            if not pregate_repair.locate(_python_files(text), reason):
                return None
            em.emit(self.stage, "repair_agent", "started",
                    f"Pre-gate check rejected the {agent} answer; sending the function to the repair model first",
                    model=getattr(deps.repair_client, "model", None),
                    detail={"pre_gate": True, "agent": agent, "reason": reason[:400]})
            return pregate_repair.attempt(deps.repair_client, agent, text, reason, run_id=em.run_id,
                                          contract_sha256=self.state["contract"].sha256)

        def report(self, record: dict) -> None:
            units = ", ".join(record["units"]) or "no unit"
            detail = {"pre_gate": True, **record}
            if record["fixed"]:
                em.emit(self.stage, "repair_agent", "succeeded",
                        f"Repaired {units} before the gate; the answer now passes the pre-gate checks",
                        model=record["model"], detail=detail)
            else:
                em.emit(self.stage, "repair_agent", "progress",
                        f"Pre-gate repair of {units} did not pass the checks ({record['error']}); the agent retries"[:400],
                        model=record["model"], detail=detail)

    def db_builder(state: State) -> State:
        out = run_agent(
            "db_builder", "database_agent", "Writing the data-access layer and seed data",
            lambda: agents.database_agent(llm, state["contract"], fixer=PreGateFixer(state, "db_builder")),
            lambda o: "Wrote repository.py and seed migration",
        )
        ws(state).write_many(out.files)
        return {}

    def backend_builder(state: State) -> State:
        w = ws(state)
        out = run_agent(
            "backend_builder", "backend_agent", "Writing FastAPI routes and schemas against the contract",
            lambda: agents.backend_agent(llm, state["contract"], w.read("backend/app/repository.py"),
                                         w.read("backend/app/schemas.py"), fixer=PreGateFixer(state, "backend_builder")),
            lambda o: "Wrote routes.py against the generated schemas",
        )
        w.write_many(out.files)
        if deps.options.plant_bug:
            src = w.read("backend/app/routes.py")
            from .demo import plant_status_bug
            planted = plant_status_bug(src)
            if planted is not None:
                w.write("backend/app/routes.py", planted)
                em.emit("backend_builder", "system", "progress",
                        "Demo: planted a bug (create returns 200 instead of 201) to exercise repair",
                        detail={"planted": "status_code=201 -> 200 in backend/app/routes.py"})
            else:
                em.emit("backend_builder", "system", "progress", "Demo: no supported POST HTTP 201 expression found; no bug planted, repair demo not exercised")
        return {}

    def frontend_builder(state: State) -> State:
        w = ws(state)
        out = run_agent(
            "frontend_builder", "frontend_agent", "Writing the React UI against the generated API client",
            lambda: agents.frontend_agent(llm, state["contract"], render_api_ts(state["contract"])),
            lambda o: "Wrote " + ", ".join(p.removeprefix("frontend/src/") for p in sorted(o.files)),
        )
        w.write_many(out.files)
        protected = w.file_hashes(PROTECTED_FILES)
        (Path(state["run_dir"]) / "protected.json").write_text(json.dumps(protected, indent=2), encoding="utf-8")
        em.emit("frontend_builder", "verifier", "progress",
                f"Protected {len(protected)} files (contract, tests, template) by hash before the first gate",
                detail={"protected_files": sorted(protected)})
        return {"protected": protected}

    # ---- verification -------------------------------------------------------------------------
    def gate(state: State) -> State:
        attempt = state.get("repair_round", 0) + 1
        w = ws(state)
        build_hash = w.build_hash()
        protected = state.get("protected") or {}
        now = w.file_hashes(list(protected))
        violations = sorted(p for p, h in protected.items() if now.get(p) != h)
        if violations:
            em.emit("gate", "verifier", "blocked", f"Protected files changed since they were frozen: {violations}",
                    attempt=attempt, artifact_hash=build_hash, detail={"protected_violations": violations})
            return {"gate": GateResult(infra_error=None), "build_hash": build_hash, "protected_violations": violations}
        em.emit("gate", "verifier", "started",
                "Running the gate: build, migrate, contract conformance, API tests, browser test",
                attempt=attempt, artifact_hash=build_hash)
        result = deps.gate_runner.run(w.root)
        status = "succeeded" if result.passed else "failed"
        if result.infra_error:
            msg = f"Gate could not run: {result.infra_error[:300]}"
        elif result.passed:
            msg = "All mandatory checks passed: " + ", ".join(f"{c.name} ({c.detail or 'ok'})" for c in result.checks)
        else:
            bad = result.first_failed
            msg = f"Check failed: {bad.name} ({bad.detail[:200]})"
        detail = result.summary()
        run_dir = Path(state["run_dir"])
        if deps.options.snapshots:
            if attempt > 1:
                snapshots.record_outcome(run_dir, attempt - 1, result)
            if not result.passed and not result.infra_error:
                snap = snapshots.capture_failure(run_dir, attempt, w, result, run_id=em.run_id,
                                                 contract_sha256=state["contract"].sha256)
                detail["snapshot"] = snap.relative_to(run_dir).as_posix()
        em.emit("gate", "verifier", status, msg, attempt=attempt, artifact_hash=build_hash, detail=detail)
        seen = list(dict.fromkeys([*state.get("failed_tests", []), *(f.nodeid for f in result.failures)]))
        return {"gate": result, "build_hash": build_hash, "failed_tests": seen}

    def route_after_gate(state: State) -> str:
        if state.get("protected_violations"):
            return "triage"
        if state["gate"].passed:
            return "critic" if deps.options.critic else "package"
        return "triage"

    def critic_node(state: State) -> State:
        w = ws(state)
        em.emit("critic", "critic", "started", "Tier 2: reviewing the passing code against the acceptance rules")
        try:
            review = critic.review(llm, state["contract"], {p: w.read(p) for p in dict.fromkeys([*critic.REVIEWED, *w.typescript_files()]) if w.exists(p)})
        except Exception as e:  # the critic is optional: a failure is reported and the release goes on
            em.emit("critic", "critic", "failed", f"Critic could not run: {str(e)[:200]}. Release continues.")
            return {"critic_findings": []}
        em.emit("critic", "critic", "succeeded",
                f"{len(review.findings)} advisory finding(s); they never override the mandatory checks",
                model=review.model, tokens=review.tokens, rationale=review.rationale,
                detail={"findings": review.findings})
        return {"critic_findings": review.findings}

    def triage(state: State) -> State:
        result: GateResult = state["gate"]
        rounds = state.get("repair_round", 0)
        workspace = ws(state)
        t = triage_mod.classify(result, state.get("protected_violations"), contract=state["contract"],
                               api_test_source=workspace.read("tests/test_api.py") if workspace.exists("tests/test_api.py") else "",
                               ui_test_source=workspace.read("tests/test_ui_smoke.py") if workspace.exists("tests/test_ui_smoke.py") else "")
        judged = JUDGED_TESTS.get(t.get("check", ""))
        if (t["class"] == "app_defect" and judged and deps.options.failure_judge
                and state.get("test_fixes", 0) < deps.options.max_test_fixes and workspace.exists(judged)):
            failing = [f for f in result.failures if f.nodeid in set(t.get("tests") or [])] or result.failures
            em.emit("triage", "failure_judge", "started",
                    f"Judging whether the {t['check']} failure is in the test or the app ({len(failing)} test(s))")
            v = agents.failure_judge(llm, state["contract"], judged, workspace.read(judged), failing)
            em.emit("triage", "failure_judge", "succeeded",
                    f"Verdict: the {'test' if v.fault == 'test' else 'app'} is wrong. {v.reason}"[:400],
                    model=v.model, tokens=v.tokens, rationale=v.reason,
                    detail={"verdict": v.fault, "tests": [f.nodeid for f in failing]})
            if v.fault == "test":
                t = {"class": "test_defect", "check": t["check"], "tests": [f.nodeid for f in failing],
                     "reason": f"failure judge: {v.reason}", "judged": True}
        if t["class"] == "test_defect" and state.get("test_fixes", 0) < deps.options.max_test_fixes:
            t["decision"] = "test_fix"
            msg = f"Test defect, not an app defect: sending the test back to the test writer. {t.get('reason', '')}"
        elif t["class"] != "app_defect":
            t["decision"] = "block"
            msg = f"Not an app defect ({t['class']}): release blocked, no repair attempted. {t.get('reason', '')}"
        elif rounds >= deps.options.max_repair_rounds:
            t["decision"] = "block"
            t["reason"] = f"failure in {t['check']} still unresolved after {rounds} repair rounds"
            msg = f"Repair budget used ({rounds}/{deps.options.max_repair_rounds} rounds): release blocked"
        else:
            t["decision"] = "repair"
            msg = f"App defect in {t['check']} ({t['language']}): sending to repair, round {rounds + 1} of {deps.options.max_repair_rounds}"
        em.emit("triage", "verifier", "progress", msg.strip(), detail=t)
        return {"triage": t}

    def route_after_repair(state: State) -> str:
        return "blocked" if state["triage"].get("decision") == "block" else "gate"

    def route_after_triage(state: State) -> str:
        return {"repair": "repair", "test_fix": "test_fix"}.get(state["triage"]["decision"], "blocked")

    def test_fix(state: State) -> State:
        """The test writer corrects tests the gate showed are wrong. The corrected files are frozen again (new
        hashes), so repairs still cannot touch them; the diff is in the event for anyone to review."""
        w = ws(state)
        result: GateResult = state["gate"]
        t = state["triage"]
        used = state.get("test_fixes", 0) + 1
        by_file: dict[str, list] = {}
        for f in result.failures:
            by_file.setdefault("tests/" + f.nodeid.split("::")[0].split("/")[-1], []).append(f)
        protected = dict(state.get("protected") or {})
        changed: dict[str, str] = {}
        for path, fails in by_file.items():
            if not w.exists(path):
                continue
            em.emit("test_writer", "test_writer", "started", f"Correcting {len(fails)} test(s) in {path}: {t.get('reason', '')}"[:400])
            errors = "\n\n".join(f"{f.nodeid}\n{f.message}" for f in fails)
            try:
                out = agents.fix_tests(llm, state["contract"], path, w.read(path), [f.nodeid for f in fails],
                                       t.get("reason", "test defect"), errors)
            except Exception as e:  # AgentError, or the model call itself failed: block with the reason
                em.emit("test_writer", "test_writer", "failed", f"Could not correct the test: {str(e)[:300]}")
                return {"test_fixes": used, "triage": {**t, "decision": "block",
                                                       "reason": f"{t.get('reason', 'test defect')}; the test writer could not correct it"}}
            diff = _diff(w.read(path), out.files[path], path)
            w.write_many(out.files)
            changed[path] = diff
            em.emit("test_writer", "test_writer", "succeeded", f"Corrected the failing tests in {path}; re-running the gate",
                    model=out.model, tokens=out.tokens, rationale=out.rationale, attempt=out.attempts,
                    detail={"diff": diff, "tests": [f.nodeid for f in fails]})
        protected.update(w.file_hashes(list(changed)))
        (Path(state["run_dir"]) / "protected.json").write_text(json.dumps(protected, indent=2), encoding="utf-8")
        if not changed:
            return {"test_fixes": used, "triage": {**t, "decision": "block"}}
        return {"test_fixes": used, "protected": protected}

    def route_after_test_fix(state: State) -> str:
        return "blocked" if state["triage"].get("decision") == "block" else "gate"

    def plan_repair(state: State, t: dict, result: GateResult, log: str) -> localize.RepairPlan:
        """Localized units (one function, or windows around errors) when possible; whole files otherwise."""
        w = ws(state)
        history = state.get("repair_history", [])
        tried_localized = any(h["check"] == t["check"] and h["mode"] in ("function", "window") for h in history)
        plan = None
        if t["language"] == "python" and t["check"] not in ("migrate", "backend_build") and not tried_localized:
            sources = {p: w.read(p) for p in localize.PY_REPAIRABLE if w.exists(p)}
            plan = localize.plan_python(sources, result.failures, result.logs.get("backend", "") + "\n" + log)
        elif t["language"] == "typescript" and w.typescript_files() and not tried_localized:
            build_log = "\n".join(result.logs.get(k, "") for k in ("frontend_build",)) + "\n" + log
            plan = localize.plan_typescript_files({p: w.read(p) for p in w.typescript_files()}, t["check"],
                                                  result.failures, build_log)
        if plan is not None:
            if t["language"] == "python" and w.exists("backend/app/schemas.py"):
                plan.context["backend/app/schemas.py"] = w.read("backend/app/schemas.py")
            return plan
        # Whole files, with only the context this language needs (the full contract and every test file do not
        # fit a 16K-token context together with a 25K-character App.tsx).
        permitted = list(PYTHON_REPAIRABLE) if t["language"] == "python" else w.typescript_files()
        files = {p: w.read(p) for p in permitted if w.exists(p)}
        context = {"contract (spec)": localize.compact_contract(state["contract"], ui=t["language"] == "typescript")}
        refs = (("backend/app/db.py", "backend/app/main.py", "tests/test_api.py") if t["language"] == "python"
                else ("tests/test_ui_smoke.py",))
        for ref in refs:
            if w.exists(ref):
                context[ref] = w.read(ref)
        why = "no single function located" if t["language"] == "python" and not tried_localized else (
            "a localized repair of this check already failed" if tried_localized else "no error lines to localize")
        return localize.RepairPlan("file", files, context, f"whole files: {why}")

    def repair(state: State) -> State:
        w = ws(state)
        t = state["triage"]
        rounds = state.get("repair_round", 0) + 1
        result: GateResult = state["gate"]
        log = failure_evidence(result, t["language"])
        plan = plan_repair(state, t, result, log)
        log = repair_log(result, t["language"], plan, state["contract"], log)
        if t["language"] == "python" and plan.mode == "function":
            marker = "--- backend server log (last lines) ---"
            if marker in log:
                evidence, server = log.split(marker, 1)
                relevant = [line for line in server.splitlines()
                            if not (" INFO:" in line and "HTTP/1.1" in line)]
                log = evidence + (marker + "\n" + "\n".join(relevant)[-2000:] if relevant else "")
        # A model that answers with the whole file instead of the unit is not crossing the boundary: the file
        # itself is repairable. Protected files are never in this list.
        permitted = list(dict.fromkeys([*plan.files, *(localize.target_path(k) for k in plan.files)]))
        req = RepairRequest(
            run_id=em.run_id,
            contract_sha256=state["contract"].sha256,
            snapshot_hash=state["build_hash"],
            language=t["language"],
            permitted_paths=permitted,
            files=plan.files,
            context_files=plan.context,
            failure=FailureEvidence(
                check=t["check"], failing_tests=[f.nodeid for f in result.failures], log_excerpt=log[:7000]
            ),
            remaining_budget=deps.options.max_repair_rounds - rounds,
        )
        em.emit("repair", "fault_localizer", "progress",
                f"Repair unit: {plan.mode}. {plan.reason}"[:400], attempt=rounds,
                detail={"mode": plan.mode, "reason": plan.reason, "units": list(plan.files),
                        "candidates": [{"path": c.path, "function": c.name, "reason": c.reason}
                                       for c in plan.candidates[:6]],
                        "repair_request": req.model_dump(mode="json")})
        history = [*state.get("repair_history", []), {"check": t["check"], "mode": plan.mode}]
        record = deps.options.snapshots and snapshots.snapshot_dir(Path(state["run_dir"]), rounds).exists()
        # The fine-tuned model repairs Python functions (what it is trained on); the base model does TypeScript
        # and whole-file fallbacks.
        client = deps.repair_client
        if (t["language"] == "typescript" or plan.mode == "file") and deps.ui_repair_client is not None:
            client = deps.ui_repair_client
        routing_reason = ("Fallback model: TypeScript repair" if t["language"] == "typescript" else
                          "Fallback model: whole-file repair" if plan.mode == "file" else
                          "Python repair model: localized Python function")
        em.emit("repair", "repair_agent", "started", f"Repairing {t['check']} failure (round {rounds})",
                attempt=rounds, model=getattr(client, "model", None),
                detail={"permitted_paths": permitted, "failing_tests": req.failure.failing_tests,
                        "routing_reason": routing_reason})
        try:
            resp = client.repair(req)
            if t["language"] == "python" and plan.mode == "function":
                def on_retry(retry_req, first_response):
                    if record:
                        d = snapshots.snapshot_dir(Path(state["run_dir"]), rounds)
                        for name, value in (("repair_initial_request", req),
                                            ("repair_initial_response", first_response),
                                            ("repair_retry_request", retry_req)):
                            (d / f"{name}.json").write_text(
                                json.dumps(value.model_dump(mode="json"), indent=2), encoding="utf-8")
                    em.emit("repair", "repair_agent", "progress",
                            "No code change detected; retrying the Python repair model once with explicit feedback",
                            attempt=rounds, model=first_response.model,
                            detail={"repair_request": retry_req.model_dump(mode="json"), "retry": 1})
                req, resp = retry_unchanged(client, req, resp, w.read, on_retry)
        except RepairError as e:
            if record:
                snapshots.record_repair(Path(state["run_dir"]), rounds, req, error=str(e))
            em.emit("repair", "repair_agent", "failed", f"Repair call failed: {str(e)[:300]}", attempt=rounds)
            return {"repair_round": rounds, "repair_history": history,
                    "triage": {**t, "decision": "block", "reason": f"repair call failed: {str(e)[:200]}"}}
        if record:
            snapshots.record_repair(Path(state["run_dir"]), rounds, req, resp)
        bad = resp.check_permitted(req)
        # An answer for a unit of an allowed file that was not asked for (another line range) is a wrong answer,
        # not an attempt on a protected file: count the round and let the next one try (batch 9, fsb-000023).
        stray = [k for k in bad if localize.target_path(k) in req.permitted_paths]
        if stray and len(stray) == len(bad):
            em.emit("repair", "repair_agent", "failed",
                    f"The repair answered for units that were not asked for {stray}; asked for {list(plan.files)}",
                    attempt=rounds, model=resp.model, rationale=resp.rationale)
            return {"repair_round": rounds, "repair_history": history}
        if bad:
            em.emit("repair", "repair_agent", "blocked", f"Repair tried to change protected files {bad}: rejected",
                    attempt=rounds, model=resp.model, rationale=resp.rationale, detail={"rejected_files": bad})
            return {"repair_round": rounds, "repair_history": history, "triage": {**t, "decision": "block",
                    "reason": f"repair tried to change protected files {bad}"}}
        try:
            new_files = localize.apply_repair(w.read, resp.files, list(plan.files))
        except localize.SpliceError as e:
            em.emit("repair", "repair_agent", "failed", f"Could not splice the repair back in: {e}",
                    attempt=rounds, model=resp.model, rationale=resp.rationale)
            return {"repair_round": rounds, "repair_history": history}
        outside = sorted(p for p in new_files if p not in PYTHON_REPAIRABLE and not is_typescript_repairable(p))
        if outside:
            em.emit("repair", "repair_agent", "blocked", f"Repair resolved to files outside the repairable set {outside}",
                    attempt=rounds, model=resp.model)
            return {"repair_round": rounds, "repair_history": history, "triage": {**t, "decision": "block",
                    "reason": f"repair tried to change protected files {outside}"}}
        new_files = {p: src for p, src in new_files.items() if not w.exists(p) or w.read(p) != src}
        # A removed blank line is not a repair. Preserve indentation and all
        # nonempty lines so meaningful Python indentation changes still count.
        if new_files and all(
            w.exists(p) and [line for line in src.splitlines() if line.strip()] ==
            [line for line in w.read(p).splitlines() if line.strip()]
            for p, src in new_files.items()
        ):
            em.emit("repair", "repair_agent", "failed", "Repair changed only blank lines; rejected",
                    attempt=rounds, model=resp.model, rationale=resp.rationale)
            return {"repair_round": rounds, "repair_history": history}
        if not new_files:
            em.emit("repair", "repair_agent", "failed", "The repair returned the code unchanged",
                    attempt=rounds, model=resp.model, rationale=resp.rationale)
            return {"repair_round": rounds, "repair_history": history}
        diffs = {p: _diff(w.read(p) if w.exists(p) else "", src, p) for p, src in new_files.items()}
        w.write_many(new_files)
        em.emit("repair", "repair_agent", "succeeded",
                f"Patched {', '.join(sorted(new_files))}; re-running the full gate",
                attempt=rounds, model=resp.model, tokens=resp.tokens, rationale=resp.rationale,
                artifact_hash=_sha(new_files), detail={"changed_files": sorted(new_files), "units": resp.changed_files,
                                                       "mode": plan.mode, "diffs": diffs})
        return {"repair_round": rounds, "repair_history": history}

    # ---- endings ------------------------------------------------------------------------------
    def package_node(state: State) -> State:
        w = ws(state)
        em.emit("package", "packager", "started", "Packaging the verified build")
        zip_path = Path(state["run_dir"]) / "bundle.zip"
        regressions = list(state.get("failed_tests", []))  # failed in an earlier round, pass in this build
        manifest = package(w, state["contract"], state["gate"], em.run_id, state.get("repair_round", 0), zip_path,
                           regression_tests=regressions, advisory_findings=state.get("critic_findings") or [],
                           protected=state.get("protected") or {})
        em.emit("package", "packager", "succeeded",
                f"Bundle ready: {len(manifest.files)} files, build {manifest.build_hash[:12]}",
                artifact_hash=manifest.build_hash, detail={"bundle": zip_path.name, "build_hash": manifest.build_hash})
        em.emit("done", "system", "succeeded", "Run finished: app passed the defined checks", artifact_hash=manifest.build_hash)
        return {"status": "succeeded", "bundle_path": str(zip_path), "build_hash": manifest.build_hash}

    def blocked(state: State) -> State:
        reason = state.get("triage", {}).get("reason") or "unresolved failures"
        em.emit("done", "system", "blocked", f"Release blocked: {reason}. No bundle is produced for a failed gate.")
        return {"status": "blocked"}

    g = StateGraph(State)
    for name, fn in [
        ("architect", architect), ("test_writer", test_writer), ("db_builder", db_builder),
        ("backend_builder", backend_builder), ("frontend_builder", frontend_builder), ("gate", gate),
        ("triage", triage), ("repair", repair), ("package", package_node), ("blocked", blocked),
        ("critic", critic_node), ("test_fix", test_fix),
    ]:
        g.add_node(name, fn)
    g.add_edge(START, "architect")
    g.add_edge("architect", "test_writer")
    g.add_edge("test_writer", "db_builder")
    g.add_edge("db_builder", "backend_builder")
    g.add_edge("backend_builder", "frontend_builder")
    g.add_edge("frontend_builder", "gate")
    g.add_conditional_edges("gate", route_after_gate, {"package": "package", "triage": "triage", "critic": "critic"})
    g.add_edge("critic", "package")
    g.add_conditional_edges("triage", route_after_triage,
                            {"repair": "repair", "test_fix": "test_fix", "blocked": "blocked"})
    g.add_conditional_edges("test_fix", route_after_test_fix, {"gate": "gate", "blocked": "blocked"})
    g.add_conditional_edges("repair", route_after_repair, {"gate": "gate", "blocked": "blocked"})
    g.add_edge("package", END)
    g.add_edge("blocked", END)
    return g.compile()


def run_pipeline(request: str, run_dir: Path, deps: Deps) -> PipelineResult:
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    em = deps.emitter
    em.emit("queued", "system", "started", f"Run started: {request[:200]}")
    graph = build_graph(deps)
    try:
        final = graph.invoke({"request": request, "run_dir": str(run_dir), "repair_round": 0}, {"recursion_limit": 50})
    except agents.AgentError as e:
        em.emit("done", "system", "failed", f"Run failed during generation: {str(e)[:300]}")
        return PipelineResult(run_id=em.run_id, status="failed", run_dir=run_dir, error=str(e),
                              contract_sha256=em.contract_sha256)
    except Exception as e:  # model unreachable, disk errors: report, never crash the worker
        em.emit("done", "system", "failed", f"Run failed: {type(e).__name__}: {str(e)[:300]}")
        return PipelineResult(run_id=em.run_id, status="failed", run_dir=run_dir, error=f"{type(e).__name__}: {e}",
                              contract_sha256=em.contract_sha256)
    return PipelineResult(
        run_id=em.run_id,
        status=final.get("status", "failed"),
        run_dir=run_dir,
        bundle_path=Path(final["bundle_path"]) if final.get("bundle_path") else None,
        build_hash=final.get("build_hash"),
        contract_sha256=final["contract"].sha256 if final.get("contract") else None,
        repair_rounds=final.get("repair_round", 0),
    )


def new_run_id() -> str:
    return str(uuid.uuid4())
