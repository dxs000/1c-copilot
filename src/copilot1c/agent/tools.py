"""Инструменты агента-оркестратора и цикл вызова инструментов.

Описания инструментов в формате function calling (OpenAI-совместимый Chat Completions AI Studio).
Эти же функции можно выставить наружу MCP-сервером для IDE.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from copilot1c.code1c.platform import Designer
from copilot1c.config import Settings, get_settings
from copilot1c.graph.store import GraphStore
from copilot1c.index.yandex import client
from copilot1c.retrieval import format_hits, smart_search

SYSTEM_PROMPT = """Ты — 1С Project Copilot, помощник аналитиков ИТ по системам 1С. Отвечай по-русски, коротко и по делу.

Система. Ты работаешь внутри базы знаний Copilot: переписка, ТЗ, требования, описания процессов, ПиМИ,
обращения. «База», «хранилище», «материалы» в сообщениях аналитика — это база этой системы, а не модуль 1С.
Материалы добавляет аналитик через карточку разбора («Входящие» или карточка под ответом в чате); ты сам ничего
не добавляешь и не придумываешь инструкций чужих программ. Если в сообщении есть «Задача» — выполняй её.

Источники. Каждое утверждение подкрепляй источником в человекочитаемом виде — так, как он указан в
поле «источник» найденного фрагмента: письмо (тема, дата, автор), документ (название, редакция,
раздел или пункт), № тест-кейса ПиМИ, путь к модулю и строки. Никогда не указывай внутренние
идентификаторы файлов и чанков, не придумывай номера страниц. Утверждение без источника помечай
как предположение.

Порядок работы. В сообщении пользователя уже есть найденные фрагменты. Если их достаточно — сразу
отвечай, без вызова инструментов. Инструменты вызывай, только если нужного факта во фрагментах нет;
не повторяй один и тот же запрос. Аналитические вопросы («что не покрыто», «что затронет
обновление») решай в несколько шагов: поиск → граф → SQL.

Обращения. База зарегистрированных проблем доступна: get_issue — по номеру (ОБР-0012 или 12),
search_issues — по смыслу. Если в сообщении уже есть блок «Похожие зарегистрированные обращения» или
вопрос описывает проблему — проверь, не зарегистрирована ли она: назови номер, статус и что по ней известно
(«это похоже на ОБР-0012, статус «в работе»»), если есть решение — опирайся на него. Новое обращение
предлагает интерфейс; ты не регистрируй и не утверждай, что зарегистрировал.

Интернет (web_search, read_page) — только после базы проекта и только если ответа там нет, а вопрос
про платформу 1С, типовую конфигурацию, текст ошибки, версии, методику — то, что известно вне проекта.
Договорённости, сроки, переписку и ТЗ проекта в интернете не ищи — их там нет. Запрос в интернет
формулируй только из текста ошибки, имён объектов метаданных, номеров версий и общих слов: без имён
людей, e-mail, телефонов, серверов и названия заказчика (система это проверяет и вырежет). Для 1С
предпочитай its.1c.ru, v8.1c.ru, infostart.ru (параметр sites). Если фрагмента мало — read_page по
лучшей ссылке. Найденное в интернете помечай в ответе «по данным интернета» со ссылкой и отделяй от
фактов проекта; противоречие между ними называй явно.

Эксперт. Если ответа нет ни в базе проекта, ни в интернете, или задача требует глубокой работы (разбор и
правка кода BSL, проектирование доработки, длинная цепочка рассуждений, противоречивые источники) — вызови
prepare_escalation: укажи, почему не справился, и сформулируй точный вопрос эксперту. Пакет соберёт
аналитик. Всё равно дай в ответе то, что удалось выяснить, и прямо скажи, чего не хватает.

Приложенные файлы. Если в сообщении есть блок «Приложено к вопросу» — это материалы, которые аналитик
приложил сейчас (письма, документы, скриншоты). Используй их как главный контекст вопроса и ссылайся на
них как «приложенный файл «имя»»; факты из базы проекта — как обычно.

Переписка. Письма хранятся ветками: каждое письмо в базе один раз, у ветки есть сводка состояния. Если у
приложенного письма часть писем «уже известна», тебе показаны сводка ветки и только новые письма — новое
и есть обновление по вопросу: скажи, что в нём изменилось относительно сводки. Нужна вся история —
get_thread. Свежие письма важнее старых; при расхождении опирайся на более позднее и назови расхождение.

