"""Per-user and per-account limits, kept in Postgres so they hold across workers and restarts."""

from __future__ import annotations

from fastapi import HTTPException


def check_run_submission(db, user_id: int, settings) -> None:
    with db.pool.connection() as conn:
        recent = conn.execute(
            "SELECT count(*) AS n FROM runs WHERE user_id = %s AND created_at > now() - interval '1 hour'",
            (user_id,)).fetchone()["n"]
        active = conn.execute(
            "SELECT count(*) AS n FROM runs WHERE user_id = %s AND status IN ('queued', 'running')",
            (user_id,)).fetchone()["n"]
    if recent >= settings.runs_per_hour:
        raise HTTPException(429, f"Limit reached: {settings.runs_per_hour} runs per hour. Try again later.")
    if active >= settings.max_active_runs:
        raise HTTPException(429, f"You already have {active} runs queued or running; wait for one to finish.")


def check_login(db, email: str, settings) -> None:
    with db.pool.connection() as conn:
        fails = conn.execute(
            "SELECT count(*) AS n FROM login_attempts WHERE email = %s AND NOT ok "
            "AND at > now() - interval '15 minutes'", (email,)).fetchone()["n"]
    if fails >= settings.login_failures_per_15min:
        raise HTTPException(429, "Too many failed sign-ins for this account. Wait 15 minutes.")


def record_login(db, email: str, ok: bool) -> None:
    with db.pool.connection() as conn:
        conn.execute("INSERT INTO login_attempts (email, ok) VALUES (%s, %s)", (email, ok))
        conn.execute("DELETE FROM login_attempts WHERE at < now() - interval '1 day'")
