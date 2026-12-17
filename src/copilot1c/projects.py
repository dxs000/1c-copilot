"""Минимальные функции для проектов, Epic, Task/Subtask, WorkItem,
Research Task и Recurring Task.

Создание, список, получение по id и базовые обновления.
Без агента, API и веба. Использует открытое подключение psycopg.
"""

from __future__ import annotations

from typing import Any

from psycopg.rows import dict_row


def _get(conn, table: str, id_: int) -> dict[str, Any] | None:
    """Общий get по id."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(f"SELECT * FROM {table} WHERE id = %s", (id_,))
        row = cur.fetchone()
    conn.commit()
    return dict(row) if row else None


def create_project(conn, project: str, title: str, description: str | None = None,
                   created_by: str = "operator", source_issue_id: int | None = None,
                   priority: str = "medium") -> dict[str, Any]:
    """Создать проект. Возвращает созданную строку."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """INSERT INTO projects (project, title, description, created_by, source_issue_id, priority)
               VALUES (%s, %s, %s, %s, %s, %s) RETURNING *""",
            (project, title, description, created_by, source_issue_id, priority),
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


def get_project(conn, project_id: int) -> dict[str, Any] | None:
    return _get(conn, "projects", project_id)


def update_project_status(conn, project_id: int, status: str) -> dict[str, Any] | None:
    """Сменить статус проекта."""
    allowed = {"active", "archived", "done"}
    if status not in allowed:
        raise ValueError(f"Недопустимый статус: {status}. Допустимо: {', '.join(sorted(allowed))}")
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """UPDATE projects SET status = %s, updated_at = now()
               WHERE id = %s RETURNING *""",
            (status, project_id),
        )
        row = cur.fetchone()
    conn.commit()
    return dict(row) if row else None


def update_project_priority(conn, project_id: int, priority: str) -> dict[str, Any] | None:
    """Сменить приоритет проекта. Возвращает обновлённую строку или None."""
    allowed = {"low", "medium", "high", "critical"}
    if priority not in allowed:
        raise ValueError(f"Недопустимый приоритет: {priority}. Допустимо: {', '.join(sorted(allowed))}")
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """UPDATE projects SET priority = %s, updated_at = now()
               WHERE id = %s RETURNING *""",
            (priority, project_id),
        )
        row = cur.fetchone()
    conn.commit()
    return dict(row) if row else None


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


def get_epic(conn, epic_id: int) -> dict[str, Any] | None:
    return _get(conn, "epics", epic_id)


def update_epic_status(conn, epic_id: int, status: str) -> dict[str, Any] | None:
    """Сменить статус Epic."""
    allowed = {"open", "in_progress", "done", "cancelled"}
    if status not in allowed:
        raise ValueError(f"Недопустимый статус: {status}. Допустимо: {', '.join(sorted(allowed))}")
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """UPDATE epics SET status = %s, updated_at = now()
               WHERE id = %s RETURNING *""",
            (status, epic_id),
        )
        row = cur.fetchone()
    conn.commit()
    return dict(row) if row else None


def set_epic_result(conn, epic_id: int, result: str) -> dict[str, Any] | None:
    """Записать result у Epic. Возвращает обновлённую строку или None."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """UPDATE epics SET result = %s, updated_at = now()
               WHERE id = %s RETURNING *""",
            (result, epic_id),
        )
        row = cur.fetchone()
    conn.commit()
    return dict(row) if row else None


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


def get_task(conn, task_id: int) -> dict[str, Any] | None:
    return _get(conn, "tasks", task_id)


def update_task_status(conn, task_id: int, status: str) -> dict[str, Any] | None:
    """Сменить статус Task/Subtask."""
    allowed = {"open", "in_progress", "done", "blocked", "cancelled"}
    if status not in allowed:
        raise ValueError(f"Недопустимый статус: {status}. Допустимо: {', '.join(sorted(allowed))}")
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """UPDATE tasks SET status = %s, updated_at = now()
               WHERE id = %s RETURNING *""",
            (status, task_id),
        )
        row = cur.fetchone()
    conn.commit()
    return dict(row) if row else None


def set_task_result(conn, task_id: int, result: str) -> dict[str, Any] | None:
    """Записать result у Task/Subtask. Возвращает обновлённую строку или None."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """UPDATE tasks SET result = %s, updated_at = now()
               WHERE id = %s RETURNING *""",
            (result, task_id),
        )
        row = cur.fetchone()
    conn.commit()
    return dict(row) if row else None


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


def get_work_item(conn, work_item_id: int) -> dict[str, Any] | None:
    return _get(conn, "work_items", work_item_id)


def update_work_item_status(conn, work_item_id: int, status: str) -> dict[str, Any] | None:
    """Сменить статус WorkItem. Возвращает обновлённую строку или None, если не найден.
    Если статус стал 'done' — разблокирует зависимые WorkItem, у которых все depends_on теперь done
    (переводит их из blocked в ready). В возвращаемом dict добавляет ключ '_unblocked' со списком id."""
    allowed = {"ready", "in_progress", "done", "blocked"}
    if status not in allowed:
        raise ValueError(f"Недопустимый статус: {status}. Допустимо: {', '.join(sorted(allowed))}")
    unblocked: list[int] = []
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT status FROM work_items WHERE id = %s", (work_item_id,))
        old_row = cur.fetchone()
        old_status = old_row["status"] if old_row else None
        cur.execute(
            """UPDATE work_items SET status = %s, updated_at = now()
               WHERE id = %s RETURNING *""",
            (status, work_item_id),
        )
        row = cur.fetchone()
        if row and old_status != status:
            cur.execute(
                """INSERT INTO work_item_events (work_item_id, event_type, old_value, new_value, created_by)
                   VALUES (%s, 'status_change', %s, %s, 'system')""",
                (work_item_id, old_status, status),
            )
        if row and status == "done":
            cur.execute(
                """SELECT id, depends_on FROM work_items
                   WHERE status = 'blocked' AND %s = ANY(depends_on)""",
                (work_item_id,),
            )
            candidates = cur.fetchall()
            for cand in candidates:
                deps = cand["depends_on"] or []
                if not deps:
                    continue
                cur.execute(
                    "SELECT id FROM work_items WHERE id = ANY(%s) AND status = 'done'",
                    (deps,),
                )
                done_ids = {r["id"] for r in cur.fetchall()}
                if set(deps) <= done_ids:
                    cur.execute(
                        """UPDATE work_items SET status = 'ready', updated_at = now()
                           WHERE id = %s AND status = 'blocked' RETURNING id""",
                        (cand["id"],),
                    )
                    if cur.fetchone():
                        unblocked.append(cand["id"])
    conn.commit()
    if row:
        result = dict(row)
        result["_unblocked"] = unblocked
        return result
    return None


def set_work_item_result(conn, work_item_id: int, result: str | None = None,
                         notes: str | None = None) -> dict[str, Any] | None:
    """Записать result и/или notes у WorkItem. Возвращает обновлённую строку или None.
    Пишет событие в work_item_events."""
    sets = []
    params: list[Any] = []
    if result is not None:
        sets.append("result = %s")
        params.append(result)
    if notes is not None:
        sets.append("notes = %s")
        params.append(notes)
    if not sets:
        raise ValueError("Нужно указать result и/или notes")
    sets.append("updated_at = now()")
    params.append(work_item_id)
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            f"UPDATE work_items SET {', '.join(sets)} WHERE id = %s RETURNING *",
            params,
        )
        row = cur.fetchone()
        if row and result is not None:
            cur.execute(
                """INSERT INTO work_item_events (work_item_id, event_type, new_value, created_by)
                   VALUES (%s, 'result', %s, 'system')""",
                (work_item_id, result[:500] if result else None),
            )
    conn.commit()
    return dict(row) if row else None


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


def get_research_task(conn, research_task_id: int) -> dict[str, Any] | None:
    return _get(conn, "research_tasks", research_task_id)


def update_research_task_status(conn, research_task_id: int, status: str) -> dict[str, Any] | None:
    """Сменить статус Research Task."""
    allowed = {"open", "in_progress", "done", "blocked"}
    if status not in allowed:
        raise ValueError(f"Недопустимый статус: {status}. Допустимо: {', '.join(sorted(allowed))}")
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """UPDATE research_tasks SET status = %s, updated_at = now()
               WHERE id = %s RETURNING *""",
            (status, research_task_id),
        )
        row = cur.fetchone()
    conn.commit()
    return dict(row) if row else None


def set_research_task_result(conn, research_task_id: int, result: str) -> dict[str, Any] | None:
    """Записать result у Research Task. Возвращает обновлённую строку или None."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """UPDATE research_tasks SET result = %s, updated_at = now()
               WHERE id = %s RETURNING *""",
            (result, research_task_id),
        )
        row = cur.fetchone()
    conn.commit()
    return dict(row) if row else None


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


def get_recurring_task(conn, recurring_task_id: int) -> dict[str, Any] | None:
    return _get(conn, "recurring_tasks", recurring_task_id)


def update_recurring_task_status(conn, recurring_task_id: int, status: str) -> dict[str, Any] | None:
    """Сменить статус Recurring Task."""
    allowed = {"active", "paused", "disabled"}
    if status not in allowed:
        raise ValueError(f"Недопустимый статус: {status}. Допустимо: {', '.join(sorted(allowed))}")
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """UPDATE recurring_tasks SET status = %s, updated_at = now()
               WHERE id = %s RETURNING *""",
            (status, recurring_task_id),
        )
        row = cur.fetchone()
    conn.commit()
    return dict(row) if row else None


def run_recurring(conn, limit: int = 50) -> list[dict[str, Any]]:
    """Породить WorkItem из активных Recurring Task (ручной запуск, без настоящего cron).
    Для каждого активного Recurring Task создаёт один WorkItem, если за последние 24 часа
    ещё не создавался WorkItem с source_type='recurring' и source_id=этот id.
    Возвращает список созданных WorkItem.
    """
    from datetime import datetime, timedelta, timezone
    created = []
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "SELECT * FROM recurring_tasks WHERE status = 'active' ORDER BY id LIMIT %s",
            (limit,),
        )
        tasks = cur.fetchall()
        cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
        for rt in tasks:
            # проверить, не создавали ли уже недавно
            cur.execute(
                """SELECT id FROM work_items
                   WHERE source_type = 'recurring' AND source_id = %s
                     AND created_at > %s LIMIT 1""",
                (str(rt["id"]), cutoff),
            )
            if cur.fetchone():
                continue
            title = f"[recurring] {rt['title']}"
            desc = rt.get("description") or f"Периодическая задача: {rt['title']}\nРасписание: {rt.get('schedule','')}"
            cur.execute(
                """INSERT INTO work_items
                   (title, description, priority, created_by, source_type, source_id)
                   VALUES (%s, %s, 'medium', 'ai', 'recurring', %s) RETURNING *""",
                (title, desc, str(rt["id"])),
            )
            row = cur.fetchone()
            if row:
                created.append(dict(row))
    conn.commit()
    return created


INFRA_RESEARCH_TEMPLATES = [
    ("Сервер 1С: версия платформы и конфигурация", "Какая версия платформы 1С и какая конфигурация (УТ/БП/...) развёрнуты? Где находится сервер?"),
    ("SQL-сервер: версия и расположение", "Какая СУБД (MS SQL / PostgreSQL), версия, где находится сервер баз данных?"),
    ("Кластер 1С: состав и роли", "Есть ли кластер серверов 1С? Какие узлы, какие роли (центральный, рабочие)?"),
    ("Резервное копирование", "Как организовано резервное копирование баз 1С и SQL? Расписание, место хранения."),
    ("Доступы и учётные записи", "Какие сервисные учётные записи используются для 1С и SQL? Где хранятся пароли?"),
]


def create_infra_research_templates(conn, created_by: str = "ai") -> list[dict[str, Any]]:
    """Создать типовые Research Task по инфраструктуре (если ещё не существуют с таким title)."""
    created = []
    with conn.cursor(row_factory=dict_row) as cur:
        for title, question in INFRA_RESEARCH_TEMPLATES:
            cur.execute("SELECT id FROM research_tasks WHERE title = %s LIMIT 1", (title,))
            if cur.fetchone():
                continue
            cur.execute(
                """INSERT INTO research_tasks (title, question, created_by)
                   VALUES (%s, %s, %s) RETURNING *""",
                (title, question, created_by),
            )
            row = cur.fetchone()
            if row:
                created.append(dict(row))
    conn.commit()
    return created


def add_infra_fact(conn, key: str, value: str, source: str | None = None,
                   created_by: str = "operator") -> dict[str, Any]:
    """Добавить или обновить факт об инфраструктуре."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """INSERT INTO infra_facts (key, value, source, created_by)
               VALUES (%s, %s, %s, %s)
               ON CONFLICT ((lower(key))) DO UPDATE
               SET value = EXCLUDED.value, source = EXCLUDED.source, updated_at = now()
               RETURNING *""",
            (key, value, source, created_by),
        )
        row = cur.fetchone()
    conn.commit()
    return dict(row)


def list_infra_facts(conn, limit: int = 100) -> list[dict[str, Any]]:
    """Список фактов об инфраструктуре."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT * FROM infra_facts ORDER BY key LIMIT %s", (limit,))
        rows = cur.fetchall()
    conn.commit()
    return [dict(r) for r in rows]


