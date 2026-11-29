"""Batch runs: several requests x several repeats, unattended, with a summary.

One passing run is weak evidence (single-run pass rates vary from run to run even at temperature 0),
so reliability is measured over repeats and over more than one request. Every run keeps its own
folder, events, saved model answers and failing-app snapshots.

    python -m svaga_orch batch --fullstack-bench 5 --repeats 3 --out runs/batch-1
    python -m svaga_orch batch --requests my_requests.txt --repeats 2 --out runs/batch-2

Outputs in --out: requests.json (exactly what was run), results.jsonl (one line per run, written as
each run finishes so an interrupted batch keeps its results), summary.json and summary.md.
"""

from __future__ import annotations

import json
import time
from collections import Counter
from collections.abc import Callable
from pathlib import Path

import httpx

ROWS_API = "https://datasets-server.huggingface.co/rows"
FULLSTACK_BENCH = "luzimu/FullStack-Bench"

# Pre-gate check messages -> short labels for the summary (keep in step with agents.py).
CHECK_LABELS = [
    ("mix named", "repository: mixed SQL placeholders"),
    ("passes optional fields", "frontend: nullable input value"),
    ("expects status", "tests: status code beyond the contract"),
    ("select_option", "ui tests: select_option"),
    ("CSS selectors", "ui tests: CSS selector"),
    ("uses a <select>", "frontend: select element"),
    ("could not apply the edited functions", "retry: edited functions did not apply"),
    ('have no "minimum"', "architect: bound rule without minimum"),
    ("about colours or styling", "architect: styling acceptance rule"),
    ("asserts CSS", "ui tests: CSS assertion"),
    ("an assertion calls unique", "tests: unique() inside an assertion"),
    ("edit block is incomplete", "retry: edit block incomplete"),
    ("edit block", "retry: edit block did not apply"),
    ("not valid SQL", "seed: invalid SQL"),
    ("002_seed.sql", "seed: contract mismatch"),
    ("exact list length", "tests: exact list length"),
    ("searches every row", "ui tests: literal row search"),
    ("retypes", "tests: retyped unique value"),
    ("only the component may be at the top level", "frontend: top-level code in a section"),
    ("named placeholders", "repository: named SQL placeholders"),
    ("indexes a row by position", "routes: positional row access"),
    ("without importing", "frontend: missing ./api import"),
    ("HTML validation attribute", "frontend: HTML validation attribute"),
    ("data-testid", "frontend: missing exact test id"),
    ("cut off at the output limit", "output cut off"),
    ("not valid Python", "python syntax"),
    ("did not write", "output format: missing file"),
    ("not asked for", "output format: extra file"),
    ("no ### FILE", "output format: no file blocks"),
    ("no JSON object", "architect: no JSON"),
    ("validation error", "architect: invalid spec"),
]


def split_problems(reason: str) -> list[str]:
    """A rejection that lists several problems ("Fix all of these:" then "- ..." lines) counts each one."""
    if "Fix all of these:" in reason:
        after = reason.split("Fix all of these:", 1)[1]
        parts = [line.strip()[2:] for line in after.splitlines() if line.strip().startswith("- ")]
        return parts or [reason]
    return [reason]


def label_rejection(reason: str) -> str:
    low = reason.lower()
    for needle, label in CHECK_LABELS:
        if needle.lower() in low:
            return label
    return "other"


# ---- request sources ------------------------------------------------------------------------------

def load_requests_file(path: Path) -> list[dict]:
    """One request per non-empty line; lines starting with # are comments."""
    out = []
    for i, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines()):
        line = line.strip()
        if line and not line.startswith("#"):
            out.append({"id": f"req-{i + 1:03d}", "request": line, "source": str(path)})
    return out


def in_scope(row: dict) -> bool:
    """FullStack-Bench apps closest to SVAGA's scope: Data Management apps tagged CRUD Operations."""
    cat = row.get("Category") or {}
    if isinstance(cat, str):
        try:
            cat = json.loads(cat)
        except json.JSONDecodeError:
            cat = {"primary_category": cat, "subcategories": []}
    subs = cat.get("subcategories") or []
    return (
        cat.get("primary_category") == "Data Management"
        and "CRUD Operations" in subs
        and "game" not in str(row.get("application_type", "")).lower()
    )


