"""Failure triage: decide what kind of failure a failed gate is, before anything is sent to repair.

Classes (plan, release gate rules):
- infrastructure: the gate itself could not run (Docker, database, timeouts). Not the app's fault.
- flaky: every failing test passed when re-run once. Repair would "fix" nothing.
- test_defect: the failure is inside the test, not the app (a Playwright locator that matches several elements,
  a NameError in the test, a missing fixture). This covers the plan's "spec ambiguity" class: the test assumed
  something the contract does not promise. Repairs may not edit tests, so these stop the run with a reason.
- protected_edit: a file the repair agent may never change (contract, tests, template) no longer matches its hash.
- app_defect: everything else. Only this class goes to repair.
"""

from __future__ import annotations

import re

from .gate import GateFailure, GateResult

# Signals that the test, not the app, is broken. Kept narrow on purpose: an unclear failure is an app defect.
_TEST_DEFECT = [
    (re.compile(r"strict mode violation"), "a browser locator in the test matches more than one element"),
    (re.compile(r"\bNameError\b"), "the test uses a name it never defined"),
    (re.compile(r"fixture '[\w]+' not found"), "the test asks for a fixture that does not exist"),
    (re.compile(r"\b(ImportError|ModuleNotFoundError)\b.*\btest_"), "the test imports something that does not exist"),
    (re.compile(r"\bSyntaxError\b.*\btest_"), "the test file does not parse"),
    # unique("X") made "X-<8 hex>", and the test looked for the plain "X" (batch 6, fsb-000001)
    (re.compile(r"assert '(?P<v>[^'\n]+)' (?:in|==) [^\n]*'(?P=v)-[0-9a-f]{8}'"),
     "the test looks for a plain value it had made unique with unique()"),
]

TEST_CHECKS = {"contract", "api_tests", "ui_smoke"}


def test_defect_reason(failure: GateFailure) -> str | None:
    for pattern, reason in _TEST_DEFECT:
        if pattern.search(failure.message):
            return reason
    return None


def language_for(check: str) -> str:
    return "typescript" if check in ("frontend_build", "ui_smoke") else "python"


def classify(result: GateResult, protected_violations: list[str] | None = None, *, contract=None, api_test_source: str = "", ui_test_source: str = "") -> dict:
    """The triage record shown in the Thinking panel and used to route the run."""
    if protected_violations:
        return {"class": "protected_edit", "files": protected_violations,
                "reason": f"protected files changed: {protected_violations}"}
    if result.infra_error:
        return {"class": "infrastructure", "reason": result.infra_error[:300]}
    failed = result.first_failed
    check = failed.name if failed else "unknown"
    if check in TEST_CHECKS and result.failures:
        ids = [f.nodeid for f in result.failures]
        if result.flaky and set(ids) <= set(result.flaky):
            return {"class": "flaky", "check": check, "tests": ids,
                    "reason": f"{len(ids)} failing test(s) passed when re-run once: {ids[:5]}"}
        reasons = {f.nodeid: test_defect_reason(f) for f in result.failures}
        if check == "ui_smoke" and contract is not None:
            from .ui_test_contract import conflict_message, unsupported_error_copy
            conflicts = unsupported_error_copy(ui_test_source, contract)
            from .ui_test_contract import empty_filter_message, empty_text_filters
            empty_filters = empty_text_filters(ui_test_source)
            from .ui_test_contract import unscoped_zero_row_counts, zero_row_message
            zero_counts = unscoped_zero_row_counts(ui_test_source, contract)
            for failure in result.failures:
                name = failure.nodeid.split("::")[-1].split("[")[0]
                failing_lines = [line.lstrip()[1:].strip() for line in failure.message.splitlines() if line.lstrip().startswith('>')]
                if any(line in failing_lines for line in empty_filters.get(name, [])):
                    reasons[failure.nodeid] = empty_filter_message()
                if any(line in failing_lines for line in zero_counts.get(name, [])):
                    reasons[failure.nodeid] = zero_row_message()
            for failure in result.failures:
                name = failure.nodeid.split("::")[-1].split("[")[0]
                # A missing error element is still an app defect. Only route
                # observed text mismatches for unsupported phrases to the writer.
                actual = re.search(r"Actual value: ([^\r\n]+)", failure.message)
                if (name in conflicts and actual and actual.group(1).strip()
                        and '<element(s) not found>' not in actual.group(1)
                        and any(('Locator expected to contain text ' + repr(phrase)) in failure.message
                                or ('Locator expected to have text ' + repr(phrase)) in failure.message
                                for phrase in conflicts[name])):
                    reasons[failure.nodeid] = conflict_message({name: conflicts[name]})
        if check == "api_tests" and contract is not None and any(c.name == "contract" and c.passed for c in result.checks):
            from .test_consistency import duplicate_status_conflicts
            conflicts = duplicate_status_conflicts(api_test_source, contract)
            for failure in result.failures:
                name = failure.nodeid.split("::")[-1].split("[")[0]
                if name in conflicts and re.search(r"assert 409 == (?!409\b)\d{3}\b", failure.message):
                    reasons[failure.nodeid] = conflicts[name]
        if all(reasons.values()):
            first = next(iter(reasons.items()))
            return {"class": "test_defect", "check": check, "tests": ids,
                    "reason": f"the failure is in the test, not the app: {first[1]} ({first[0]})"}
        app_failures = [nid for nid, why in reasons.items() if not why]
        return {"class": "app_defect", "check": check, "language": language_for(check), "tests": app_failures}
    return {"class": "app_defect", "check": check, "language": language_for(check)}
