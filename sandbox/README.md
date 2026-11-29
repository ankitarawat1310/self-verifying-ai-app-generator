# Sandbox

The gate's isolation lives with the generated app (`orchestrator/svaga_orch/template/compose.gate.yml`): an
internal network with no outbound access, nothing published, non-root containers, and a throwaway database.
The live preview uses the same idea with one published port (`platform/api/svaga_platform/preview.py`).

`verify_bundle.py` is the fresh-machine bundle test: run it on a machine that has never seen the project.
