# Scenario 2: unsupported error-message assertions

Run `752b652c-2d2a-4fe1-950d-95d88770afdc` successfully repaired the deliberately injected Python status-code bug using SeedCoder. It was later blocked by a separate UI test requiring two phrases that AC-7 never specified: `name cannot be blank` and `quantity must be at least 0`.

The test-writer preflight now checks literal error-element text assertions against quoted UI acceptance requirements. Unsupported wording causes a retry before app generation continues. Explicitly specified error messages remain enforceable. The detector supports direct error locators and simple local aliases; it is conservative, not a general Python symbolic evaluator.

Runtime triage now routes a proven unsupported-wording mismatch to the existing test-writer correction path. A missing or empty error element remains an app defect. Repair agents still cannot edit tests; corrected tests are re-frozen through the existing test-fix stage and the full gate runs again.

The saved-case replay uses the snapshot immediately after the successful Python repair, before the unnecessary frontend repair. It corrects only the failing UI test, preserving all application code and the original run. The replacement checks 422 responses, visible nonempty errors, and unchanged persisted row counts after refresh for both empty names and negative quantities. Other UI tests and API tests remain unchanged.

Evidence: `evidence/ui-error-copy-tests.xml`, `evidence/ui-error-copy-replay/triage.json`, `before.json`, `after.json`, and `test-correction.diff`.

This is a controlled saved-case replay plus regression validation. A new end-to-end model generation is still a separate retest.

Final verification: 176 regression tests passed, 3 skipped. The saved-case Docker replay passed builds, migration, contract 9/9, API 8/8 and browser 3/3 with application code unchanged. The API was reloaded and its database and worker health checks passed.
