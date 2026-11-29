# Form validation and repair reliability

Saved run: `cdca9071-8b56-4df8-9bf1-53d50cc766ac`.

The generated form used `required` after an arrow-function `onChange` expression. The old input-attribute regex stopped at the arrow's `>`, missing the attribute. Browser native validation then prevented submission, so the API-backed inline error was never displayed. The first repair removed only a blank line; the second changed nothing.

Changes:

- Scan input tags while tracking quoted values and nested JSX expressions. Forbidden native validation attributes are now caught even after arrow handlers, causing the frontend agent to retry before the gate.
- Ask generated forms to use `noValidate`, while retaining API validation and inline error handling.
- For browser failures in components up to 16,000 characters, provide the complete component as an editable range, including state and handlers. Larger components retain localized ranges plus bounded read-only context.
- Expand a repeated TypeScript failure from ranges to whole-file repair with tests and contract context.
- Reject patches that change only blank lines before writing or reporting a successful repair.

This preserves the strict business requirements and frozen tests. It does not guarantee every model generation succeeds, and it does not replace model-written tests with a universal acceptance suite. Repeated fresh generations remain a separate reliability measurement.

Regression evidence: `evidence/form-reliability-verified.xml`.
Saved-case real-model replay: `evidence/form-validation-replay/` and `evidence/form-validation-replay.log`.
The original failed run remains unchanged.

Verified results: 169 regression tests passed, 3 skipped. The saved failure reproduced in Docker. A real `svaga-qwen3-coder:30b` repair, using the expanded component context, added `noValidate` and explicit empty-name/negative-quantity messages. With original tests and backend unchanged, the full gate passed: contract 9/9, API 7/7, browser 2/2, plus builds and migration. See `repair.diff` and `after.json` in the replay evidence folder.

Additional strict browser checks passed (8/8 total): empty and whitespace-only names; negative, fractional and overflowing quantities; duplicate rejection; zero and maximum quantity; edit/delete; persistence after refresh. These were appended only for the additional replay and then removed to restore the original tests. Evidences: `boundaries.json` and `additional-browser-tests.py`.
