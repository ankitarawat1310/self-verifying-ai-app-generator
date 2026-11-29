"""Tier 2 critic (optional): an LLM reads the code that already passed the gate and lists concerns.

Findings are advice. They are shown in the Thinking panel and written to the verification report, and they
never block a release or override a mandatory check (plan, platform rules).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from svaga_contracts import Contract

from .llm import LLM
from .parsing import ParseError, extract_json, extract_rationale

REVIEWED = ("backend/app/routes.py", "backend/app/repository.py", "frontend/src/App.tsx")
SEVERITIES = ("high", "medium", "low")

SYSTEM = """You are the Tier 2 critic of SVAGA. The app below already passed its build, migration, contract and
test checks. Your review is advice only: you cannot block the release.

Look for real problems the tests may have missed: an acceptance rule the code does not meet, SQL built from
strings, unhandled errors that would return 500, data shown without escaping, or UI states that hide errors.
Do not comment on style, naming or formatting. If you find nothing real, return an empty list.

Start with one line `RATIONALE: <one sentence>`, then one JSON object:
{"findings": [{"severity": "high|medium|low", "file": "<path>", "rule": "<AC id or null>", "finding": "<one sentence>"}]}
At most 8 findings."""


@dataclass
class Review:
    findings: list[dict] = field(default_factory=list)
    rationale: str | None = None
    model: str | None = None
    tokens: int = 0


def parse_findings(text: str) -> list[dict]:
    data = extract_json(text)
    raw = data.get("findings")
    if not isinstance(raw, list):
        raise ParseError("critic answer has no findings list")
    out = []
    for f in raw[:8]:
        if not isinstance(f, dict) or not f.get("finding"):
            continue
        sev = str(f.get("severity", "low")).lower()
        out.append({
            "severity": sev if sev in SEVERITIES else "low",
            "file": str(f.get("file") or "")[:200],
            "rule": (str(f["rule"])[:20] if f.get("rule") else None),
            "finding": str(f["finding"])[:400],
        })
    return out


def review(llm: LLM, contract: Contract, files: dict[str, str]) -> Review:
    user = (
        "## Acceptance rules\n"
        + json.dumps([a.model_dump() for a in contract.spec.acceptance], indent=2)
        + "\n\n"
        + "\n\n".join(f"## {p}\n```\n{src}\n```" for p, src in files.items())
    )
    res = llm.chat(SYSTEM, user, agent="critic")
    return Review(findings=parse_findings(res.text), rationale=extract_rationale(res.text),
                  model=res.model, tokens=res.tokens or 0)
