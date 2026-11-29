# Duplicate-name status conflict fix

The normal inventory run `17585cdd-bd7b-4953-b76c-9f8b156f4431` was blocked because its acceptance rule and one generated test expected 422 for duplicate names while its compiled contract required 409. Repair attempts alternated between satisfying those contradictory requirements.

The platform now rejects explicitly contradictory duplicate-status acceptance rules, checks provable duplicate requests in generated tests before building, and routes proven runtime test conflicts back to the test writer instead of modifying correct application code. The test analysis is conservative: unresolved payloads and control flow are not assumed to be duplicates.

Validation:

- Full regression suite: 161 passed, 3 skipped.
- Focused suite after adding the final routing regression: 11 passed (10 also included above).
- Saved-case Docker replay: backend build, frontend build and migration passed; contract 9/9, API 6/6, browser 3/3 passed.
- Replay corrected the conflicting acceptance description and duplicate assertion only; application source remained unchanged. The original failed run and its frozen artifacts were preserved.

Evidence is under `evidence/status-conflict-replay/`; regression reports are `evidence/status-conflict-tests.xml` and `evidence/status-conflict-focused.xml`.

This is a saved-case replay, not a fresh model-generated run. The next manual check is a new normal inventory run with Demo unchecked, followed by downloading and testing that run's bundle.
