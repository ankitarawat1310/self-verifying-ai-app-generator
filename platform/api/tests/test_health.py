from fastapi.testclient import TestClient

from svaga_platform.main import create_app
from svaga_platform.settings import Settings


def test_health_and_schema(database_url, tmp_path):
    app = create_app(Settings(database_url=database_url, runs_dir=tmp_path, start_worker=False,
                              jwt_secret="test-secret-at-least-32-characters-long"))
    with TestClient(app) as client:
        r = client.get("/health")
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "ok" and body["database"] is True and body["workers_alive"] is None
        with app.state.db.pool.connection() as conn:
            tables = {row["tablename"] for row in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname='public'")}
            users = conn.execute("SELECT count(*) AS n FROM users").fetchone()["n"]
    assert {"users", "runs", "events", "login_attempts"} <= tables
    assert users == 1  # only the password-less demo user from the MVP schema


def test_schema_upgrade_is_idempotent(database_url, tmp_path):
    settings = Settings(database_url=database_url, runs_dir=tmp_path, start_worker=False,
                        jwt_secret="test-secret-at-least-32-characters-long")
    for _ in range(2):
        with TestClient(create_app(settings)) as client:
            assert client.get("/health").status_code == 200
