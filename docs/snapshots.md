# Failing-app snapshots (repair experiment cases)

Every gate failure that is an app defect freezes the app and its evidence under
`runs/<run>/snapshots/round-<N>/`. Infrastructure failures (Docker down, timeouts) are not captured.

| File | Contents |
| --- | --- |
| `app/` | The app exactly as it failed: every shipped file, no build output or `node_modules` |
| `failure.json` | Failed check, failing tests and messages, error output, backend server log, build hash, contract hash |
| `repair_request.json` | The exact `RepairRequest` the repair agent received. Replay this file for each of the 5 models |
| `repair_response.json` | The repair agent's answer (changed files and rationale) |
| `outcome.json` | Whether the gate after that repair passed |

`round-N` matches the gate attempt shown in the Thinking panel; the gate event's `detail.snapshot` points at it.

## Use in the plan

- Week 3 snapshot experiment: replay every `repair_request.json` against all 5 fine-tuned models (same
  snapshots for every model), apply each answer to a copy of `app/`, and re-run the gate.
- These cases are evaluation data only. They never go into training, which uses SWE-smith alone.
- Keep the `runs/` folders from live-model runs: each failed round is a real bug written by a real model,
  which is more representative than planted bugs. Runs before Nov 15 (`mvp`, `mvp2`, `mvp3`) predate
  snapshot capture and only hold the final state.