def fetch_fullstack_bench(n: int, ids: list[str] | None = None, get=httpx.get) -> list[dict]:
    """First n in-scope rows (by id, so the choice is reproducible), via the Hugging Face rows API.

    Plain HTTP on purpose: the `datasets` package needs native libraries that some Windows machines block.
    The benchmark has 101 rows."""
    rows: list[dict] = []
    for offset in range(0, 101, 100):
        r = get(ROWS_API, params={"dataset": FULLSTACK_BENCH, "config": "default", "split": "train",
                                  "offset": offset, "length": 100}, timeout=60)
        r.raise_for_status()
        rows += [item["row"] for item in r.json()["rows"]]
    rows.sort(key=lambda r: r["id"])
    picked = [r for r in rows if r["id"] in set(ids)] if ids else [r for r in rows if in_scope(r)][:n]
    return [{"id": f"fsb-{r['id']}", "request": r["instruction"][:2000], "source": FULLSTACK_BENCH,
             "application_type": r.get("application_type")} for r in picked]


# ---- running --------------------------------------------------------------------------------------

def summarize_run(req: dict, repeat: int, result, events: list, seconds: float) -> dict:
    gates = [e for e in events if e.stage == "gate" and e.status in ("succeeded", "failed")]
    first_fail = next((e for e in gates if e.status == "failed"), None)
    rejections = [r for e in events if e.status in ("succeeded", "failed") for r in (e.detail.get("rejections") or [])]
    failed_agent = next((e.agent for e in events if e.status == "failed" and e.stage not in ("gate", "done")), None)
    failed_event = next((e for e in reversed(events) if e.stage == "done"), None)
    return {
        "request_id": req["id"],
        "repeat": repeat,
        "status": result.status,
        "seconds": round(seconds, 1),
        "gate_rounds": len(gates),
        "repair_rounds": result.repair_rounds,
        "first_failed_check": (first_fail.detail.get("checks") or [{}])[-1].get("name") if first_fail else None,
        "failed_checks": [c["name"] for e in gates if e.status == "failed"
                          for c in e.detail.get("checks", []) if not c.get("passed")],
        "pre_gate_rejections": [label_rejection(part) for r in rejections for part in split_problems(r)],
        "failed_agent": failed_agent,
        "tokens": sum(e.tokens or 0 for e in events),
        "build_hash": result.build_hash,
        "end_message": failed_event.message if failed_event else None,
        "run_dir": str(result.run_dir),
        "pre_gate_repairs": [{"fixed": bool(e.detail.get("fixed")), "model": e.model} for e in events
                             if e.detail.get("pre_gate") and e.status in ("succeeded", "progress")],
    }


