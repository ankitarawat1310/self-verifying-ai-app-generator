"""The fresh-machine bundle check's hash verification, on a real bundle from the pipeline."""

import importlib.util
import zipfile
from pathlib import Path

from test_pipeline import FakeGate, make, ok_result

spec = importlib.util.spec_from_file_location(
    "verify_bundle", Path(__file__).resolve().parents[2] / "sandbox" / "verify_bundle.py")
verify_bundle = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verify_bundle)


def test_bundle_hashes_verify_and_tampering_is_caught(tmp_path):
    res, _, _ = make(tmp_path, FakeGate([ok_result()]))
    out = tmp_path / "unzipped"
    zipfile.ZipFile(res.bundle_path).extractall(out)
    app = next(out.iterdir())
    assert verify_bundle.check_hashes(app) == []
    (app / "backend" / "app" / "routes.py").write_text("# changed\n")
    (app / "extra.txt").write_text("x")
    problems = verify_bundle.check_hashes(app)
    assert "changed file: backend/app/routes.py" in problems
    assert "file not in the manifest: extra.txt" in problems
