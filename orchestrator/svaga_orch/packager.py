"""Packager: writes the manifest and verification report, then zips exactly the files that passed."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

from svaga_contracts import BundleManifest, Contract, compute_build_hash

from .gate import GateResult
from .workspace import AppWorkspace, slugify

VERIFIED_STATEMENT = (
    "This app passed the checks listed below against the build hash shown. "
    "Passing these checks is evidence, not proof of correctness or security."
)


def package(
    ws: AppWorkspace, contract: Contract, gate: GateResult, run_id: str, repair_rounds: int, out_zip: Path,
    *, regression_tests: list[str] | None = None, advisory_findings: list[dict] | None = None,
    protected: dict[str, str] | None = None,
) -> BundleManifest:
    files = ws.shipped_files()
    build_hash, entries = compute_build_hash(files)
    manifest = BundleManifest(
        run_id=run_id,
        app_name=contract.spec.app_name,
        contract_sha256=contract.sha256,
        build_hash=build_hash,
        files=entries,
        checks=gate.checks,
        passed=gate.passed,
        repair_rounds=repair_rounds,
    )
    report = {
        "statement": VERIFIED_STATEMENT,
        "build_hash": build_hash,
        "contract_sha256": contract.sha256,
        "passed": gate.passed,
        "checks": [c.model_dump() for c in gate.checks],
        "repair_rounds": repair_rounds,
        "acceptance_rules": [a.model_dump() for a in contract.spec.acceptance],
        # Tests that failed in an earlier gate round and pass in this build: kept as permanent regression tests.
        "regression_tests": list(regression_tests or []),
        "protected_file_hashes": dict(sorted((protected or {}).items())),
        "advisory_findings": list(advisory_findings or []),
        "advisory_note": "Tier 2 findings come from an LLM reviewer. They are advice and never override a check.",
    }
    ws.write("manifest.json", manifest.model_dump_json(indent=2) + "\n")
    ws.write("verification_report.json", json.dumps(report, indent=2) + "\n")
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    folder = slugify(contract.spec.app_name)
    with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as z:
        for rel, data in files.items():
            z.writestr(f"{folder}/{rel}", data)
        z.writestr(f"{folder}/manifest.json", ws.read("manifest.json"))
        z.writestr(f"{folder}/verification_report.json", ws.read("verification_report.json"))
    return manifest
