# Task ordering consistency

Run 81cde388-ebd3-4349-813d-1368ed50aaec had an acceptance rule promising insertion order while the compiled API and database prompt required newest first. Its test asserted oldest first. The original frozen run remains unchanged.

Changes: reject contradictory API ordering acceptance rules before freezing; instruct architect and test writer to use newest first by descending id; add an independently generated contract check for descending ids and presence of newly created rows, with cleanup.

Controlled replay: evidence/replay_task_ordering.py builds a new contract from the saved round-1 app and corrects the ordering test. First replay passed 12 contract and 8 API tests, exposing a separate frontend error: numeric inputs were sent as strings. The replay corrects numeric conversion (blank becomes invalid, not zero). Generation guidance now explicitly addresses shared change handlers. This prompt guidance is not a guarantee that future generated code will comply; the browser gate still enforces behavior.

Final replay: builds and migration passed, contract 12/12, API 8/8, browser 4/4. Evidence: evidence/task-ordering-replay/result.json and logs.json. Focused regression suite: 30 passed. This is a controlled replay, not a fresh model-generated run. Retest with a new Scenario 3 run, Demo unchecked. API restarted idle and health verified.
