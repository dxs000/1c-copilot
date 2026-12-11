"""Минимальные функции для проектов и WorkItem.

Только создание и список. Без агента, API и веба.
Использует открытое подключение psycopg (например, GraphStore.conn).
"""

from __future__ import annotations

from typing import Any

from psycopg.rows import dict_row


def create_project(conn, project: str, title: str, description: str | None = None,
                   created_by: str = "operator", source_issue_id: int | None = None) -> dict[str, Any]:
    """Создать проект. Возвращает созданную строку."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """INSERT INTO projects (project, title, description, created_by, source_issue_id)
               VALUES (%s, %s, %s, %s, %s) RETURNING *""",
            (project, title, description, created_by, source_issue_id),
        )
        row = cur.fetchone()
    conn.commit()
    return dict(row)


def list_projects(conn, project: str, status: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
    """Список проектов."""
    where = ["project = %s"]
    params: list[Any] = [project]
    if status:
        where.append("status = %s")
        params.append(status)
    params.append(limit)
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            f"SELECT * FROM projects WHERE {' AND '.join(where)} ORDER BY id DESC LIMIT %s",
            params,
        )
        rows = cur.fetchall()
    conn.commit()
    return [dict(r) for r in rows]


def create_work_item(conn, title: str, description: str, parent_task_id: int | None = None,
                     priority: str = "medium", created_by: str = "ai",
                     source_type: str | None = None, source_id: str | None = None) -> dict[str, Any]:
    """Создать WorkItem. estimated_time фиксировано в схеме (20)."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """INSERT INTO work_items
               (parent_task_id, title, description, priority, created_by, source_type, source_id)
               VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING *""",
            (parent_task_id, title, description, priority, created_by, source_type, source_id),
        )
        row = cur.fetchone()
    conn.commit()
    return dict(row)


def list_work_items(conn, status: str | None = None, priority: str | None = None,
                    limit: int = 200) -> list[dict[str, Any]]:
    """Список WorkItem (общая очередь)."""
    where = ["TRUE"]
    params: list[Any] = []
    if status:
        where.append("status = %s")
        params.append(status)
    if priority:
        where.append("priority = %s")
        params.append(priority)
    params.append(limit)
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            f"SELECT * FROM work_items WHERE {' AND '.join(where)} ORDER BY id DESC LIMIT %s",
            params,
        )
        rows = cur.fetchall()
    conn.commit()
    return [dict(r) for r in rows]
