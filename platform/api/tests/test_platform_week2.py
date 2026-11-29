"""Week 2-3 platform features: accounts and roles, per-user isolation, rate limits, cancel, timeout,
restart-safe leases, admin usage, live preview, run deletion."""

import threading
import time
import zipfile

from fastapi.testclient import TestClient
from test_runs import app_for, fake_pipeline, signed_in

from svaga_contracts import Event
from svaga_platform.auth import hash_password, verify_password
from svaga_platform.main import create_app
from svaga_platform.preview import OVERRIDE, PreviewManager, unpack
from svaga_platform.settings import Settings
from svaga_platform.worker import JobOutcome, Worker, recover_expired

REQ = {"request": "Inventory tracker with items and quantities"}


def test_passwords_are_hashed_with_scrypt():
    h = hash_password("correct horse battery")
    assert h.startswith("scrypt$") and "correct" not in h
    assert verify_password("correct horse battery", h) and not verify_password("wrong", h)
    assert not verify_password("x", None)


def test_signup_login_logout_and_validation(database_url, tmp_path):
    with TestClient(app_for(database_url, tmp_path)) as client:
        assert client.post("/auth/signup", json={"email": "not-an-email", "password": "long enough pw"}).status_code == 422
        assert client.post("/auth/signup", json={"email": "a@example.com", "password": "short"}).status_code == 422
        signed_in(client, "a@example.com")
        assert client.post("/auth/signup", json={"email": "A@example.com", "password": "another long one"}).status_code == 409
        assert client.get("/auth/me").json()["email"] == "a@example.com"
        client.post("/auth/logout")
        assert client.get("/auth/me").status_code == 401
        assert client.post("/auth/login", json={"email": "a@example.com", "password": "bad"}).status_code == 401
        r = client.post("/auth/login", json={"email": "a@example.com", "password": "correct horse battery"})
        token = r.json()["access_token"]
        client.cookies.clear()
        assert client.get("/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 200


def test_login_attempts_are_limited(database_url, tmp_path):
    with TestClient(app_for(database_url, tmp_path, login_failures_per_15min=3)) as client:
        signed_in(client, "b@example.com")
        for _ in range(3):
            assert client.post("/auth/login", json={"email": "b@example.com", "password": "nope"}).status_code == 401
        r = client.post("/auth/login", json={"email": "b@example.com", "password": "correct horse battery"})
        assert r.status_code == 429


def test_runs_are_private_to_their_owner(database_url, tmp_path):
    app = app_for(database_url, tmp_path)
    with TestClient(app) as alice, TestClient(app) as bob:
        signed_in(alice, "alice@example.com")
        signed_in(bob, "bob@example.com")
        run_id = alice.post("/runs", json=REQ).json()["id"]
        app.state.worker.run_once()
        assert bob.get(f"/runs/{run_id}").status_code == 404
        assert bob.get(f"/runs/{run_id}/bundle").status_code == 404
        assert bob.get(f"/runs/{run_id}/events").status_code == 404
        assert bob.post(f"/runs/{run_id}/cancel").status_code == 404
        assert bob.delete(f"/runs/{run_id}").status_code == 404
        assert bob.get(f"/runs/{run_id}/preview").status_code == 404
        assert bob.post(f"/runs/{run_id}/preview").status_code == 404
        assert bob.delete(f"/runs/{run_id}/preview").status_code == 404
        assert bob.get("/runs").json() == []
        assert alice.get(f"/runs/{run_id}/bundle").status_code == 200


def test_run_submission_rate_limits(database_url, tmp_path):
    with TestClient(app_for(database_url, tmp_path, runs_per_hour=3, max_active_runs=2)) as client:
        signed_in(client)
        assert client.post("/runs", json=REQ).status_code == 201
        assert client.post("/runs", json=REQ).status_code == 201
        r = client.post("/runs", json=REQ)
        assert r.status_code == 429 and "queued or running" in r.json()["detail"]


def test_cancel_queued_and_running_runs(database_url, tmp_path):
    started = threading.Event()

    def slow(run_id, request, options, run_dir, sink):
        sink(Event(run_id=run_id, seq=0, stage="queued", agent="system", status="started", message="go"))
        started.set()
        for i in range(1, 200):
            time.sleep(0.05)
            sink(Event(run_id=run_id, seq=i, stage="architect", agent="architect", status="progress", message="."))
        return JobOutcome(status="succeeded")

    app = create_app(Settings(database_url=database_url, runs_dir=tmp_path, start_worker=False, jwt_secret="test-secret-at-least-32-characters-long",
                              lease_seconds=3), pipeline=slow)
    with TestClient(app) as client:
        signed_in(client)
        queued = client.post("/runs", json=REQ).json()["id"]
        r = client.post(f"/runs/{queued}/cancel")
        assert r.json()["status"] == "cancelled"
        assert client.post(f"/runs/{queued}/cancel").status_code == 409

        running = client.post("/runs", json=REQ).json()["id"]
        t = threading.Thread(target=app.state.worker.run_once)
        t.start()
        assert started.wait(5)
        client.post(f"/runs/{running}/cancel")
        t.join(15)
        run = client.get(f"/runs/{running}").json()
        assert run["status"] == "cancelled" and run["error"] == "Cancelled by the user"


def test_run_timeout(database_url, tmp_path):
    def slow(run_id, request, options, run_dir, sink):
        for i in range(100):
            time.sleep(0.05)
            sink(Event(run_id=run_id, seq=i, stage="architect", agent="architect", status="progress", message="."))
        return JobOutcome(status="succeeded")

    app = create_app(Settings(database_url=database_url, runs_dir=tmp_path, start_worker=False, jwt_secret="test-secret-at-least-32-characters-long",
                              run_timeout_seconds=1), pipeline=slow)
    with TestClient(app) as client:
        signed_in(client)
        run_id = client.post("/runs", json=REQ).json()["id"]
        app.state.worker.run_once()
        assert client.get(f"/runs/{run_id}").json()["status"] == "timed_out"


def test_runs_survive_a_worker_that_stopped(database_url, tmp_path):
    app = app_for(database_url, tmp_path)
    with TestClient(app) as client:
        signed_in(client)
        run_id = client.post("/runs", json=REQ).json()["id"]
        db = app.state.db
        # a worker claimed the run, wrote an event, then the platform stopped: its lease expires
        with db.pool.connection() as conn:
            conn.execute("UPDATE runs SET status='running', worker_id='dead', attempts=1, "
                         "lease_until = now() - interval '1 second' WHERE id = %s", (run_id,))
            conn.execute("INSERT INTO events (run_id, seq, payload) VALUES (%s, 0, '{}')", (run_id,))
        assert recover_expired(db, max_attempts=2) == 1
        assert client.get(f"/runs/{run_id}").json()["status"] == "queued"
        w = Worker(db, tmp_path, fake_pipeline(), max_attempts=2)
        assert w.run_once()
        run = client.get(f"/runs/{run_id}").json()
        assert run["status"] == "succeeded" and run["attempts"] == 2
        # a run that keeps losing its worker is failed with a reason after max_attempts
        other = client.post("/runs", json=REQ).json()["id"]
        with db.pool.connection() as conn:
            conn.execute("UPDATE runs SET status='running', attempts=2, lease_until = now() - interval '1 second' "
                         "WHERE id = %s", (other,))
        recover_expired(db, max_attempts=2)
        assert "giving up" in client.get(f"/runs/{other}").json()["error"]


def test_admin_sees_usage_but_not_requests(database_url, tmp_path):
    app = app_for(database_url, tmp_path, admin_email="admin@example.com", admin_password="admin password 1")
    with TestClient(app) as user, TestClient(app) as admin:
        signed_in(user, "u@example.com")
        assert user.get("/admin/usage").status_code == 403
        run_id = user.post("/runs", json=REQ).json()["id"]
        app.state.worker.run_once()
        assert admin.post("/auth/login", json={"email": "admin@example.com", "password": "admin password 1"}).status_code == 200
        usage = admin.get("/admin/usage").json()
        assert usage["totals"]["runs"] == 1 and usage["totals"]["succeeded"] == 1
        assert "Inventory" not in str(usage)
        assert admin.get(f"/runs/{run_id}").status_code == 404  # admins see usage only
        models = admin.get("/admin/models").json()
        assert {"agents", "gate_checks", "triage", "repairs"} <= set(models)


def test_delete_run_removes_trace_and_bundle(database_url, tmp_path):
    app = app_for(database_url, tmp_path)
    with TestClient(app) as client:
        signed_in(client)
        run_id = client.post("/runs", json=REQ).json()["id"]
        app.state.worker.run_once()
        assert (tmp_path / run_id / "bundle.zip").exists()
        assert client.delete(f"/runs/{run_id}").status_code == 204
        assert client.get(f"/runs/{run_id}").status_code == 404
        assert not (tmp_path / run_id).exists()


def test_health_and_metrics(database_url, tmp_path):
    with TestClient(app_for(database_url, tmp_path)) as client:
        assert client.get("/health").json()["database"] is True
        assert "svaga_workers_alive" in client.get("/metrics").text
        assert client.get("/docs").status_code == 200


# ---- live preview -----------------------------------------------------------------------------------

def _bundle(path):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("inventory-tracker/docker-compose.yml", "services: {}\n")
    return path


def test_preview_isolation_override_and_lifecycle(tmp_path):
    calls = []

    class Done:
        returncode, stdout, stderr = 0, "", ""

    def runner(cmd, **kw):
        calls.append(cmd)
        return Done()

    assert "internal: true" in OVERRIDE and "!override" in OVERRIDE and "mem_limit" in OVERRIDE
    mgr = PreviewManager(tmp_path / "previews", minutes=1, runner=runner)
    p = mgr.start("12345678-aaaa", _bundle(tmp_path / "b.zip"))
    for _ in range(50):
        if p.status == "running":
            break
        time.sleep(0.05)
    assert p.status == "running" and p.url.endswith(f":{p.port}/")
    override = (p.app_dir / "compose.preview.yml").read_text()
    assert f"127.0.0.1:{p.port}:8080" in override
    assert any("up" in c and "--wait" in c for c in calls)
    p.expires_at = time.time() - 1
    mgr.reap()
    assert p.status == "stopped" and any("down" in c for c in calls)


def test_unpack_rejects_unsafe_paths(tmp_path):
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("../evil.txt", "x")
    try:
        unpack(bad, tmp_path / "out")
        raise AssertionError("should have refused")
    except ValueError as e:
        assert "unsafe" in str(e)


def test_preview_endpoints_need_a_passing_run(database_url, tmp_path):
    app = app_for(database_url, tmp_path, status="blocked", preview_enabled=True)
    with TestClient(app) as client:
        signed_in(client)
        run_id = client.post("/runs", json=REQ).json()["id"]
        app.state.worker.run_once()
        assert client.post(f"/runs/{run_id}/preview").status_code == 409
        assert client.get(f"/runs/{run_id}/preview").json()["status"] == "none"
