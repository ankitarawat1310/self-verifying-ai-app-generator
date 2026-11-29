"""Tests need a real Postgres. Set SVAGA_TEST_DATABASE_URL to a server you can create databases on,
for example postgresql://svaga:svaga@localhost:5432/postgres (docker run -p 5432:5432 postgres:16)."""

import os
import uuid

import psycopg
import pytest


@pytest.fixture()
def database_url():
    admin_url = os.environ.get("SVAGA_TEST_DATABASE_URL")
    if not admin_url:
        pytest.skip("SVAGA_TEST_DATABASE_URL not set")
    name = f"svaga_test_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(admin_url, autocommit=True) as conn:
        conn.execute(f"CREATE DATABASE {name}")
    base, _, _ = admin_url.rpartition("/")
    yield f"{base}/{name}"
    with psycopg.connect(admin_url, autocommit=True) as conn:
        conn.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
