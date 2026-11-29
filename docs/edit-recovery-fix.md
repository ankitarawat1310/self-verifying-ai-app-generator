# Ambiguous edit recovery

Run 4049e2e1-e2da-4006-aa6a-50c03a9792dc exhausted its third UI test-writer attempt on a SEARCH matching twice. Shared file-writing retries now request complete files after edit application fails, preserving the last usable source and original validation reason. A final-attempt edit failure gets one bounded recovery call. Ordinary validation failures retain the existing three-attempt limit. Full replacements still pass all existing validators; ambiguous edits remain rejected.

Validation: 22 focused tests passed, including bounded recovery, failed replacement rejection, unchanged ordinary retry budget, and unique-match enforcement. Recorded run responses replayed through test_writer with a supplied complete correction passed validators for both test files. This was not a live LLM generation or full application gate. Original run unchanged. Evidence: evidence/edit-recovery-replay.json. Idle local API restarted and health verified; fresh UI retest required.
