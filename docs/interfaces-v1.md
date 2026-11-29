# Interfaces v1 (draft until the MVP demo on Fri Nov 20, then frozen)

All three workstreams depend on these. The Python models in `contracts/svaga_contracts/` are the
source of truth; `contracts/schemas/*.json` are generated from them (`python contracts/export_schemas.py`).

| Interface | Model | Producer | Consumers |
| --- | --- | --- | --- |
| Trace event | `Event` | Orchestrator | Platform API (stores), web Thinking panel (renders) |
| App contract | `AppSpec` + `Contract` | Architect agent + deterministic compiler | Test writer, builders, gate, repair |
| Repair API | `RepairRequest` / `RepairResponse` | Orchestrator / repair service | Repair service (AR), orchestrator (AK) |
| Bundle manifest | `BundleManifest` | Packager | Platform download, user |

## Rules

- The Architect only writes the `AppSpec`. OpenAPI and DDL are compiled from it, so they cannot disagree.
- The contract hash (`Contract.sha256`) is recorded on every event after the Architect step.
- A repair may change only the files in `permitted_paths`. Anything else is rejected before it runs.
- The bundle's `build_hash` is computed over every shipped file; the gate result is tied to that hash.
- Changing a v1 model after the freeze needs agreement from AK, AR and KSS and a version bump.

## Changes before the freeze (Nov 15)

- `AppSpec.theme` (optional): colours the request asks for. Acceptance rules about colours or styling are
  rejected, because tests check behaviour only.
- Event stage and agent `critic` (Tier 2 review, advice only).
- Gate check `contract`: conformance tests generated from the contract, run between `migrate` and `api_tests`.
- Gate results carry `flaky` (tests that failed, then passed on one re-run).
- Verification report adds `regression_tests`, `protected_file_hashes`, `advisory_findings`.
