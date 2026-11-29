# Task tracker: numeric maximum support

Saved run: `c082b1da-a24c-4454-a905-0032e9906485`.

The requested priority range was 1–3, but FieldSpec supported only minimum. The API acceptance test rejected 4 while contract-generated valid examples exceeded 3. The fallback's route validation therefore satisfied one check and broke another.

Implemented:

- Optional numeric `maximum`, finite-bound and nonempty-range validation.
- Upper bounds compiled into OpenAPI, Python request/response schemas, and SQL CHECK constraints.
- Test data generated inside effective numeric ranges, including negative and single-value ranges and INTEGER capacity.
- Deterministic contract tests reject below-minimum and above-maximum values on both create and update.
- Architect instructions and preflight guard require structured maximum values for recognized upper-bound acceptance wording. This is a conservative wording check, not a complete natural-language parser.
- Duplicate-test analysis respects upper bounds when proving a payload valid.
- Unset maximum values are omitted from canonical hash input to preserve legacy unbounded contract hashes.

The replay exposed another unsupported test assumption: the completion column must say `true`, despite displaying `Yes`. UI test generation now rejects unpromised literal boolean display wording and directs the writer to verify checkbox state through editing a unique row after refresh.

Replay evidence is in `evidence/task-maximum-replay/`. It compiles a NEW contract with priority maximum=3; original run artifacts are unchanged. Saved builder files and API tests are unchanged. One UI assertion was changed from literal row text to the persisted checkbox state. The full Docker gate passed builds, migration, contract 11/11, API 7/7, and browser 2/2.

Regression report: `evidence/numeric-maximum-tests.xml`. Tests cover schema agreement, finite/reversed/empty ranges, valid generated test data, direct PostgreSQL insert/update constraints, and boolean assertion policy.

This verifies a controlled saved-case replay. A fresh normal task-tracker generation with the same strict prompt remains the user retest.