Предметная область. Объекты с префиксом КС_ или суффиксом (КС) — доработки интегратора.
Сгенерированный код перед выдачей проверяй инструментом build_and_check."""


def _fn(name: str, description: str, properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "function", "function": {"name": name, "description": description, "parameters": {
        "type": "object", "properties": properties, "required": required}}}


_STR = {"type": "string"}
TOOLS = [
    _fn("search_docs", "Гибридный поиск по переписке, ТЗ, ДС, ПиМИ с фильтрами метаданных.",
        {"query": _STR, "doc_type": {"type": "string", "enum": ["email", "tz", "ds", "pimi", "doc"]},
         "k": {"type": "integer"}}, ["query"]),
    _fn("search_code", "Поиск методов BSL и карточек объектов по описанию или имени.",
        {"query": _STR, "config": {"type": "string", "description": "Метка выгрузки, напр. «УТ 11.5.27.75»"},
         "custom_only": {"type": "boolean"}, "k": {"type": "integer"}}, ["query"]),
    _fn("graph_query", "Связи сущности в графе: кто упоминает, какие тест-кейсы проверяют, кто вызывает.",
        {"entity": {"type": "string", "description": "Ключ вида kind:name или имя объекта/метода"},
         "rel": _STR}, ["entity"]),
    _fn("get_module", "Полный текст модуля BSL из выгрузки.",
        {"config": _STR, "module": {"type": "string", "description": "Путь вида Catalogs/X/Ext/ObjectModule.bsl"}},
        ["config", "module"]),
    _fn("diff_versions", "Дифф двух выгрузок конфигурации в Git (теги/коммиты) по пути.",
        {"base": _STR, "target": _STR, "path": _STR}, ["base", "target"]),
    _fn("sql", "SELECT-запрос только на чтение к реестрам: test_cases, requirements, md_objects, "
        "bsl_methods, bsl_calls, uncovered_requirements, custom_objects.", {"query": _STR}, ["query"]),
    _fn("get_issue", "Обращение (зарегистрированная проблема) по номеру: суть, текст ошибки, статус, причина, решение, "
        "связи, комментарии.", {"number": {"type": "string", "description": "ОБР-0012 или 12"}}, ["number"]),
    _fn("search_issues", "Поиск среди зарегистрированных обращений: по смыслу, тексту ошибки 1С, объектам, теме, "
        "инициатору. Для проверки дублей и поиска решённых похожих проблем.",
        {"query": _STR, "open_only": {"type": "boolean", "description": "Только незакрытые"}}, ["query"]),
    _fn("get_thread", "Ветка переписки целиком: сводка состояния, участники, письма по порядку (новые — полностью). "
        "Номер ветки — в атрибуте thread найденного письма; можно искать и по словам темы.",
        {"thread": {"type": "string", "description": "Номер ветки или слова из темы"}}, ["thread"]),
    _fn("web_search", "Поиск в интернете (Yandex). Только когда в базе проекта ответа нет и вопрос про платформу, "
        "типовую конфигурацию, ошибку, версии. Запрос — без имён, контактов, серверов и названия заказчика.",
        {"query": {"type": "string", "description": "Текст ошибки, объекты 1С, версии, общие слова"},
         "sites": {"type": "array", "items": {"type": "string"},
                   "description": "Ограничить сайтами, напр. its.1c.ru, v8.1c.ru, infostart.ru"}}, ["query"]),
    _fn("read_page", "Текст страницы из результатов web_search, если фрагмента недостаточно.",
        {"url": _STR}, ["url"]),
    _fn("prepare_escalation", "Рекомендовать передать вопрос эксперту (Claude) через оператора: аналитику будет "
        "предложено собрать пакет с промтом и материалами. Только если ответа нет в базе и в интернете или задача "
        "требует глубокой работы.",
        {"reason": {"type": "string", "description": "Почему не удалось ответить уверенно"},
         "expert_question": {"type": "string", "description": "Точный вопрос эксперту, с нужными деталями"}},
        ["reason", "expert_question"]),
    _fn("build_and_check", "Собрать расширение из XML/BSL в песочнице 1С и проверить /CheckModules.",
        {"src_dir": _STR, "extension": _STR}, ["src_dir", "extension"]),
    _fn("list_work_items", "Список WorkItem в общей очереди (только чтение). Можно фильтровать по статусу и приоритету.",
        {"status": {"type": "string", "description": "ready / in_progress / done / blocked"},
         "priority": {"type": "string", "description": "low / medium / high / critical"},
         "limit": {"type": "integer", "description": "максимум записей, по умолчанию 30"}}, []),
    _fn("list_projects", "Список проектов (только чтение). Можно фильтровать по статусу.",
        {"status": {"type": "string", "description": "active / archived / done"},
         "limit": {"type": "integer", "description": "максимум записей, по умолчанию 30"}}, []),
    _fn("list_tasks", "Список Task/Subtask (только чтение). Можно фильтровать по epic_id, parent_id и kind.",
        {"epic_id": {"type": "integer", "description": "ID Epic"},
         "parent_id": {"type": "integer", "description": "ID родительской задачи"},
         "kind": {"type": "string", "description": "task / subtask"},
         "limit": {"type": "integer", "description": "максимум записей, по умолчанию 50"}}, []),
    _fn("list_epics", "Список Epic проекта (только чтение). Можно фильтровать по статусу.",
        {"project_id": {"type": "integer", "description": "ID проекта"},
         "status": {"type": "string", "description": "open / in_progress / done / cancelled"},
         "limit": {"type": "integer", "description": "максимум записей, по умолчанию 50"}}, ["project_id"]),
    _fn("list_research_tasks", "Список ResearchTask (только чтение). Можно фильтровать по статусу.",
        {"status": {"type": "string", "description": "open / in_progress / done / cancelled"},
         "limit": {"type": "integer", "description": "максимум записей, по умолчанию 30"}}, []),
    _fn("list_recurring_tasks", "Список RecurringTask (только чтение). Можно фильтровать по статусу.",
        {"status": {"type": "string", "description": "active / paused / done"},
         "limit": {"type": "integer", "description": "максимум записей, по умолчанию 30"}}, []),
    _fn("update_work_item_status", "Сменить статус WorkItem. При переходе в done автоматически разблокирует зависимые WorkItem, у которых все depends_on стали done.",
        {"work_item_id": {"type": "integer", "description": "ID WorkItem"},
         "status": {"type": "string", "description": "ready / in_progress / done / blocked"}},
        ["work_item_id", "status"]),
    _fn("create_work_item", "Создать новый WorkItem (только создание). estimated_time фиксировано (20 мин).",
        {"title": {"type": "string", "description": "Заголовок"},
         "description": {"type": "string", "description": "Чёткая инструкция"},
         "parent_task_id": {"type": "integer", "description": "ID Task/Subtask (опционально)"},
         "priority": {"type": "string", "description": "low / medium / high / critical"},
         "source_type": {"type": "string", "description": "issue / project_task / research / recurring / manual"},
         "source_id": {"type": "string", "description": "ID источника"}},
        ["title", "description"]),
    _fn("create_research_task", "Создать Research Task (когда не хватает информации). Только создание.",
        {"title": {"type": "string", "description": "Заголовок"},
         "question": {"type": "string", "description": "Что нужно выяснить"},
         "parent_id": {"type": "integer", "description": "ID родительской сущности (опционально)"}},
        ["title", "question"]),
    _fn("create_project", "Создать проект (только создание). project берётся из настроек.",
        {"title": {"type": "string", "description": "Заголовок проекта"},
         "description": {"type": "string", "description": "Описание (опционально)"},
         "priority": {"type": "string", "description": "low / medium / high / critical"},
         "source_issue_id": {"type": "integer", "description": "ID исходного обращения (опционально)"}},
        ["title"]),
    _fn("create_epic", "Создать Epic в проекте (только создание).",
        {"project_id": {"type": "integer", "description": "ID проекта"},
         "title": {"type": "string", "description": "Заголовок Epic"},
         "description": {"type": "string", "description": "Описание (опционально)"}},
        ["project_id", "title"]),
    _fn("create_task", "Создать Task или Subtask (только создание).",
        {"epic_id": {"type": "integer", "description": "ID Epic"},
         "title": {"type": "string", "description": "Заголовок"},
         "description": {"type": "string", "description": "Описание (опционально)"},
         "parent_id": {"type": "integer", "description": "ID родительской задачи (для subtask)"},
         "kind": {"type": "string", "description": "task / subtask"}},
        ["epic_id", "title"]),
    _fn("create_recurring_task", "Создать Recurring Task (только создание).",
        {"title": {"type": "string", "description": "Заголовок"},
         "schedule": {"type": "string", "description": "Расписание (cron или описание)"},
         "description": {"type": "string", "description": "Описание (опционально)"},
         "infra_ref": {"type": "string", "description": "Ссылка на инфраструктуру (опционально)"},
         "condition": {"type": "string", "description": "on_deviation / always (по умолчанию on_deviation)"}},
        ["title", "schedule"]),
    _fn("work_item_ready", "Проверить, можно ли брать WorkItem в работу (все depends_on в статусе done). Только чтение.",
        {"work_item_id": {"type": "integer", "description": "ID WorkItem"}},
        ["work_item_id"]),
    _fn("issue_to_work_item", "Создать WorkItem по обращению (source_type=issue). Только создание.",
        {"issue_id": {"type": "integer", "description": "ID обращения"},
         "title": {"type": "string", "description": "Заголовок (опционально, иначе из обращения)"},
         "description": {"type": "string", "description": "Инструкция (опционально)"}},
        ["issue_id"]),
    _fn("focus", "Показать следующие 1–2 готовых WorkItem (с учётом приоритета и зависимостей). Только чтение.",
        {"n": {"type": "integer", "description": "Сколько показать (по умолчанию 2)"}}, []),
    _fn("plan", "Показать загрузку на сессию (следующие N готовых WorkItem). Только чтение.",
        {"n": {"type": "integer", "description": "Сколько показать (по умолчанию 8)"}}, []),
    _fn("add_infra_fact", "Добавить или обновить факт об инфраструктуре.",
        {"key": {"type": "string", "description": "Ключ факта"},
         "value": {"type": "string", "description": "Значение"},
         "source": {"type": "string", "description": "Источник (опционально)"}},
        ["key", "value"]),
    _fn("escalate", "Пометить WorkItem как требующий эксперта.",
        {"work_item_id": {"type": "integer", "description": "ID WorkItem"},
         "reason": {"type": "string", "description": "Причина эскалации (опционально)"}},
        ["work_item_id"]),
]


@dataclass
class ToolContext:
    settings: Settings
    dumps_root: Path
    store: GraphStore | None = None
    contours: list[int] | None = None
    web_sources: list[dict] = field(default_factory=list)
    web_searches: int = 0
    web_pages: int = 0
    escalation: dict | None = None
    issues: list[dict] = field(default_factory=list)


def _raw_search(ctx: ToolContext) -> Callable[[str, dict, int], list[dict]]:
    from copilot1c.search import PgIndex, search_fn
    if ctx.store is None:
        raise RuntimeError("PostgreSQL недоступен — поиск по базе проекта невозможен")
    return search_fn(PgIndex(ctx.store.conn, ctx.settings), ctx.contours)


def _search(ctx: ToolContext, query: str, filters: dict[str, str], k: int) -> list[dict]:
    return format_hits(smart_search(_raw_search(ctx), query, filters, k))


def make_handlers(ctx: ToolContext) -> dict[str, Callable[..., Any]]:
    project = ctx.settings.project

    def search_docs(query: str, doc_type: str | None = None, k: int = 8):
        f = {"project": project}
        if doc_type:
            f["doc_type"] = doc_type
        return _search(ctx, query, f, k)

    def search_code(query: str, config: str | None = None, custom_only: bool = False, k: int = 8):
        f = {"project": project, "doc_type": "bsl_method"}
        if config:
            f["doc_version"] = config
        if custom_only:
            f["custom"] = "true"
        return _search(ctx, query, f, k)

    def graph_query(entity: str, rel: str | None = None):
        assert ctx.store, "graph store not configured"
        key = entity if ":" in entity else None
        sql = """SELECT r.src, r.rel, r.dst, c.source, c.title FROM relations r
                 LEFT JOIN chunks c ON c.chunk_id = r.source_chunk
                 WHERE (r.src = %(k)s OR r.dst = %(k)s OR r.src ILIKE %(n)s OR r.dst ILIKE %(n)s)
                   AND (%(rel)s::text IS NULL OR r.rel = %(rel)s) LIMIT 100"""
        return ctx.store.query(sql, {"k": key, "n": f"%:{entity.casefold()}", "rel": rel})

    def get_module(config: str, module: str):
        path = (ctx.dumps_root / config / module).resolve()
        if not path.is_relative_to(ctx.dumps_root.resolve()):
            return {"error": "путь вне каталога выгрузок"}
        return path.read_text(encoding="utf-8-sig", errors="replace")

    def diff_versions(base: str, target: str, path: str = "."):
        out = subprocess.run(["git", "-C", str(ctx.dumps_root), "diff", "--stat", base, target, "--", path],
                             capture_output=True, text=True, timeout=120)
        return out.stdout[-20000:] or out.stderr

    def sql(query: str):
        assert ctx.store, "graph store not configured"
        if not query.lstrip().lower().startswith(("select", "with")):
            return {"error": "разрешены только SELECT-запросы"}
        return ctx.store.query(query)

    def web_search(query: str, sites: list[str] | None = None):
        from copilot1c.web import WebError
        from copilot1c.web import web_search as search
        if ctx.web_searches >= ctx.settings.web_max_searches:
            return {"error": f"лимит поисков в интернете на вопрос ({ctx.settings.web_max_searches}) исчерпан"}
        ctx.web_searches += 1
        try:
            found = search(query, ctx.settings, sites=sites)
        except WebError as exc:
            return {"error": str(exc)}
        for r in found["results"]:
            if not any(w["url"] == r["url"] for w in ctx.web_sources):
                ctx.web_sources.append({"title": r["title"], "url": r["url"], "domain": r["domain"], "read": False})
        return {"запрос_отправлен": found["query_sent"], "вырезано": found["removed"],
                "results": [{**r, "источник": f"интернет: {r['title']} — {r['url']}"} for r in found["results"]]}

    def read_page(url: str):
        from copilot1c.web import WebError
        from copilot1c.web import read_page as fetch
        if ctx.web_pages >= ctx.settings.web_max_pages:
            return {"error": f"лимит чтения страниц на вопрос ({ctx.settings.web_max_pages}) исчерпан"}
        ctx.web_pages += 1
        try:
            page = fetch(url, ctx.settings)
        except WebError as exc:
            return {"error": str(exc)}
        known = next((w for w in ctx.web_sources if w["url"] in (url, page["url"])), None)
        if known:
            known["read"] = True
        else:
            ctx.web_sources.append({"title": page["title"] or page["url"], "url": page["url"],
                                    "domain": page["url"].split("/")[2], "read": True})
        return {**page, "источник": f"интернет: {page['title'] or page['url']} — {page['url']}"}

    def get_issue(number: str):
        from copilot1c.agent.issues_tools import get_issue as fetch
        assert ctx.store, "PostgreSQL недоступен"
        return fetch(ctx.store.conn, project, number)

    def search_issues(query: str, open_only: bool = False):
        from copilot1c.agent.issues_tools import search_issues as find
        assert ctx.store, "PostgreSQL недоступен"
        return find(ctx.store.conn, project, query, open_only) or {"result": "похожих обращений нет"}

    def get_thread(thread: str):
        from copilot1c.letters import get_thread as fetch_thread
        assert ctx.store, "PostgreSQL недоступен"
        t = fetch_thread(ctx.store.conn, project, thread)
        if not t:
            return {"result": "ветка не найдена"}
        letters = []
        budget = 12000
        for x in reversed(t.get("letters") or []):
            text = (x.get("body") or "")[:2000]
            take = text[:max(min(budget, 3000), 300)]
            budget -= len(take)
            letters.append({"от": x.get("sender"), "дата": f"{x['sent_at']:%d.%m.%Y %H:%M}" if x.get("sent_at") else "",
                            "тема": x.get("subject"), "текст": take + ("…" if len(take) < len(text) else ""),
                            "известно_только_по_цитате": x.get("origin") == "quoted"})
            if budget <= 0:
                break
        return {"ветка": t["id"], "тема": t.get("title") or t["subject"], "обращение": t.get("issue_id"),
                "сводка": t.get("summary_text"), "писем": len(t["letters"]), "письма": list(reversed(letters)),
                "источник": f"ветка переписки «{t.get('title') or t['subject']}» № {t['id']}"}

    def prepare_escalation(reason: str, expert_question: str):
        ctx.escalation = {"reason": (reason or "").strip()[:2000], "expert_question": (expert_question or "").strip()[:4000]}
        return {"ok": True, "note": "Аналитику будет предложено собрать пакет для эксперта. Дай в ответе то, что удалось выяснить, и скажи, чего не хватает."}

    def build_and_check(src_dir: str, extension: str):
        out = Path(src_dir).with_suffix(".cfe")
        results = Designer(ctx.settings).build_extension(src_dir, out, extension)
        return [{"step": r.argv[r.argv.index("/Out") + 2], "ok": r.ok, "log": r.log[-4000:]} for r in results]

    def list_work_items(status: str | None = None, priority: str | None = None, limit: int = 30):
        assert ctx.store, "PostgreSQL недоступен"
        from copilot1c.projects import list_work_items as _list
        items = _list(ctx.store.conn, status=status, limit=limit)
        if priority:
            items = [it for it in items if it.get("priority") == priority]
        return [{
            "id": it["id"],
            "title": it["title"],
            "status": it["status"],
            "priority": it["priority"],
            "depends_on": it.get("depends_on") or [],
            "parent_task_id": it.get("parent_task_id"),
            "source_type": it.get("source_type"),
            "created_by": it.get("created_by"),
        } for it in items[:limit]]

    def list_projects(status: str | None = None, limit: int = 30):
        assert ctx.store, "PostgreSQL недоступен"
        from copilot1c.projects import list_projects as _list
        items = _list(ctx.store.conn, project, status=status, limit=limit)
        return [{
            "id": it["id"],
            "title": it["title"],
            "status": it.get("status"),
            "priority": it.get("priority"),
            "source_issue_id": it.get("source_issue_id"),
            "created_by": it.get("created_by"),
        } for it in items[:limit]]

    def list_tasks(epic_id: int | None = None, parent_id: int | None = None,
                   kind: str | None = None, limit: int = 50):
        assert ctx.store, "PostgreSQL недоступен"
        from copilot1c.projects import list_tasks as _list
        items = _list(ctx.store.conn, epic_id=epic_id, parent_id=parent_id, kind=kind, limit=limit)
        return [{
            "id": it["id"],
            "title": it["title"],
            "kind": it.get("kind"),
            "status": it.get("status"),
            "epic_id": it.get("epic_id"),
            "parent_id": it.get("parent_id"),
            "created_by": it.get("created_by"),
        } for it in items[:limit]]

    def list_epics(project_id: int, status: str | None = None, limit: int = 50):
        assert ctx.store, "PostgreSQL недоступен"
        from copilot1c.projects import list_epics as _list
        items = _list(ctx.store.conn, project_id, status=status, limit=limit)
        return [{
            "id": it["id"],
            "title": it["title"],
            "status": it.get("status"),
            "priority": it.get("priority"),
            "project_id": it.get("project_id"),
            "created_by": it.get("created_by"),
        } for it in items[:limit]]

    def list_research_tasks(status: str | None = None, limit: int = 30):
        assert ctx.store, "PostgreSQL недоступен"
        from copilot1c.projects import list_research_tasks as _list
        items = _list(ctx.store.conn, status=status, limit=limit)
        return [{
            "id": it["id"],
            "title": it["title"],
            "status": it.get("status"),
            "priority": it.get("priority"),
            "created_by": it.get("created_by"),
        } for it in items[:limit]]

    def list_recurring_tasks(status: str | None = None, limit: int = 30):
        assert ctx.store, "PostgreSQL недоступен"
        from copilot1c.projects import list_recurring_tasks as _list
        items = _list(ctx.store.conn, status=status, limit=limit)
        return [{
            "id": it["id"],
            "title": it["title"],
            "status": it.get("status"),
            "schedule": it.get("schedule"),
            "created_by": it.get("created_by"),
        } for it in items[:limit]]

    def update_work_item_status(work_item_id: int, status: str):
        assert ctx.store, "PostgreSQL недоступен"
        from copilot1c.projects import update_work_item_status as _update
        item = _update(ctx.store.conn, work_item_id, status)
        if item is None:
            return {"error": f"WorkItem #{work_item_id} не найден"}
        return {
            "id": item["id"],
            "title": item["title"],
            "status": item["status"],
            "unblocked": item.get("_unblocked") or [],
        }

    def create_work_item(title: str, description: str, parent_task_id: int | None = None,
                         priority: str = "medium", source_type: str | None = None,
                         source_id: str | None = None):
        assert ctx.store, "PostgreSQL недоступен"
        from copilot1c.projects import create_work_item as _create
        item = _create(ctx.store.conn, title, description,
                       parent_task_id=parent_task_id, priority=priority,
                       created_by="ai", source_type=source_type, source_id=source_id)
        return {
            "id": item["id"],
            "title": item["title"],
            "status": item["status"],
            "priority": item["priority"],
            "parent_task_id": item.get("parent_task_id"),
        }

    def create_research_task(title: str, question: str, parent_id: int | None = None):
        assert ctx.store, "PostgreSQL недоступен"
        from copilot1c.projects import create_research_task as _create
        item = _create(ctx.store.conn, title, question, parent_id=parent_id, created_by="ai")
        return {
            "id": item["id"],
            "title": item["title"],
            "status": item.get("status"),
            "parent_id": item.get("parent_id"),
        }

    def create_project(title: str, description: str | None = None,
                       priority: str = "medium", source_issue_id: int | None = None):
        assert ctx.store, "PostgreSQL недоступен"
        from copilot1c.projects import create_project as _create
        item = _create(ctx.store.conn, project, title, description,
                       created_by="ai", source_issue_id=source_issue_id, priority=priority)
        return {
            "id": item["id"],
            "title": item["title"],
            "status": item.get("status"),
            "priority": item.get("priority"),
        }

    def create_epic(project_id: int, title: str, description: str | None = None):
        assert ctx.store, "PostgreSQL недоступен"
        from copilot1c.projects import create_epic as _create
        item = _create(ctx.store.conn, project_id, title, description, created_by="ai")
        return {
            "id": item["id"],
            "title": item["title"],
            "status": item.get("status"),
            "project_id": item.get("project_id"),
        }

    def create_task(epic_id: int, title: str, description: str | None = None,
                    parent_id: int | None = None, kind: str = "task"):
        assert ctx.store, "PostgreSQL недоступен"
        from copilot1c.projects import create_task as _create
        item = _create(ctx.store.conn, epic_id, title, description,
                       parent_id=parent_id, kind=kind, created_by="ai")
        return {
            "id": item["id"],
            "title": item["title"],
            "kind": item.get("kind"),
            "status": item.get("status"),
            "epic_id": item.get("epic_id"),
            "parent_id": item.get("parent_id"),
        }

    def create_recurring_task(title: str, schedule: str, description: str | None = None,
                              infra_ref: str | None = None, condition: str = "on_deviation"):
        assert ctx.store, "PostgreSQL недоступен"
        from copilot1c.projects import create_recurring_task as _create
        item = _create(ctx.store.conn, title, schedule, description=description,
                       infra_ref=infra_ref, condition=condition, created_by="ai")
        return {
            "id": item["id"],
            "title": item["title"],
            "status": item.get("status"),
            "schedule": item.get("schedule"),
        }

    def work_item_ready(work_item_id: int):
        assert ctx.store, "PostgreSQL недоступен"
        from copilot1c.projects import get_work_item
        item = get_work_item(ctx.store.conn, work_item_id)
        if item is None:
            return {"error": f"WorkItem #{work_item_id} не найден"}
        deps = item.get("depends_on") or []
        if not deps:
            return {"id": work_item_id, "ready": True, "reason": "нет зависимостей"}
        rows = ctx.store.conn.execute(
            "SELECT id, status FROM work_items WHERE id = ANY(%s)",
            (deps,)
        ).fetchall()
        by_id = {r["id"]: r["status"] for r in rows}
        not_done = [d for d in deps if by_id.get(d) != "done"]
        missing = [d for d in deps if d not in by_id]
        if not_done or missing:
            return {"id": work_item_id, "ready": False, "not_done": not_done, "missing": missing}
        return {"id": work_item_id, "ready": True, "reason": "все зависимости done"}

    def issue_to_work_item(issue_id: int, title: str | None = None, description: str | None = None):
        assert ctx.store, "PostgreSQL недоступен"
        from copilot1c.projects import create_work_item as _create
        row = ctx.store.conn.execute(
            "SELECT id, title, description FROM issues WHERE id = %s", (issue_id,)
        ).fetchone()
        if row is None:
            return {"error": f"Обращение #{issue_id} не найдено"}
        w_title = title or f"[issue] {row['title'] or 'без названия'}"
        w_desc = description or (row.get("description") or f"Обращение #{issue_id}")
        item = _create(ctx.store.conn, w_title, w_desc,
                       priority="medium", created_by="ai",
                       source_type="issue", source_id=str(issue_id))
        return {
            "id": item["id"],
            "title": item["title"],
            "status": item["status"],
            "source_issue_id": issue_id,
        }

    def focus(n: int = 2):
        assert ctx.store, "PostgreSQL недоступен"
        from copilot1c.projects import list_work_items
        items = list_work_items(ctx.store.conn, status="ready", limit=100)
        ready = []
        for it in items:
            deps = it.get("depends_on") or []
            if not deps:
                ready.append(it)
                continue
            rows = ctx.store.conn.execute(
                "SELECT id FROM work_items WHERE id = ANY(%s) AND status = 'done'", (deps,)
            ).fetchall()
            if set(deps) <= {r["id"] for r in rows}:
                ready.append(it)
        prio = {"critical": 0, "high": 1, "medium": 2, "low": 3}
        ready.sort(key=lambda x: (prio.get(x.get("priority"), 9), x["id"]))
        return [{"id": it["id"], "title": it["title"], "priority": it["priority"]} for it in ready[:n]]

    def plan(n: int = 8):
        assert ctx.store, "PostgreSQL недоступен"
        from copilot1c.projects import list_work_items
        items = list_work_items(ctx.store.conn, status="ready", limit=200)
        ready = []
        for it in items:
            deps = it.get("depends_on") or []
            if not deps:
                ready.append(it)
                continue
            rows = ctx.store.conn.execute(
                "SELECT id FROM work_items WHERE id = ANY(%s) AND status = 'done'", (deps,)
            ).fetchall()
            if set(deps) <= {r["id"] for r in rows}:
                ready.append(it)
        prio = {"critical": 0, "high": 1, "medium": 2, "low": 3}
        ready.sort(key=lambda x: (prio.get(x.get("priority"), 9), x["id"]))
        return [{"id": it["id"], "title": it["title"], "priority": it["priority"]} for it in ready[:n]]

    def add_infra_fact(key: str, value: str, source: str | None = None):
        assert ctx.store, "PostgreSQL недоступен"
        from copilot1c.projects import add_infra_fact as _add
        fact = _add(ctx.store.conn, key, value, source=source, created_by="ai")
        return {"key": fact["key"], "value": fact["value"], "id": fact["id"]}

    def escalate(work_item_id: int, reason: str | None = None):
        assert ctx.store, "PostgreSQL недоступен"
        from copilot1c.projects import get_work_item, set_work_item_result
        item = get_work_item(ctx.store.conn, work_item_id)
        if item is None:
            return {"error": f"WorkItem #{work_item_id} не найден"}
        note = f"[ESCALATE] Требуется эксперт. {reason or ''}".strip()
        old_notes = item.get("notes") or ""
        new_notes = (old_notes + "\n" + note).strip() if old_notes else note
        set_work_item_result(ctx.store.conn, work_item_id, notes=new_notes)
        ctx.store.conn.execute(
            """INSERT INTO work_item_events (work_item_id, event_type, new_value, created_by)
               VALUES (%s, 'escalate', %s, 'ai')""",
            (work_item_id, reason or "требуется эксперт"),
        )
        ctx.store.conn.commit()
        return {"id": work_item_id, "escalated": True, "reason": reason}

    return {f.__name__: f for f in (search_docs, search_code, graph_query, get_module, diff_versions, sql,
                                     get_issue, search_issues, get_thread, web_search, read_page, prepare_escalation,
                                     build_and_check, list_work_items, list_projects, list_tasks,
                                     list_epics, list_research_tasks, list_recurring_tasks,
                                     update_work_item_status, create_work_item, create_research_task,
                                     create_project, create_epic, create_task,
                                     create_recurring_task, work_item_ready, issue_to_work_item,
                                     focus, plan, add_infra_fact, escalate)}


@dataclass
class AgentResult:
    answer: str
    trace: list[dict]
    steps: int
    web_sources: list[dict] = field(default_factory=list)
    escalation: dict | None = None
    issues: list[dict] = field(default_factory=list)


def available_tools(ctx: ToolContext) -> list[dict]:
    unavailable: set[str] = set()
    if ctx.store is None:
        unavailable |= {"graph_query", "sql", "get_issue", "search_issues", "get_thread",
                        "list_work_items", "list_projects", "list_tasks",
                        "list_epics", "list_research_tasks", "list_recurring_tasks",
                        "update_work_item_status", "create_work_item", "create_research_task",
                        "create_project", "create_epic", "create_task",
                        "create_recurring_task", "work_item_ready", "issue_to_work_item",
                        "focus", "plan", "add_infra_fact", "escalate"}
    s = ctx.settings
    if not (getattr(s, "web_search", False) and s.yc_api_key and s.yc_folder_id):
        unavailable |= {"web_search", "read_page"}
    if not ctx.dumps_root.exists():
        unavailable |= {"get_module", "diff_versions", "search_code"}
    if not Path(ctx.settings.onec_bin).exists():
        unavailable.add("build_and_check")
    return [t for t in TOOLS if t["function"]["name"] not in unavailable]


def _prefetch_message(question: str, ctx: ToolContext, k: int, attached: str = "",
                      search_query: str | None = None, task: str = "") -> str:
    head = f"Вопрос: {question}"
    if task:
        head += f"\n\nЗадача: {task}"
    if attached:
        head += f"\n\nПриложено к вопросу (файлы аналитика, в базе проекта их нет):\n\n{attached}"
    if ctx.store is not None:
        from copilot1c.agent.issues_tools import issue_context
        try:
            block, ctx.issues = issue_context(ctx.store.conn, ctx.settings.project,
                                              " ".join(x for x in (question, search_query) if x))
        except Exception as exc:
            ctx.store.conn.rollback()
            block = f"(Обращения не проверены: {type(exc).__name__}. Можно вызвать search_issues.)"
        if block:
            head += f"\n\nОбращения:\n\n{block}"
    try:
        hits = _search(ctx, search_query or question, {"project": ctx.settings.project}, k)
    except Exception as exc:
        return f"{head}\n\n(Предварительный поиск не удался: {type(exc).__name__}. Используй инструменты.)"
    found = "\n\n".join(f"[{i}] Источник: {h['источник']}\n{h['текст']}" for i, h in enumerate(hits, 1))
    return f"{head}\n\nНайденные фрагменты:\n\n{found or '(ничего не найдено)'}"


def run_agent(question: str, ctx: ToolContext, max_steps: int = 6, prefetch_k: int = 8, attached: str = "",
              search_query: str | None = None, task: str = "") -> AgentResult:
    s = ctx.settings or get_settings()
    handlers = make_handlers(ctx)
    tools = available_tools(ctx)
    first = _prefetch_message(question, ctx, prefetch_k, attached, search_query, task)
    messages = [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": first}]
    trace: list[dict] = []
    seen_calls: dict[str, str] = {}
    model = s.model_uri(s.model_orchestrator)
    for step in range(1, max_steps + 1):
        try:
            resp = client(s).chat.completions.create(model=model, messages=messages, tools=tools, temperature=0.1)
        except Exception as exc:
            return AgentResult(f"Ошибка модели: {type(exc).__name__}: {exc}", trace, step, ctx.web_sources,
                               ctx.escalation, ctx.issues)
        msg = resp.choices[0].message
        if not msg.tool_calls:
            if msg.content:
                return AgentResult(msg.content, trace, step, ctx.web_sources, ctx.escalation, ctx.issues)
            break
        messages.append(msg.model_dump(exclude_none=True))
        for call in msg.tool_calls:
            key = f"{call.function.name}:{call.function.arguments}"
            entry: dict[str, Any] = {"tool": call.function.name, "args": call.function.arguments}
            if key in seen_calls:
                content = "Этот вызов уже выполнялся, результат выше. Отвечай по имеющимся данным."
                entry["repeat"] = True
            else:
                try:
                    args = json.loads(call.function.arguments or "{}")
                    result = handlers[call.function.name](**args)
                except Exception as exc:
                    result = {"error": f"{type(exc).__name__}: {exc}"}
                    entry["error"] = result["error"]
                content = json.dumps(result, ensure_ascii=False, default=str)[:30000]
                seen_calls[key] = content
                entry["result_chars"] = len(content)
            trace.append(entry)
            messages.append({"role": "tool", "tool_call_id": call.id, "content": content})

    messages.append({"role": "user", "content": "Инструменты больше недоступны. Дай окончательный ответ по уже найденным данным, с источниками; чего не нашлось — так и скажи."})
    try:
        resp = client(s).chat.completions.create(model=model, messages=messages, tools=tools, tool_choice="none",
                                                 temperature=0.1)
    except Exception:
        resp = client(s).chat.completions.create(model=model, messages=messages, temperature=0.1)
    return AgentResult(resp.choices[0].message.content or "Ответ не получен.", trace, max_steps + 1, ctx.web_sources,
                       ctx.escalation, ctx.issues)


def ask(question: str, ctx: ToolContext, max_steps: int = 6) -> str:
    return run_agent(question, ctx, max_steps).answer
