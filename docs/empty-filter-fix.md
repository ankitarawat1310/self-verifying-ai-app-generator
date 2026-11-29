# Empty-text UI filter repair

The successful run 1c114be0-a618-45b2-8aa2-7a379ed4aa33 contained a faulty empty-text row filter. Repair hid all tasks with setTasks([]), satisfying an invalid test. Original run and bundle are retained unchanged and should not be used as the corrected demo artifact.

New preflight rejects provably empty/whitespace-only has_text filters (literal and simple local variable assignments). Runtime triage sends a failure to the test writer only when its marked failing source line matches the detected bad filter. Other failures remain app defects. This conservative detector does not resolve arbitrary helper calls or control flow.

Replay uses the round-1 app before the row-clearing patch, unchanged. Tests now assert unchanged existing rows after empty and whitespace title submission and refresh, plus absence of the unique empty-description marker. Full gate passed: builds/migration, 12 contract, 6 API, 2 UI tests. Focused regression suite 32 passed; extended whitespace detector retest 3 passed. Evidence resides in the baseline evidence/empty-filter-replay folder. Updated code deployed to chosen C:/repositories project and idle API restarted. Fresh generation still needs user retest.
