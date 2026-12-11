"""Минимальные функции для проектов, Epic, Task/Subtask, WorkItem,
Research Task и Recurring Task.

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


def create_epic(conn, project_id: int, title: str, description: str | None = None,
                created_by: str = "operator") -> dict[str, Any]:
    """Создать Epic."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """INSERT INTO epics (project_id, title, description, created_by)
               VALUES (%s, %s, %s, %s) RETURNING *""",
            (project_id, title, description, created_by),
        )
        row = cur.fetchone()
    conn.commit()
    return dict(row)


def list_epics(conn, project_id: int, status: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
    """Список Epic проекта."""
    where = ["project_id = %s"]
    params: list[Any] = [project_id]
    if status:
        where.append("status = %s")
        params.append(status)
    params.append(limit)
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            f"SELECT * FROM epics WHERE {' AND '.join(where)} ORDER BY id DESC LIMIT %s",
            params,
        )
        rows = cur.fetchall()
    conn.commit()
    return [dict(r) for r in rows]


def create_task(conn, epic_id: int, title: str, description: str | None = None,
                parent_id: int | None = None, kind: str = "task",
                created_by: str = "ai") -> dict[str, Any]:
    """Создать Task или Subtask.

    parent_id=None и kind='task' — задача верхнего уровня.
    parent_id=задан и kind='subtask' — подзадача.
    """
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """INSERT INTO tasks (epic_id, parent_id, kind, title, description, created_by)
               VALUES (%s, %s, %s, %s, %s, %s) RETURNING *""",
            (epic_id, parent_id, kind, title, description, created_by),
        )
        row = cur.fetchone()
    conn.commit()
    return dict(row)


def list_tasks(conn, epic_id: int | None = None, parent_id: int | None = None,
               kind: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
    """Список Task/Subtask."""
    where = ["TRUE"]
    params: list[Any] = []
    if epic_id is not None:
        where.append("epic_id = %s")
        params.append(epic_id)
    if parent_id is not None:
        where.append("parent_id = %s")
        params.append(parent_id)
    if kind:
        where.append("kind = %s")
        params.append(kind)
    params.append(limit)
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            f"SELECT * FROM tasks WHERE {' AND '.join(where)} ORDER BY id DESC LIMIT %s",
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


def create_research_task(conn, title: str, question: str, parent_id: int | None = None,
                         created_by: str = "ai") -> dict[str, Any]:
    """Создать Research Task."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """INSERT INTO research_tasks (parent_id, title, question, created_by)
               VALUES (%s, %s, %s, %s) RETURNING *""",
            (parent_id, title, question, created_by),
        )
        row = cur.fetchone()
    conn.commit()
    return dict(row)


def list_research_tasks(conn, status: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
    """Список Research Task."""
    where = ["TRUE"]
    params: list[Any] = []
    if status:
        where.append("status = %s")
        params.append(status)
    params.append(limit)
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            f"SELECT * FROM research_tasks WHERE {' AND '.join(where)} ORDER BY id DESC LIMIT %s",
            params,
        )
        rows = cur.fetchall()
    conn.commit()
    return [dict(r) for r in rows]


def create_recurring_task(conn, title: str, schedule: str, description: str | None = None,
                          infra_ref: str | None = None, condition: str = "on_deviation",
                          created_by: str = "ai") -> dict[str, Any]:
    """Создать Recurring Task."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """INSERT INTO recurring_tasks
               (title, description, schedule, infra_ref, condition, created_by)
               VALUES (%s, %s, %s, %s, %s, %s) RETURNING *""",
            (title, description, schedule, infra_ref, condition, created_by),
        )
        row = cur.fetchone()
    conn.commit()
    return dict(row)


def list_recurring_tasks(conn, status: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
    """Список Recurring Task."""
    where = ["TRUE"]
    params: list[Any] = []
    if status:
        where.append("status = %s")
        params.append(status)
    params.append(limit)
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            f"SELECT * FROM recurring_tasks WHERE {' AND '.join(where)} ORDER BY id DESC LIMIT %s",
            params,
        )
        rows = cur.fetchall()
    conn.commit()
    return [dict(r) for r in rows]
