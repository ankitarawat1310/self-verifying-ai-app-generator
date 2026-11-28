"""Write JSON Schema files for every contract model into contracts/schemas/.

Run: python contracts/export_schemas.py
The platform web app and any non-Python tool read these files instead of the Python models.
"""

import json
from pathlib import Path

from svaga_contracts import AppSpec, BundleManifest, Contract, Event, RepairRequest, RepairResponse

OUT = Path(__file__).parent / "schemas"

MODELS = {
    "event.v1.json": Event,
    "app_spec.v1.json": AppSpec,
    "contract.v1.json": Contract,
    "repair_request.v1.json": RepairRequest,
    "repair_response.v1.json": RepairResponse,
    "bundle_manifest.v1.json": BundleManifest,
}


def main() -> None:
    OUT.mkdir(exist_ok=True)
    for name, model in MODELS.items():
        (OUT / name).write_text(json.dumps(model.model_json_schema(), indent=2) + "\n")
        print("wrote", OUT / name)


if __name__ == "__main__":
    main()
