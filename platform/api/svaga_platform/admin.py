"""Admin pages: usage and model metrics. Admins see counts and timings, never other users' requests,
traces or bundles (plan DMP: admins see usage only)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from .auth import require_admin

router = APIRouter(prefix="/admin", tags=["admin"])


@router.get("/usage")
def usage(request: Request, _: dict = Depends(require_admin)) -> dict:
    with request.app.state.db.pool.connection() as conn:
        totals = conn.execute(
            """SELECT count(*) AS runs,
                      count(*) FILTER (WHERE status = 'succeeded') AS succeeded,
                      count(*) FILTER (WHERE status = 'blocked') AS blocked,
                      count(*) FILTER (WHERE status = 'failed') AS failed,
                      count(*) FILTER (WHERE status IN ('cancelled', 'timed_out')) AS stopped,
                      count(*) FILTER (WHERE status IN ('queued', 'running')) AS active,
                      round(avg(extract(epoch FROM finished_at - started_at))::numeric, 1) AS mean_seconds,
                      round(avg(repair_rounds)::numeric, 2) AS mean_repair_rounds
               FROM runs""").fetchone()
        users = conn.execute(
            """SELECT u.id, u.email, u.role, u.created_at, count(r.id) AS runs,
                      count(r.id) FILTER (WHERE r.status = 'succeeded') AS succeeded,
                      max(r.created_at) AS last_run
               FROM users u LEFT JOIN runs r ON r.user_id = u.id
               GROUP BY u.id ORDER BY runs DESC, u.id LIMIT 200""").fetchall()
        daily = conn.execute(
            """SELECT date_trunc('day', created_at)::date AS day, count(*) AS runs,
                      count(*) FILTER (WHERE status = 'succeeded') AS succeeded
               FROM runs WHERE created_at > now() - interval '30 days' GROUP BY 1 ORDER BY 1""").fetchall()
    return {"totals": totals, "users": users, "daily": daily}


@router.get("/models")
def models(request: Request, _: dict = Depends(require_admin)) -> dict:
    """Per agent and model: calls, tokens, failures; gate checks: pass rate; repairs: success rate."""
    with request.app.state.db.pool.connection() as conn:
        agents = conn.execute(
            """SELECT payload->>'agent' AS agent, coalesce(payload->>'model', '-') AS model,
                      count(*) FILTER (WHERE payload->>'status' IN ('succeeded', 'failed')) AS calls,
                      count(*) FILTER (WHERE payload->>'status' = 'failed') AS failed,
                      coalesce(sum((payload->>'tokens')::int), 0) AS tokens
               FROM events WHERE payload->>'status' IN ('succeeded', 'failed', 'blocked')
                 AND payload->>'agent' NOT IN ('system')
               GROUP BY 1, 2 ORDER BY calls DESC""").fetchall()
        checks = conn.execute(
            """SELECT c->>'name' AS check, count(*) AS runs,
                      count(*) FILTER (WHERE (c->>'passed')::boolean) AS passed
               FROM events, jsonb_array_elements(payload->'detail'->'checks') AS c
               WHERE payload->>'stage' = 'gate' AND payload->>'status' IN ('succeeded', 'failed')
               GROUP BY 1 ORDER BY 1""").fetchall()
        triage = conn.execute(
            """SELECT payload->'detail'->>'class' AS class, count(*) AS n FROM events
               WHERE payload->>'stage' = 'triage' GROUP BY 1 ORDER BY n DESC""").fetchall()
        repairs = conn.execute(
            """SELECT payload->>'status' AS status, coalesce(payload->>'model', '-') AS model, count(*) AS n
               FROM events WHERE payload->>'stage' = 'repair' AND payload->>'status' <> 'started'
               GROUP BY 1, 2 ORDER BY n DESC""").fetchall()
    return {"agents": agents, "gate_checks": checks, "triage": triage, "repairs": repairs}
