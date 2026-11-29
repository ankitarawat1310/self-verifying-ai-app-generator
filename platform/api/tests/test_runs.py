import json
import zipfile

from fastapi.testclient import TestClient

from svaga_contracts import Event
from svaga_platform.main import create_app
from svaga_platform.settings import Settings
from svaga_platform.worker import JobOutcome


def fake_pipeline(status="succeeded"):
    """Stands in for the orchestrator: emits three events and writes a zip."""

    def run(run_id, request, options, run_dir, sink):
        run_dir.mkdir(parents=True, exist_ok=True)
        for seq, (stage, st, msg) in enumerate(
            [("queued", "started", "go"), ("gate", "succeeded", "checks passed"), ("done", status, "finished")]
        ):
            sink(Event(run_id=run_id, seq=seq, stage=stage, agent="system", status=st, message=msg,
                       detail={"contract_sha256": "abc"} if seq else {}))
        bundle = None
        if status == "succeeded":
            bundle = run_dir / "bundle.zip"
            with zipfile.ZipFile(bundle, "w") as z:
                z.writestr("app/README.md", "hi")
        return JobOutcome(status=status, bundle_path=str(bundle) if bundle else None, build_hash="b" * 64,
                          contract_sha256="abc")

    return run


def app_for(database_url, tmp_path, status="succeeded", **settings):
    return create_app(Settings(database_url=database_url, runs_dir=tmp_path, start_worker=False,
                               jwt_secret="test-secret-at-least-32-characters-long", **settings), pipeline=fake_pipeline(status))


def signed_in(client, email="ana@example.com", password="correct horse battery"):
    r = client.post("/auth/signup", json={"email": email, "password": password})
    assert r.status_code == 201, r.text
    return r.json()


def sse_events(text):
    out = []
    for block in text.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line and not line.startswith(":"))
        if lines.get("event") == "trace":
            out.append(json.loads(lines["data"]))
        elif lines.get("event") == "end":
            out.append({"end": json.loads(lines["data"])})
    return out


def test_submit_run_stream_and_download(database_url, tmp_path):
    app = app_for(database_url, tmp_path)
    with TestClient(app) as client:
        signed_in(client)
        r = client.post("/runs", json={"request": "Inventory tracker with items and quantities"})
        assert r.status_code == 201
        run_id = r.json()["id"]
        assert r.json()["status"] == "queued"

        assert app.state.worker.run_once() is True
        assert app.state.worker.run_once() is False  # queue empty

        run = client.get(f"/runs/{run_id}").json()
        assert run["status"] == "succeeded" and run["has_bundle"] and run["contract_sha256"] == "abc"

        stream = client.get(f"/runs/{run_id}/events")
        events = sse_events(stream.text)
        assert [e["seq"] for e in events[:-1]] == [0, 1, 2]
        assert events[-1] == {"end": {"status": "succeeded"}}

        resumed = sse_events(client.get(f"/runs/{run_id}/events?after=1").text)
        assert [e.get("seq") for e in resumed[:-1]] == [2]

        dl = client.get(f"/runs/{run_id}/bundle")
        assert dl.status_code == 200 and dl.headers["content-type"] == "application/zip"
        assert [r["id"] for r in client.get("/runs").json()] == [run_id]


def test_blocked_run_has_no_bundle(database_url, tmp_path):
    app = app_for(database_url, tmp_path, status="blocked")
    with TestClient(app) as client:
        signed_in(client)
        run_id = client.post("/runs", json={"request": "Inventory tracker with items and quantities"}).json()["id"]
        app.state.worker.run_once()
        assert client.get(f"/runs/{run_id}").json()["status"] == "blocked"
        assert client.get(f"/runs/{run_id}/bundle").status_code == 409


def test_input_validation(database_url, tmp_path):
    with TestClient(app_for(database_url, tmp_path)) as client:
        assert client.post("/runs", json={"request": "Inventory tracker app"}).status_code == 401
        signed_in(client)
        assert client.post("/runs", json={"request": "short"}).status_code == 422
        assert client.post("/runs", json={"request": "x" * 2001}).status_code == 422
        assert client.get("/runs/00000000-0000-0000-0000-000000000000").status_code == 404


def test_pipeline_crash_marks_run_failed(database_url, tmp_path):
    def boom(*a):
        raise RuntimeError("model unreachable")

    app = create_app(Settings(database_url=database_url, runs_dir=tmp_path, start_worker=False, jwt_secret="test-secret-at-least-32-characters-long"),
                     pipeline=boom)
    with TestClient(app) as client:
        signed_in(client)
        run_id = client.post("/runs", json={"request": "Inventory tracker with items and quantities"}).json()["id"]
        app.state.worker.run_once()
        run = client.get(f"/runs/{run_id}").json()
        assert run["status"] == "failed" and "model unreachable" in run["error"]


def test_model_selection_is_validated_persisted_and_passed_to_worker(database_url, tmp_path, monkeypatch):
    from svaga_platform import runs
    monkeypatch.setattr(runs, "model_catalog", lambda: {"models": ["model-a", "model-b"], "default": "model-a", "repair_models": ["repair-a"]})
    app = app_for(database_url, tmp_path)
    with TestClient(app) as client:
        assert client.get("/runs/models").status_code == 401
        signed_in(client)
        assert client.get("/runs/models").json()["models"] == ["model-a", "model-b"]
        assert client.post("/runs", json={"request": "Build an inventory tracker", "generation_model": "unknown"}).status_code == 422
        r = client.post("/runs", json={"request": "Build an inventory tracker", "generation_model": "model-b", "repair_model": "repair-a", "fallback_model": "model-a"})
        assert r.status_code == 201
        assert r.json()["generation_model"] == "model-b"
        assert r.json()["repair_model"] == "repair-a"
        assert r.json()["fallback_model"] == "model-a"
        assert client.get("/runs/" + r.json()["id"]).json()["generation_model"] == "model-b"
        observed = []
        original = app.state.worker.workers[0].pipeline
        def capture(run_id, request, options, run_dir, sink):
            observed.append((options["generation_model"], options["repair_model"], options["fallback_model"]))
            return original(run_id, request, options, run_dir, sink)
        app.state.worker.workers[0].pipeline = capture
        assert app.state.worker.run_once()
        assert observed == [("model-b", "repair-a", "model-a")]



def test_hybrid_run_repairs_typescript_with_its_builder_model(database_url, tmp_path, monkeypatch):
    from svaga_platform import runs
    hybrid = "hybrid:gpt-5.4-mini+svaga-qwen3-coder:30b"
    monkeypatch.setattr(runs, "model_catalog", lambda: {"models": [hybrid, "svaga-qwen3-coder:30b"], "default": hybrid, "repair_models": ["repair-a"]})
    app = app_for(database_url, tmp_path)
    with TestClient(app) as client:
        signed_in(client)
        r = client.post("/runs", json={"request": "Build an inventory tracker", "generation_model": hybrid, "repair_model": "repair-a"})
        assert r.status_code == 201
        assert (r.json()["generation_model"], r.json()["fallback_model"]) == (hybrid, "svaga-qwen3-coder:30b")
        same = client.post("/runs", json={"request": "Build an inventory tracker", "generation_model": hybrid, "fallback_model": hybrid})
        assert same.status_code == 201 and same.json()["fallback_model"] == "svaga-qwen3-coder:30b"
        bad = client.post("/runs", json={"request": "Build an inventory tracker", "generation_model": "svaga-qwen3-coder:30b", "fallback_model": hybrid})
        assert bad.status_code == 422