def run_batch(requests: list[dict], repeats: int, out: Path, run_one: Callable[[dict, Path], tuple]) -> dict:
    """run_one(req, run_dir) -> (PipelineResult, events). Injected so tests can avoid models and Docker."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "requests.json").write_text(json.dumps(requests, indent=2), encoding="utf-8")
    results_path = out / "results.jsonl"
    rows = []
    for req in requests:
        for k in range(1, repeats + 1):
            run_dir = out / req["id"] / f"run-{k}"
            start = time.time()
            result, events = run_one(req, run_dir)
            row = summarize_run(req, k, result, events, time.time() - start)
            rows.append(row)
            with results_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row) + "\n")
            print(f"[batch] {req['id']} run {k}/{repeats}: {row['status']} "
                  f"({row['gate_rounds']} gates, {row['repair_rounds']} repairs, {row['seconds']}s)", flush=True)
    summary = build_summary(rows, requests, repeats)
    (out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    (out / "summary.md").write_text(render_markdown(summary), encoding="utf-8")
    return summary


def _repair_outcomes(run_dirs: list[str]) -> dict:
    """Score every repair from the snapshots: did it fix the check it was sent to fix?"""
    fixed = attempted = 0
    by_lang: Counter = Counter()
    by_lang_fixed: Counter = Counter()
    for d in run_dirs:
        for snap in sorted(Path(d, "snapshots").glob("round-*")):
            outcome, req = snap / "outcome.json", snap / "repair_request.json"
            if not (outcome.exists() and req.exists()):
                continue
            o = json.loads(outcome.read_text(encoding="utf-8"))
            lang = json.loads(req.read_text(encoding="utf-8")).get("language", "?")
            attempted += 1
            by_lang[lang] += 1
            if o.get("target_fixed"):
                fixed += 1
                by_lang_fixed[lang] += 1
    return {"attempted": attempted, "fixed": fixed,
            "by_language": {k: {"attempted": by_lang[k], "fixed": by_lang_fixed[k]} for k in sorted(by_lang)}}


def build_summary(rows: list[dict], requests: list[dict], repeats: int) -> dict:
    per_request = {}
    for req in requests:
        mine = [r for r in rows if r["request_id"] == req["id"]]
        passed = sum(r["status"] == "succeeded" for r in mine)
        per_request[req["id"]] = {
            "runs": len(mine),
            "passed": passed,
            "pass_rate": round(passed / len(mine), 3) if mine else None,
            "blocked": sum(r["status"] == "blocked" for r in mine),
            "failed_in_generation": sum(r["status"] == "failed" for r in mine),
            "request": req["request"][:160],
        }
    n = len(rows)
    return {
        "runs": n,
        "repeats_per_request": repeats,
        "passed": sum(r["status"] == "succeeded" for r in rows),
        "pass_rate": round(sum(r["status"] == "succeeded" for r in rows) / n, 3) if n else None,
        "statuses": dict(Counter(r["status"] for r in rows)),
        "first_failed_check": dict(Counter(r["first_failed_check"] or "none" for r in rows)),
        "pre_gate_rejections": dict(Counter(lbl for r in rows for lbl in r["pre_gate_rejections"])),
        "failed_agent": dict(Counter(r.get("failed_agent") for r in rows if r["status"] == "failed" and r.get("failed_agent"))),
        "repairs": _repair_outcomes([r["run_dir"] for r in rows]),
        "pre_gate_repairs": {"attempted": sum(len(r.get("pre_gate_repairs", [])) for r in rows),
                             "fixed": sum(p["fixed"] for r in rows for p in r.get("pre_gate_repairs", []))},
        "mean_seconds": round(sum(r["seconds"] for r in rows) / n, 1) if n else None,
        "per_request": per_request,
    }


def render_markdown(s: dict) -> str:
    lines = [
        "# Batch summary",
        "",
        f"{s['passed']} of {s['runs']} runs passed the gate (pass rate {s['pass_rate']}), "
        f"{s['repeats_per_request']} repeats per request, mean {s['mean_seconds']} s per run.",
        "",
        "| Request | Runs | Passed | Blocked | Failed in generation | Request text |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for rid, r in s["per_request"].items():
        text = r["request"].replace("|", "/")
        lines.append(f"| {rid} | {r['runs']} | {r['passed']} | {r['blocked']} | {r['failed_in_generation']} | {text} |")
    rep = s["repairs"]
    lines += ["", f"Repairs: {rep['fixed']} of {rep['attempted']} fixed the check they were sent to fix.", ""]
    for lang, v in rep["by_language"].items():
        lines.append(f"- {lang}: {v['fixed']} of {v['attempted']}")
    pg = s.get("pre_gate_repairs") or {}
    if pg.get("attempted"):
        lines.append(f"- pre-gate (Python functions the checks rejected, repair model): {pg['fixed']} of {pg['attempted']}")
    lines += ["", "| First failing gate check | Runs |", "| --- | --- |"]
    lines += [f"| {k} | {v} |" for k, v in sorted(s["first_failed_check"].items(), key=lambda kv: -kv[1])]
    if s.get("failed_agent"):
        lines += ["", "| Agent a run failed in (generation) | Runs |", "| --- | --- |"]
        lines += [f"| {k} | {v} |" for k, v in sorted(s["failed_agent"].items(), key=lambda kv: -kv[1])]
    lines += ["", "| Pre-gate check that rejected an answer | Times |", "| --- | --- |"]
    lines += [f"| {k} | {v} |" for k, v in sorted(s["pre_gate_rejections"].items(), key=lambda kv: -kv[1])]
    return "\n".join(lines) + "\n"
