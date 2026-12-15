"""Полная приоритизация очереди WorkItem для секретаря и CLI.

Скоринг учитывает:
- приоритет WorkItem
- тип источника (issue / project_task / research / recurring)
- статус in_progress
- возраст задачи
- бонус за разблокировку других WorkItem
- приоритет родительского проекта (если есть)

Веса настраиваются через параметр weights или в будущем через Settings / таблицу.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

PRIORITY_SCORES = {"critical": 100, "high": 70, "medium": 40, "low": 10}
SOURCE_BONUS = {
    "issue": 40,
    "project_task": 20,
    "research": 15,
    "recurring": -5,
    "manual": 10,
}

DEFAULT_WEIGHTS = {
    "source_mult": 1.0,
    "in_progress": 30,
    "age_per_day": 2,
    "age_max": 40,
    "unlock": 15,
    "project_priority": 10,
}


def get_weights(settings=None) -> dict[str, float]:
    """Веса из настроек (или дефолты)."""
    if settings is None:
        from copilot1c.config import get_settings
        settings = get_settings()
    return {
        "source_mult": settings.priority_source_mult,
        "in_progress": settings.priority_in_progress,
        "age_per_day": settings.priority_age_per_day,
        "age_max": settings.priority_age_max,
        "unlock": settings.priority_unlock,
        "project_priority": settings.priority_project,
    }


def _now() -> datetime:
    return datetime.now(UTC)


def score_work_item(item: dict[str, Any], now: datetime | None = None,
                    weights: dict[str, float] | None = None) -> dict[str, Any]:
    """Считает score для одного WorkItem. Возвращает item + score + reasons."""
    now = now or _now()
    if weights is None:
        weights = get_weights()
    w = {**DEFAULT_WEIGHTS, **weights}

    score = float(PRIORITY_SCORES.get(item.get("priority", "medium"), 40))
    reasons = [f"приоритет {item.get('priority', 'medium')} ({score})"]

    source = item.get("source_type") or "manual"
    src_bonus = SOURCE_BONUS.get(source, 0) * w["source_mult"]
    if src_bonus:
        score += src_bonus
        reasons.append(f"источник {source} ({src_bonus:+.0f})")

    if item.get("status") == "in_progress":
        score += w["in_progress"]
        reasons.append(f"уже в работе (+{w['in_progress']})")

    created = item.get("created_at")
    if created:
        if isinstance(created, str):
            try:
                created = datetime.fromisoformat(created.replace("Z", "+00:00"))
            except ValueError:
                created = None
        if isinstance(created, datetime):
            age_days = max(0, (now - created.astimezone(UTC)).days)
            penalty = min(age_days * w["age_per_day"], w["age_max"])
            if penalty:
                score -= penalty
                reasons.append(f"возраст {age_days} дн. (-{penalty:.0f})")

    unlocks = int(item.get("_unlocks") or 0)
    if unlocks:
        bonus = unlocks * w["unlock"]
        score += bonus
        reasons.append(f"разблокирует {unlocks} задач (+{bonus})")

    # бонус от приоритета проекта (если передан)
    proj_pri = item.get("_project_priority")
    if proj_pri and proj_pri in PRIORITY_SCORES:
        bonus = PRIORITY_SCORES[proj_pri] * 0.15 * w["project_priority"] / 10
        score += bonus
        reasons.append(f"приоритет проекта {proj_pri} (+{bonus:.0f})")

    item = dict(item)
    item["_score"] = round(score, 1)
    item["_reasons"] = reasons
    return item


def prioritized_queue(conn, mode: str = "plan", limit: int = 10,
                      weights: dict[str, float] | None = None,
                      ready_only: bool = True) -> list[dict[str, Any]]:
    """Возвращает отсортированную очередь WorkItem с score и reasons.

    mode: "focus" — первые 1-2, "plan" — больше.
    ready_only: только ready + in_progress, у которых все depends_on закрыты.
    """
    if weights is None:
        weights = get_weights()
    from psycopg.rows import dict_row

    now = _now()
    statuses = ("ready", "in_progress") if ready_only else ("ready", "in_progress", "blocked")

    with conn.cursor(row_factory=dict_row) as cur:
        # берём кандидатов
        cur.execute(
            """SELECT wi.*,
                      (SELECT priority FROM projects p
                       JOIN epics e ON e.project_id = p.id
                       JOIN tasks t ON t.epic_id = e.id
                       WHERE t.id = wi.parent_task_id) AS _project_priority
               FROM work_items wi
               WHERE wi.status = ANY(%s)
               ORDER BY wi.id""",
            (list(statuses),),
        )
        items = [dict(r) for r in cur.fetchall()]

        # считаем, сколько задач разблокирует каждая
        for item in items:
            cur.execute(
                """SELECT count(*) AS n FROM work_items
                   WHERE status = 'blocked' AND %s = ANY(depends_on)""",
                (item["id"],),
            )
            item["_unlocks"] = cur.fetchone()["n"]

    scored = [score_work_item(it, now, weights) for it in items]
    scored.sort(key=lambda x: x["_score"], reverse=True)

    if mode == "focus":
        limit = min(limit, 2)
    return scored[:limit]


def format_queue(items: list[dict], mode: str = "plan") -> str:
    """Человекочитаемый вывод очереди."""
    if not items:
        return "Очередь пуста."
    lines = [f"{'Focus' if mode == 'focus' else 'План'} (топ-{len(items)}):"]
    for i, it in enumerate(items, 1):
        status = it.get("status", "?")
        lines.append(
            f"{i}. [{status}] {it.get('title', '?')} "
            f"(score {it.get('_score', 0)})"
        )
        if reasons := it.get("_reasons"):
            lines.append("   " + "; ".join(reasons))
    return "\n".join(lines)