def list_work_item_events(conn, work_item_id: int, limit: int = 50) -> list[dict[str, Any]]:
    """История событий WorkItem."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """SELECT * FROM work_item_events
               WHERE work_item_id = %s ORDER BY created_at DESC LIMIT %s""",
            (work_item_id, limit),
        )
        rows = cur.fetchall()
    conn.commit()
    return [dict(r) for r in rows]


def update_work_item(conn, work_item_id: int, *,
                     title: str | None = None,
                     description: str | None = None,
                     priority: str | None = None,
                     status: str | None = None,
                     result: str | None = None,
                     notes: str | None = None,
                     depends_on: list[int] | None = None) -> dict[str, Any] | None:
    """Обновить поля WorkItem. Только переданные значения.
    status обрабатывается с разблокировкой зависимых.
    """
    # сначала обычные поля
    sets = []
    params: list[Any] = []

    if title is not None:
        sets.append("title = %s")
        params.append(title)
    if description is not None:
        sets.append("description = %s")
        params.append(description)
    if priority is not None:
        allowed = {"low", "medium", "high", "critical"}
        if priority not in allowed:
            raise ValueError(f"Недопустимый приоритет: {priority}")
        sets.append("priority = %s")
        params.append(priority)
    if result is not None:
        sets.append("result = %s")
        params.append(result)
    if notes is not None:
        sets.append("notes = %s")
        params.append(notes)
    if depends_on is not None:
        # нормализуем в список int
        deps = [int(x) for x in depends_on if str(x).strip().isdigit()]
        sets.append("depends_on = %s")
        params.append(deps)

    if sets:
        sets.append("updated_at = now()")
        params.append(work_item_id)
        with conn.cursor(row_factory=dict_row) as cur:
            # читаем старые значения для событий
            cur.execute("SELECT priority, depends_on FROM work_items WHERE id = %s", (work_item_id,))
            old_row = cur.fetchone()
            cur.execute(
                f"UPDATE work_items SET {', '.join(sets)} WHERE id = %s RETURNING *",
                params,
            )
            row = cur.fetchone()
            if row and old_row:
                if priority is not None and old_row["priority"] != priority:
                    cur.execute(
                        """INSERT INTO work_item_events (work_item_id, event_type, old_value, new_value, created_by)
                           VALUES (%s, 'priority', %s, %s, 'operator')""",
                        (work_item_id, old_row["priority"], priority),
                    )
                if depends_on is not None:
                    old_deps = old_row["depends_on"] or []
                    new_deps = [int(x) for x in depends_on if str(x).strip().isdigit()]
                    if sorted(old_deps) != sorted(new_deps):
                        cur.execute(
                            """INSERT INTO work_item_events (work_item_id, event_type, old_value, new_value, created_by)
                               VALUES (%s, 'depends', %s, %s, 'operator')""",
                            (work_item_id, ",".join(map(str, old_deps)), ",".join(map(str, new_deps))),
                        )
        conn.commit()
        if row is None:
            return None

    # статус отдельно (с разблокировкой)
    if status is not None:
        return update_work_item_status(conn, work_item_id, status)

    return get_work_item(conn, work_item_id)
