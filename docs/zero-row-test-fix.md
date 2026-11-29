# Unfiltered zero-row assertion fix

Run 50f6ba48-0880-4aad-ae35-db5be871a887 successfully used Seed to repair HTTP 200 to 201. Later, a generated UI test assumed the shared seeded table was empty after invalid submission. The fallback wrongly hid rows on errors. The original blocked run remains unchanged.

Pre-generation validation now rejects literal zero-count expectations on unfiltered contract row locators, including simple aliases. Scoped unique-record deletion assertions and dynamic baseline counts remain allowed. Runtime triage identifies the matching marked failing line and routes to test-writer correction. Other failures are not reclassified. Arbitrary helper/control-flow analysis is outside this conservative check.

Replay starts from round-2 (after Seed, before fallback), keeps all app code unchanged, and corrects the invalid test to capture loaded rows and assert unchanged text after invalid submissions and refresh. Full Docker gate: builds/migration passed, contract 12/12, API 6/6, browser 4/4. Focused regressions: 24 passed. Evidence: baseline evidence/zero-rows-replay. This is a controlled replay, not a new live generation. Updated chosen project and restarted idle API; health verified.
