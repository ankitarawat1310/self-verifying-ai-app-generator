from .db import get_conn


def list_tasks() -> list[dict]:
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, title, description, priority, completed, created_at "
                "FROM tasks "
                "ORDER BY id DESC"
            )
            return cur.fetchall()


def get_task(id: int) -> dict | None:
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, title, description, priority, completed, created_at "
                "FROM tasks "
                "WHERE id = %s",
                (id,),
            )
            return cur.fetchone()


def create_task(data: dict) -> dict:
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO tasks (title, description, priority, completed) "
                "VALUES (%s, %s, %s, %s) "
                "RETURNING id, title, description, priority, completed, created_at",
                (
                    data["title"],
                    data.get("description"),
                    data["priority"],
                    data["completed"],
                ),
            )
            return cur.fetchone()


def update_task(id: int, data: dict) -> dict | None:
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE tasks "
                "SET title = %s, description = %s, priority = %s, completed = %s "
                "WHERE id = %s "
                "RETURNING id, title, description, priority, completed, created_at",
                (
                    data["title"],
                    data.get("description"),
                    data["priority"],
                    data["completed"],
                    id,
                ),
            )
            return cur.fetchone()


def delete_task(id: int) -> bool:
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM tasks "
                "WHERE id = %s",
                (id,),
            )
            return cur.rowcount > 0
