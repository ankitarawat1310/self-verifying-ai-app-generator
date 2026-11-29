"""Measure the failure judge before trusting it: replay labelled past failures and count right and wrong verdicts.

Each line of the cases file holds the frozen contract, the failing generated test file, the gate failures and a
label ("test": the test was wrong, "app": the app was wrong), taken from batches 8 to 10 and from the planted-bug set
(mutset-2). The costly mistake is calling an app bug a test bug: the test would be rewritten instead of the app
repaired, so that rate is reported on its own.
"""

from __future__ import annotations

import json
from pathlib import Path

from svaga_contracts import Contract

from . import agents
from .gate import GateFailure


class _RawSpec(dict):
    """An old contract's spec as recorded. Later contract rules may reject it, but the judge only reads it."""

    def model_dump(self, mode=None):
        return dict(self)


def _contract(raw: dict) -> Contract:
    try:
        return Contract.model_validate(raw)
    except ValueError:
        return Contract.model_construct(**{**raw, "spec": _RawSpec(raw["spec"])})


def run(cases_path: Path, llm, out: Path) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    rows = []
    for line in Path(cases_path).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        case = json.loads(line)
        contract = _contract(case["contract"])
        failures = [GateFailure(f["nodeid"], f["message"]) for f in case["failures"]]
        v = agents.failure_judge(llm, contract, case["test_path"], case["test_src"], failures)
        rows.append({"id": case["id"], "label": case["label"], "verdict": v.fault, "why": case.get("why"),
                     "reason": v.reason, "model": v.model})
        with (out / "results.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(rows[-1]) + "\n")
    def n(label, verdict):
        return sum(1 for r in rows if r["label"] == label and r["verdict"] == verdict)
    summary = {
        "cases": len(rows),
        "correct": sum(1 for r in rows if r["label"] == r["verdict"]),
        "test_bugs_caught": f"{n('test', 'test')} of {n('test', 'test') + n('test', 'app')}",
        "app_bugs_called_test (harmful)": f"{n('app', 'test')} of {n('app', 'test') + n('app', 'app')}",
        "model": next((r["model"] for r in rows if r["model"]), None),
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    lines = ["# Failure judge evaluation", "", f"Model: {summary['model']}", "",
             f"- Correct: {summary['correct']} of {summary['cases']}",
             f"- Test bugs recognised: {summary['test_bugs_caught']}",
             f"- App bugs wrongly called test bugs (the harmful mistake): {summary['app_bugs_called_test (harmful)']}",
             "", "| Case | Label | Verdict | Known cause | Judge's reason |", "| --- | --- | --- | --- | --- |"]
    lines += [f"| {r['id']} | {r['label']} | {r['verdict']}{'' if r['label'] == r['verdict'] else ' ✗'} | {r['why']} | "
              f"{(r['reason'] or '').replace('|', '/')[:160]} |" for r in rows]
    (out / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return summary
