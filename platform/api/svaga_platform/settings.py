"""Settings from environment variables. Secrets never live in code (see .env.example)."""

from __future__ import annotations

import logging
import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path


def _env_int(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


def _jwt_secret() -> str:
    s = os.environ.get("SVAGA_JWT_SECRET")
    if s:
        return s
    logging.getLogger("svaga").warning("SVAGA_JWT_SECRET is not set: using a random secret, sessions end on restart")
    return secrets.token_urlsafe(48)


@dataclass(frozen=True)
class Settings:
    database_url: str = field(
        default_factory=lambda: os.environ.get(
            "SVAGA_DATABASE_URL", "postgresql://svaga:svaga@localhost:5432/svaga_platform"
        )
    )
    runs_dir: Path = field(default_factory=lambda: Path(os.environ.get("SVAGA_RUNS_DIR", "runs")).resolve())
    cors_origins: tuple[str, ...] = field(
        default_factory=lambda: tuple(
            o.strip() for o in os.environ.get("SVAGA_CORS_ORIGINS", "http://localhost:3000").split(",") if o.strip()
        )
    )
    start_worker: bool = field(default_factory=lambda: os.environ.get("SVAGA_START_WORKER", "1") == "1")
    workers: int = field(default_factory=lambda: _env_int("SVAGA_WORKERS", 1))
    max_request_chars: int = 2000
    # sessions
    jwt_secret: str = field(default_factory=_jwt_secret)
    session_hours: int = field(default_factory=lambda: _env_int("SVAGA_SESSION_HOURS", 12))
    cookie_secure: bool = field(default_factory=lambda: os.environ.get("SVAGA_COOKIE_SECURE", "0") == "1")
    allow_signup: bool = field(default_factory=lambda: os.environ.get("SVAGA_ALLOW_SIGNUP", "1") == "1")
    admin_email: str | None = field(default_factory=lambda: os.environ.get("SVAGA_ADMIN_EMAIL"))
    admin_password: str | None = field(default_factory=lambda: os.environ.get("SVAGA_ADMIN_PASSWORD"))
    # limits
    runs_per_hour: int = field(default_factory=lambda: _env_int("SVAGA_RUNS_PER_HOUR", 10))
    max_active_runs: int = field(default_factory=lambda: _env_int("SVAGA_MAX_ACTIVE_RUNS", 2))
    login_failures_per_15min: int = field(default_factory=lambda: _env_int("SVAGA_LOGIN_FAILURES", 10))
    # job queue
    lease_seconds: int = field(default_factory=lambda: _env_int("SVAGA_LEASE_SECONDS", 60))
    run_timeout_seconds: int = field(default_factory=lambda: _env_int("SVAGA_RUN_TIMEOUT_SECONDS", 3600))
    max_attempts: int = field(default_factory=lambda: _env_int("SVAGA_MAX_ATTEMPTS", 2))
    # live preview of a finished app
    preview_enabled: bool = field(default_factory=lambda: os.environ.get("SVAGA_PREVIEW", "0") == "1")
    preview_minutes: int = field(default_factory=lambda: _env_int("SVAGA_PREVIEW_MINUTES", 20))
    preview_host: str = field(default_factory=lambda: os.environ.get("SVAGA_PREVIEW_HOST", "localhost"))


def get_settings() -> Settings:
    return Settings()
