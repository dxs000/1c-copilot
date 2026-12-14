"""Командная строка: copilot1c <команда>.

Команды разбора (parse-*) работают локально без облака — удобно проверять чанкинг на своих файлах.
Команды index-*, search и ask требуют настроенного .env (AI Studio, PostgreSQL с pgvector).
"""

from __future__ import annotations

import json
from pathlib import Path

import typer

from copilot1c.config import get_settings
from copilot1c.models import Chunk

app = typer.Typer(help="1С Project Copilot", no_args_is_help=True)


def _corpus(paths: list[Path]):
    from copilot1c.ingest.corpus import Corpus

    return Corpus(project=get_settings().project).add_paths(paths)


def _collect(paths: list[Path]) -> list[Chunk]:
    return _corpus(paths).chunks()


def _print(chunks: list[Chunk], as_json: bool) -> None:
    for c in chunks:
        if as_json:
            typer.echo(json.dumps({"id": c.chunk_id, "attributes": c.attributes(), "text": c.text},
                                  ensure_ascii=False))
        else:
            typer.echo(f"── {c.doc_type.value} · {c.title} · {c.source}")
            typer.echo(c.text[:600] + ("…" if len(c.text) > 600 else ""))
            typer.echo()
    typer.echo(f"Чанков: {len(chunks)}", err=True)


@app.command("parse-docs")
def parse_docs(paths: list[Path], json_out: bool = typer.Option(False, "--json"),
               report_only: bool = typer.Option(False, "--report", help="Только сводка без чанков")):
    """Разобрать письма (.msg/.eml с вложениями), документы (.docx/.pdf/.xlsx/…) и архивы в чанки."""
    corpus = _corpus(paths)
    if not report_only:
        _print(corpus.chunks(), json_out)
    typer.echo(corpus.report(), err=json_out)


@app.command("parse-code")
def parse_code(dump_dir: Path, config: str = typer.Option(..., help="Метка выгрузки, напр. «УТ 11.5.27.75»"),
               json_out: bool = typer.Option(False, "--json")):
    """Разобрать выгрузку конфигурации (XML/BSL) в чанки методов и карточки объектов."""
    from copilot1c.code1c.indexer import config_chunks

    _print(config_chunks(dump_dir, config=config, project=get_settings().project), json_out)


@app.command("entities")
def entities(paths: list[Path]):
    """Показать сущности, найденные regex-извлечением (версии, серверы, документы, объекты КС)."""
    from copilot1c.ingest.entities import extract_regex_entities

    seen: dict[str, str] = {}
    for c in _collect(paths):
        for e in extract_regex_entities(c.text):
            seen.setdefault(e.key, f"{e.kind.value:18} {e.name}")
    for line in sorted(seen.values()):
        typer.echo(line)


@app.command("unpack")
def unpack(file: Path, out_dir: Path, extension: str | None = typer.Option(None, help="Имя расширения для .cfe")):
    """Распаковать .cf/.cfe/.epf в XML/BSL платформой 1С (на ВМ-песочнице)."""
    from copilot1c.code1c.platform import Designer

    for r in Designer().unpack(file, out_dir, extension):
        typer.echo(f"{'OK ' if r.ok else 'ERR'} {' '.join(r.argv[7:])}\n{r.log}")


@app.command("init-db")
def init_db():
    """Создать схему графа и реестров в PostgreSQL."""
    import psycopg

    from copilot1c.graph.store import GraphStore

    s = get_settings()
    try:
        with GraphStore(settings=s) as g:
            g.init_schema()
            if not g.query("SELECT 1 FROM contours WHERE project = %s LIMIT 1", (s.project,)):
                from copilot1c.contour_catalog import seed  # пустой справочник — стартовые системы и блоки

                r = seed(g.conn, s.project)
                typer.echo(f"Справочник контуров: систем {r['systems']}, блоков {r['subsystems']}")
    except psycopg.Error as exc:  # понятное сообщение вместо трассировки (например, нет прав на pgvector)
        hint = getattr(exc.diag, "message_hint", None)
        typer.echo(f"Схема не создана: {exc.diag.message_primary or exc}" + (f"\n{hint}" if hint else ""), err=True)
        raise typer.Exit(1) from exc
    typer.echo("Схема создана")


PG_HINT = ("PostgreSQL недоступен ({dsn}) — база поиска, граф и реестры живут в нём. Локально: docker run -d "
           "--name copilot-pg -p 5432:5432 -e POSTGRES_USER=copilot -e POSTGRES_PASSWORD=copilot -e POSTGRES_DB=copilot "
           "pgvector/pgvector:pg16, затем copilot1c init-db и повторный index-docs.")


def _connect():
    from copilot1c.graph.store import try_connect

    s = get_settings()
    g = try_connect(s)
    if g is None:
        typer.echo(PG_HINT.format(dsn=s.pg_dsn.split("@")[-1]), err=True)
        raise typer.Exit(1)
    return g


@app.command("index-docs")
def index_docs(paths: list[Path],
               llm_entities: bool = typer.Option(False, help="Дополнительно извлекать сущности LLM")):
    """Проиндексировать почту и документы в базу поиска PostgreSQL (эмбеддинги AI Studio), граф и реестры."""
    from copilot1c.ingest.entities import extract_regex_entities
    from copilot1c.letters import ingest_emails, results_report
    from copilot1c.search import PgIndex

    s = get_settings()
    corpus = _corpus(paths)
    typer.echo(corpus.report())
    chunks = corpus.chunks(messages=False)
    typer.echo(f"Фрагментов документов: {len(chunks)}")

    with _connect() as g:
        index = PgIndex(g.conn, s)
        new = set(index.add(chunks, progress=typer.echo))
        typer.echo(f"База поиска: новых фрагментов документов {len(new)} из {len(chunks)}")
        results = ingest_emails(g.conn, s, corpus.emails, index)
        mail = results_report(results)
        typer.echo(f"Письма: новых {mail['letters_new']}, уже известных {mail['letters_known']}, "
                   f"веток {len(mail['threads'])}")
        letter_chunks = [x.chunk for r in results for x in r.new_letters]
        chunks += letter_chunks
        new |= {c.chunk_id for c in letter_chunks}
        for d in corpus.documents:
            g.upsert_registries(s.project, d)
        for c in chunks:
            if c.chunk_id not in new:
                continue
            g.upsert_entities(extract_regex_entities(c.entity_text()), c.chunk_id)
            if llm_entities:
                from copilot1c.ingest.entities_llm import extract_llm_entities

                ents, rels = extract_llm_entities(c.text, c.chunk_id)
                g.upsert_entities(ents, c.chunk_id)
                g.upsert_relations(rels)
    typer.echo("Граф и реестры записаны в PostgreSQL")


KNOWLEDGE_TABLES = ("mentions", "relations", "entities", "requirement_tests", "requirements", "test_cases", "letters",
                    "threads", "document_versions", "documents", "chunks", "bsl_calls", "bsl_methods", "md_objects")


@app.command("reset-knowledge")
def reset_knowledge(yes: bool = typer.Option(False, "--yes", help="Подтверждение: без него ничего не удаляется"),
                    materials: bool = typer.Option(True, help="Убрать и реестр загрузок (файлы на диске остаются)")):
    """Очистить базу знаний: фрагменты, письма и ветки, граф, реестры (и реестр загрузок). Обращения, контакты и
    контуры не трогаются."""
    if not yes:
        typer.echo("Удалит все фрагменты, письма и ветки, документы и редакции, граф, реестры тест-кейсов и требований"
                   + (" и реестр загруженных материалов" if materials else "")
                   + ". Обращения, контакты и контуры останутся. Повторите с --yes.")
        raise typer.Exit(1)
    with _connect() as g:
        g.init_schema()
        for t in KNOWLEDGE_TABLES:
            g.conn.execute(f"DELETE FROM {t}")
        if materials:  # обращения ссылаются на материалы (kb_material_id) — ссылки обнулятся
            g.conn.execute("DELETE FROM materials")
    typer.echo("База знаний очищена")


@app.command("contours")
def contours_cmd(add: str = typer.Option(None, help="Добавить: «вид:название», вид — system, subsystem, process "
                                                    "или project"),
                 seed_catalog: bool = typer.Option(False, "--seed", help="Стартовый справочник: УТ 11, БП 3.0, ЗУП 3, "
                                                                          "инфраструктура и их блоки"),
                 parent: int = typer.Option(None, help="id родительского контура для --add"),
                 aliases: str = typer.Option("", help="Псевдонимы через запятую для --add"),
                 notes: str = typer.Option(None, help="Пояснения для агента для --add")):
    """Справочник контуров: показать или добавить."""
    from copilot1c.contours import ContourError, ContourRegistry

    s = get_settings()
    with _connect() as g:
        reg = ContourRegistry(g.conn, s.project)
        if seed_catalog:
            from copilot1c.contour_catalog import seed

            r = seed(g.conn, s.project)
            typer.echo(f"Добавлено систем: {r['systems']}, блоков: {r['subsystems']}, псевдонимов: {r['aliases']}")
        if add:
            kind, _, name = add.partition(":")
            try:
                c = reg.create({"kind": kind.strip(), "name": name, "parent_id": parent,
                                "aliases": [a for a in aliases.split(",") if a.strip()], "notes": notes})
            except ContourError as exc:
                raise typer.BadParameter(str(exc)) from exc
            typer.echo(f"Добавлен: {c['id']} {c['kind_label']} «{c['name']}»")
            return
        for c in reg.list(include_inactive=True):
            extra = (f" ← {c['parent_id']}" if c["parent_id"] else "") + (f" ({', '.join(c['aliases'])})"
                                                                           if c["aliases"] else "")
            typer.echo(f"{c['id']:>4} {c['kind_label']:8} {c['name']}{extra}{'' if c['active'] else ' [выключен]'}")


@app.command("link-issue-emails")
def link_issue_emails(index: bool = typer.Option(True, help="Новые письма — и в базу поиска (нужны ключи AI Studio)")):
    """Письма, уже приложенные к обращениям, — в ветки переписки; ветки — к обращениям; номера заявок из темы —
    в обращения. После этого ответы по той же переписке узнаются как обновления (один раз после обновления ядра)."""
    from pathlib import Path as _P

    from copilot1c.email_intake import is_email_file
    from copilot1c.mail_triage import link_email
    from copilot1c.search import PgIndex

    s = get_settings()
    with _connect() as g:
        idx = PgIndex(g.conn, s) if index and s.yc_api_key and s.yc_folder_id else None
        rows = g.query("""SELECT a.issue_id, a.filename, a.path FROM issue_attachments a JOIN issues i ON i.id = a.issue_id
                          WHERE i.project = %s ORDER BY a.issue_id, a.id""", (s.project,))
        done = 0
        for r in rows:
            if not is_email_file(r["filename"]):
                continue
            path = _P(r["path"])
            if not path.is_file():
                typer.echo(f"ОБР-{r['issue_id']:04d}: нет файла {r['path']}", err=True)
                continue
            try:
                res = link_email(g.conn, s, r["issue_id"], r["filename"], path.read_bytes(), index=idx)
            except Exception as exc:  # noqa: BLE001 — одно письмо не останавливает остальные
                g.conn.rollback()
                typer.echo(f"ОБР-{r['issue_id']:04d} «{r['filename']}»: ошибка {type(exc).__name__}: {str(exc)[:300]}",
                           err=True)
                continue
            done += 1
            typer.echo(f"ОБР-{r['issue_id']:04d} «{r['filename']}»: ветки {res['threads']}, новых писем "
                       f"{res.get('letters_new', 0)}" + (f", номера заявок {', '.join(res['refs'])}" if res["refs"] else ""))
    typer.echo(f"Писем обработано: {done}")


@app.command("suggest-issue-contours")
def suggest_issue_contours(apply: bool = typer.Option(False, "--apply", help="Записать предложения в обращения "
                                                                           "без системы"),
                           llm: bool = typer.Option(True, help="Уточнять моделью спорные случаи")):
    """Система и подсистема для уже заведённых обращений: показать предложения (или записать с --apply)."""
    from copilot1c.contours import suggest
    from copilot1c.issues import IssueRegistry

    s = get_settings()
    with _connect() as g:
        reg = IssueRegistry(g.conn, s.project)
        rows = g.query("SELECT id, version, title, description, error_text, objects, contours FROM issues "
                       "WHERE project = %s ORDER BY id", (s.project,))
        done = 0
        for r in rows:
            if r["contours"]:
                continue
            text = "\n".join(x for x in (r["title"], r["description"], r["error_text"]) if x)
            res = suggest(g.conn, s.project, text, r["objects"] or [], settings=s, use_llm=llm)
            label = "; ".join(res["labels"]) or "не определено" + (f" (новый пункт? {res['new']['label']})"
                                                                     if res["new"] else "")
            typer.echo(f"ОБР-{r['id']:04d} «{r['title'][:60]}» → {label}")
            if apply and res["contours"]:
                reg.update(r["id"], {"contours": res["contours"]}, r["version"], actor="система",
                           comment="Система определена автоматически: " + "; ".join(res["labels"]))
                done += 1
    typer.echo(f"Записано: {done}" if apply else "Ничего не записано — повторите с --apply")


@app.command("search")
def search_cmd(query: str, k: int = typer.Option(10), contour: list[int] = typer.Option(None, help="id контура"),
               superseded: bool = typer.Option(False, help="Включать заменённые редакции")):
    """Поиск по базе так, как его видит агент: место в векторном и лексическом списках, итог слияния."""
    from copilot1c.retrieval import smart_search, source_label
    from copilot1c.search import PgIndex

    s = get_settings()
    with _connect() as g:
        index = PgIndex(g.conn, s)
        statuses = ("active", "superseded") if superseded else ("active",)
        hits = smart_search(lambda q, f, kk: index.search(q, filters=f, k=kk, contours=contour or None,
                                                          statuses=statuses), query, {"project": s.project}, k)
    for i, h in enumerate(hits, 1):
        r = h.get("ranks", {})
        typer.echo(f"{i:>2}. {h['score']:.4f} [вектор {r.get('vector') or '–'} / слова {r.get('lexical') or '–'}] "
                   f"{source_label(h['attributes'], h['text'])}")


@app.command("ask")
def ask(question: str, dumps_root: Path = typer.Option(Path("data/dumps")),
        trace: bool = typer.Option(False, help="Показать вызовы инструментов агентом")):
    """Задать вопрос агенту (нужен PostgreSQL: база поиска, граф, реестры, обращения)."""
    from copilot1c.agent.tools import ToolContext, run_agent

    s = get_settings()
    g = _connect()
    try:
        result = run_agent(question, ToolContext(s, dumps_root, g))
        typer.echo(result.answer)
        if trace:
            typer.echo(f"\n— шагов модели: {result.steps}", err=True)
            for t in result.trace:
                status = "повтор" if t.get("repeat") else t.get("error") or f"{t.get('result_chars', 0)} симв."
                typer.echo(f"  {t['tool']}({t['args']}) → {status}", err=True)
    finally:
        g.close()


@app.command("serve")
def serve(host: str = typer.Option("127.0.0.1", help="Только localhost: наружу ядро не выставляется"),
          port: int = typer.Option(8100)):
    """Запустить демон ядра: HTTP API для веба, бота и MCP (под systemd — сервис copilot1c-core)."""
    try:
        import uvicorn

        from copilot1c.server import create_app
    except ImportError as exc:
        raise typer.BadParameter("Нужны зависимости демона: uv sync --extra server") from exc
    import logging

    logging.basicConfig(level=logging.INFO, format="%(levelname)s:     %(name)s: %(message)s")
    uvicorn.run(create_app(start_worker=True), host=host, port=port, log_level="info")


@app.command("classify")
def classify_cmd(text: str, llm: bool = typer.Option(True, help="Уточнять моделью, если эвристики не уверены")):
    """Тип сообщения чата, как его видит ядро: эвристики, вызов модели (COPILOT_MODEL_BATCH), черновик обращения."""
    import json as _json

    from copilot1c.intent import classify

    s = get_settings()
    res = classify(text, s, use_llm=llm)
    typer.echo(_json.dumps(res, ensure_ascii=False, indent=2))


@app.command("eval")
def eval_cmd(golden: Path = typer.Argument(..., help="JSON с эталонными вопросами (см. tests/eval/example.json)"),
             answers: bool = typer.Option(False, help="Проверять и ответы агента (дольше и дороже)"),
             k: int = typer.Option(10, help="Сколько чанков смотреть в поиске"),
             dumps_root: Path = typer.Option(Path("data/dumps"))):
    """Оценка качества: recall@k поиска и наличие обязательных фактов в ответах агента."""
    from copilot1c import eval as ev
    from copilot1c.retrieval import smart_search
    from copilot1c.search import PgIndex, search_fn

    s = get_settings()
    cases = ev.load_cases(golden)
    store = _connect()
    raw = search_fn(PgIndex(store.conn, s))

    def search(question: str, filters: dict, top_k: int) -> list[dict]:
        return smart_search(raw, question, {"project": s.project, **filters}, top_k)

    answer = None
    if answers:
        from copilot1c.agent.tools import ToolContext, run_agent

        ctx = ToolContext(s, dumps_root, store)

        def answer(question: str):
            return run_agent(question, ctx)

    typer.echo(f"Вопросов: {len(cases)}")
    try:
        results = ev.run(cases, search, answer, k=k, progress=typer.echo)
    finally:
        store.close()
    typer.echo(ev.report_text(results, k))
    typer.echo(f"Подробно: {ev.save(results, k, Path(s.cache_dir or '.cache') / 'eval')}")


@app.command("work-items")
def work_items(status: str = typer.Option(None, help="Фильтр по статусу: ready / in_progress / done / blocked"),
               priority: str = typer.Option(None, help="Фильтр по приоритету: low / medium / high / critical"),
               ready_only: bool = typer.Option(False, "--ready-only", help="Скрыть те, у которых есть незакрытые depends_on"),
               limit: int = typer.Option(50, help="Максимум строк")):
    """Показать очередь WorkItem (только чтение)."""
    from copilot1c.projects import list_work_items

    with _connect() as g:
        items = list_work_items(g.conn, status=status, limit=limit)
        if priority:
            items = [it for it in items if it.get("priority") == priority]
        if ready_only:
            # оставить только те, у которых нет depends_on или все done
            filtered = []
            for it in items:
                deps = it.get("depends_on") or []
                if not deps:
                    filtered.append(it)
                    continue
                rows = g.conn.execute(
                    "SELECT id FROM work_items WHERE id = ANY(%s) AND status = 'done'",
                    (deps,)
                ).fetchall()
                done_ids = {r["id"] for r in rows}
                if set(deps) <= done_ids:
                    filtered.append(it)
            items = filtered
    if not items:
        typer.echo("WorkItem не найдены")
        return
    from copilot1c.projects import get_task, get_epic, get_project
    prio_order = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    enriched = []
    for it in items:
        proj_prio = ""
        if it.get("parent_task_id"):
            task = get_task(g.conn, it["parent_task_id"])
            if task and task.get("epic_id"):
                epic = get_epic(g.conn, task["epic_id"])
                if epic and epic.get("project_id"):
                    proj = get_project(g.conn, epic["project_id"])
                    if proj:
                        proj_prio = proj.get("priority", "")
        enriched.append((it, proj_prio))
    # Сортировка: приоритет проекта → приоритет WorkItem → наличие незакрытых зависимостей (готовые выше)
    def _has_open_deps(it):
        deps = it.get("depends_on") or []
        if not deps:
            return 0
        rows = g.conn.execute(
            "SELECT id FROM work_items WHERE id = ANY(%s) AND status = 'done'",
            (deps,)
        ).fetchall()
        done_ids = {r["id"] for r in rows}
        return 0 if set(deps) <= done_ids else 1
    enriched.sort(key=lambda x: (
        prio_order.get(x[1], 9),
        prio_order.get(x[0].get("priority"), 9),
        _has_open_deps(x[0]),
        x[0]["id"],
    ))
    for it, proj_prio in enriched:
        deps = it.get("depends_on") or []
        deps_str = f" deps:{','.join(map(str, deps))}" if deps else ""
        typer.echo(f"{it['id']:>4}  {it['status']:<12}  {it['priority']:<8}  {proj_prio:<8}  {it['title']}{deps_str}")
    typer.echo(f"Всего: {len(items)}", err=True)


@app.command("work-item-create")
def work_item_create(title: str = typer.Argument(..., help="Заголовок WorkItem"),
                     description: str = typer.Argument(..., help="Чёткая инструкция"),
                     priority: str = typer.Option(None, help="priority: low / medium / high / critical (если не указан и есть parent — берётся от проекта)"),
                     parent: int = typer.Option(None, help="parent_task_id (опционально)")):
    """Создать WorkItem."""
    from copilot1c.projects import create_work_item, get_task, get_epic, get_project

    with _connect() as g:
        final_priority = priority
        if final_priority is None and parent is not None:
            task = get_task(g.conn, parent)
            if task and task.get("epic_id"):
                epic = get_epic(g.conn, task["epic_id"])
                if epic and epic.get("project_id"):
                    proj = get_project(g.conn, epic["project_id"])
                    if proj:
                        final_priority = proj.get("priority", "medium")
        if final_priority is None:
            final_priority = "medium"
        item = create_work_item(
            g.conn,
            title=title,
            description=description,
            priority=final_priority,
            parent_task_id=parent,
            created_by="operator",
            source_type="manual",
        )
    typer.echo(f"Создан WorkItem #{item['id']}: {item['title']} [{item['status']}] приоритет {item.get('priority')}")


@app.command("work-item-status")
def work_item_status(item_id: int = typer.Argument(..., help="ID WorkItem"),
                     status: str = typer.Argument(..., help="Новый статус: ready / in_progress / done / blocked")):
    """Изменить статус WorkItem. При переходе в done автоматически разблокирует зависимые."""
    from copilot1c.projects import update_work_item_status

    with _connect() as g:
        item = update_work_item_status(g.conn, item_id, status)
    if item is None:
        typer.echo(f"WorkItem #{item_id} не найден", err=True)
        raise typer.Exit(1)
    typer.echo(f"WorkItem #{item['id']}: {item['title']} → {item['status']}")
    unblocked = item.get("_unblocked") or []
    if unblocked:
        typer.echo("Разблокированы:")
        for uid in unblocked:
            typer.echo(f"  #{uid}")


@app.command("work-item-result")
def work_item_result(item_id: int = typer.Argument(..., help="ID WorkItem"),
                     result: str = typer.Argument(None, help="Результат выполнения (опционально)"),
                     notes: str = typer.Option(None, "--notes", help="Заметки оператора")):
    """Записать result и/или notes у WorkItem. Если в тексте есть «факт: ключ = значение» — предлагает сохранить."""
    from copilot1c.projects import set_work_item_result
    import re

    if result is None and notes is None:
        typer.echo("Нужно указать result и/или --notes", err=True)
        raise typer.Exit(1)
    with _connect() as g:
        item = set_work_item_result(g.conn, item_id, result=result, notes=notes)
    if item is None:
        typer.echo(f"WorkItem #{item_id} не найден", err=True)
        raise typer.Exit(1)
    typer.echo(f"WorkItem #{item['id']}: результат записан")
    # поиск «факт: ключ = значение»
    text_to_scan = (result or "") + " " + (notes or "")
    matches = re.findall(r"факт:\s*([^=]+?)\s*=\s*(.+)", text_to_scan, re.IGNORECASE)
    if matches:
        typer.echo("Найдены возможные факты:")
        for key, value in matches:
            key, value = key.strip(), value.strip()
            typer.echo(f"  {key} = {value}")
            typer.echo(f'  → сохранить: infra-fact-add "{key}" "{value}"')


@app.command("work-item-parent")
def work_item_parent(item_id: int = typer.Argument(..., help="ID WorkItem"),
                     parent_task_id: int = typer.Argument(..., help="ID Task/Subtask, к которому привязать")):
    """Привязать существующий WorkItem к Task (установить parent_task_id)."""
    from copilot1c.projects import get_work_item

    with _connect() as g:
        item = get_work_item(g.conn, item_id)
        if item is None:
            typer.echo(f"WorkItem #{item_id} не найден", err=True)
            raise typer.Exit(1)
        g.conn.execute(
            "UPDATE work_items SET parent_task_id = %s, updated_at = CURRENT_TIMESTAMP WHERE id = %s",
            (parent_task_id, item_id)
        )
        g.conn.commit()
    typer.echo(f"WorkItem #{item_id}: привязан к Task #{parent_task_id}")


@app.command("work-item-priority")
def work_item_priority(item_id: int = typer.Argument(..., help="ID WorkItem"),
                       priority: str = typer.Argument(..., help="Новый приоритет: low / medium / high / critical")):
    """Изменить приоритет WorkItem."""
    from copilot1c.projects import get_work_item

    with _connect() as g:
        item = get_work_item(g.conn, item_id)
        if item is None:
            typer.echo(f"WorkItem #{item_id} не найден", err=True)
            raise typer.Exit(1)
        g.conn.execute(
            "UPDATE work_items SET priority = %s, updated_at = CURRENT_TIMESTAMP WHERE id = %s",
            (priority, item_id)
        )
        g.conn.commit()
    typer.echo(f"WorkItem #{item_id}: приоритет → {priority}")


@app.command("work-item-deps")
def work_item_deps(item_id: int = typer.Argument(..., help="ID WorkItem"),
                   deps: str = typer.Argument(None, help="Список id через запятую (например 1,5,12). Пусто — очистить")):
    """Установить или очистить depends_on у WorkItem."""
    from copilot1c.projects import get_work_item

    with _connect() as g:
        item = get_work_item(g.conn, item_id)
        if item is None:
            typer.echo(f"WorkItem #{item_id} не найден", err=True)
            raise typer.Exit(1)
        if deps is None or not deps.strip():
            arr = []
        else:
            try:
                arr = [int(x.strip()) for x in deps.split(",") if x.strip()]
            except ValueError:
                typer.echo("Ожидается список целых чисел через запятую", err=True)
                raise typer.Exit(1)
        g.conn.execute(
            "UPDATE work_items SET depends_on = %s, updated_at = CURRENT_TIMESTAMP WHERE id = %s",
            (arr, item_id)
        )
        g.conn.commit()
    if arr:
        typer.echo(f"WorkItem #{item_id}: depends_on → {arr}")
    else:
        typer.echo(f"WorkItem #{item_id}: depends_on очищен")


@app.command("work-item-ready")
def work_item_ready(item_id: int = typer.Argument(..., help="ID WorkItem")):
    """Проверить, можно ли брать WorkItem в работу (все depends_on в статусе done). Только чтение."""
    from copilot1c.projects import get_work_item

    with _connect() as g:
        item = get_work_item(g.conn, item_id)
        if item is None:
            typer.echo(f"WorkItem #{item_id} не найден", err=True)
            raise typer.Exit(1)
        deps = item.get("depends_on") or []
        if not deps:
            typer.echo(f"WorkItem #{item_id}: можно брать (нет зависимостей)")
            return
        # проверить статусы зависимостей
        rows = g.conn.execute(
            "SELECT id, status FROM work_items WHERE id = ANY(%s)",
            (deps,)
        ).fetchall()
        by_id = {r["id"]: r["status"] for r in rows}
        not_done = [str(d) for d in deps if by_id.get(d) != "done"]
        missing = [str(d) for d in deps if d not in by_id]
        if not_done or missing:
            parts = []
            if not_done:
                parts.append(f"не done: {', '.join(not_done)}")
            if missing:
                parts.append(f"не найдены: {', '.join(missing)}")
            typer.echo(f"WorkItem #{item_id}: нельзя ({'; '.join(parts)})")
        else:
            typer.echo(f"WorkItem #{item_id}: можно брать (все зависимости done)")


@app.command("work-item")
def work_item(item_id: int = typer.Argument(..., help="ID WorkItem")):
    """Показать карточку WorkItem."""
    from copilot1c.projects import get_work_item

    with _connect() as g:
        item = get_work_item(g.conn, item_id)
    if item is None:
        typer.echo(f"WorkItem #{item_id} не найден", err=True)
        raise typer.Exit(1)
    typer.echo(f"#{item['id']}  {item['title']}")
    typer.echo(f"Статус: {item['status']}   Приоритет: {item['priority']}   Создан: {item.get('created_by', '')}")
    if item.get("description"):
        typer.echo(f"\nИнструкция:\n{item['description']}")
    if item.get("result"):
        typer.echo(f"\nРезультат:\n{item['result']}")
    if item.get("notes"):
        typer.echo(f"\nЗаметки:\n{item['notes']}")
    deps = item.get("depends_on") or []
    if deps:
        typer.echo(f"Зависит от: {', '.join(map(str, deps))}")
    if item.get("parent_task_id"):
        typer.echo(f"\nParent task: {item['parent_task_id']}")
        # Показать приоритет родительского проекта, если есть цепочка
        from copilot1c.projects import get_task, get_epic, get_project
        task = get_task(g.conn, item["parent_task_id"])
        if task and task.get("epic_id"):
            epic = get_epic(g.conn, task["epic_id"])
            if epic and epic.get("project_id"):
                proj = get_project(g.conn, epic["project_id"])
                if proj:
                    typer.echo(f"Проект: #{proj['id']}  {proj['title']}  ({proj.get('priority', 'medium')})")


@app.command("research-tasks")
def research_tasks(status: str = typer.Option(None, help="Фильтр по статусу"),
                   limit: int = typer.Option(50)):
    """Показать Research Task."""
    from copilot1c.projects import list_research_tasks

    with _connect() as g:
        items = list_research_tasks(g.conn, status=status, limit=limit)
    if not items:
        typer.echo("Research Task не найдены")
        return
    for it in items:
        typer.echo(f"{it['id']:>4}  {it.get('status', ''):<12}  {it['title']}")
    typer.echo(f"Всего: {len(items)}", err=True)


@app.command("research-task-create")
def research_task_create(title: str = typer.Argument(..., help="Заголовок"),
                         question: str = typer.Argument(..., help="Вопрос / цель исследования")):
    """Создать Research Task."""
    from copilot1c.projects import create_research_task

    with _connect() as g:
        item = create_research_task(g.conn, title=title, question=question, created_by="operator")
    typer.echo(f"Создан Research Task #{item['id']}: {item['title']}")


@app.command("recurring-tasks")
def recurring_tasks(limit: int = typer.Option(50)):
    """Показать Recurring Task."""
    from copilot1c.projects import list_recurring_tasks

    with _connect() as g:
        items = list_recurring_tasks(g.conn, limit=limit)
    if not items:
        typer.echo("Recurring Task не найдены")
        return
    for it in items:
        sched = it.get("schedule") or ""
        status = it.get("status") or ""
        typer.echo(f"{it['id']:>4}  {status:<10}  {sched:<15}  {it['title']}")
    typer.echo(f"Всего: {len(items)}", err=True)


@app.command("recurring-task-create")
def recurring_task_create(title: str = typer.Argument(..., help="Заголовок"),
                          schedule: str = typer.Argument(..., help="Расписание (cron)"),
                          description: str = typer.Option(None, "--description", help="Описание")):
    """Создать Recurring Task."""
    from copilot1c.projects import create_recurring_task

    with _connect() as g:
        item = create_recurring_task(
            g.conn,
            title=title,
            schedule=schedule,
            description=description,
            created_by="operator",
        )
    typer.echo(f"Создан Recurring Task #{item['id']}: {item['title']}")


@app.command("projects")
def projects(status: str = typer.Option(None), limit: int = typer.Option(50)):
    """Показать проекты."""
    from copilot1c.projects import list_projects

    s = get_settings()
    with _connect() as g:
        items = list_projects(g.conn, s.project, status=status, limit=limit)
    if not items:
        typer.echo("Проекты не найдены")
        return
    for it in items:
        typer.echo(f"{it['id']:>4}  {it.get('status', ''):<12}  {it.get('priority', 'medium'):<8}  {it['title']}")
    typer.echo(f"Всего: {len(items)}", err=True)


@app.command("project-create")
def project_create(title: str = typer.Argument(...), description: str = typer.Argument(None)):
    """Создать проект."""
    from copilot1c.projects import create_project

    s = get_settings()
    with _connect() as g:
        item = create_project(g.conn, s.project, title, description, created_by="operator")
    typer.echo(f"Создан проект #{item['id']}: {item['title']}")


@app.command("epics")
def epics(project_id: int = typer.Option(..., "--project", help="ID проекта"),
          status: str = typer.Option(None), limit: int = typer.Option(50)):
    """Показать Epic проекта."""
    from copilot1c.projects import list_epics

    with _connect() as g:
        items = list_epics(g.conn, project_id, status=status, limit=limit)
    if not items:
        typer.echo("Epic не найдены")
        return
    for it in items:
        typer.echo(f"{it['id']:>4}  {it.get('status', ''):<12}  {it['title']}")
    typer.echo(f"Всего: {len(items)}", err=True)


@app.command("epic-create")
def epic_create(project_id: int = typer.Argument(..., help="ID проекта"),
                title: str = typer.Argument(...), description: str = typer.Argument(None)):
    """Создать Epic."""
    from copilot1c.projects import create_epic

    with _connect() as g:
        item = create_epic(g.conn, project_id, title, description, created_by="operator")
    typer.echo(f"Создан Epic #{item['id']}: {item['title']}")


@app.command("tasks")
def tasks(epic_id: int = typer.Option(None, "--epic"),
          parent: int = typer.Option(None, "--parent"),
          kind: str = typer.Option(None), limit: int = typer.Option(50)):
    """Показать Task/Subtask."""
    from copilot1c.projects import list_tasks

    with _connect() as g:
        items = list_tasks(g.conn, epic_id=epic_id, parent_id=parent, kind=kind, limit=limit)
    if not items:
        typer.echo("Task не найдены")
        return
    for it in items:
        typer.echo(f"{it['id']:>4}  {it.get('kind', ''):<8}  {it['title']}")
    typer.echo(f"Всего: {len(items)}", err=True)


@app.command("task-create")
def task_create(epic_id: int = typer.Argument(..., help="ID Epic"),
                title: str = typer.Argument(...),
                description: str = typer.Argument(None),
                parent: int = typer.Option(None, "--parent", help="ID родительской задачи (для subtask)"),
                kind: str = typer.Option("task", help="task / subtask")):
    """Создать Task или Subtask."""
    from copilot1c.projects import create_task

    with _connect() as g:
        item = create_task(g.conn, epic_id, title, description, parent_id=parent, kind=kind, created_by="operator")
    typer.echo(f"Создан {item.get('kind', 'task')} #{item['id']}: {item['title']}")


@app.command("project")
def project(project_id: int = typer.Argument(..., help="ID проекта")):
    """Показать карточку проекта."""
    from copilot1c.projects import get_project, list_epics

    with _connect() as g:
        item = get_project(g.conn, project_id)
        if item is None:
            typer.echo(f"Проект #{project_id} не найден", err=True)
            raise typer.Exit(1)
        epics = list_epics(g.conn, project_id, limit=20)
    typer.echo(f"#{item['id']}  {item['title']}")
    typer.echo(f"Статус: {item.get('status', '')}   Приоритет: {item.get('priority', 'medium')}   Создан: {item.get('created_by', '')}")
    if item.get("description"):
        typer.echo(f"\nОписание:\n{item['description']}")
    if epics:
        typer.echo("\nEpic:")
        for e in epics:
            typer.echo(f"  {e['id']:>4}  {e.get('status', ''):<12}  {e['title']}")


@app.command("epic")
def epic(epic_id: int = typer.Argument(..., help="ID Epic")):
    """Показать карточку Epic."""
    from copilot1c.projects import get_epic, list_tasks

    with _connect() as g:
        item = get_epic(g.conn, epic_id)
        if item is None:
            typer.echo(f"Epic #{epic_id} не найден", err=True)
            raise typer.Exit(1)
        tasks = list_tasks(g.conn, epic_id=epic_id, limit=30)
    typer.echo(f"#{item['id']}  {item['title']}")
    typer.echo(f"Статус: {item.get('status', '')}   Проект: {item.get('project_id')}   Создан: {item.get('created_by', '')}")
    if item.get("description"):
        typer.echo(f"\nОписание:\n{item['description']}")
    if item.get("result"):
        typer.echo(f"\nРезультат:\n{item['result']}")
    if tasks:
        typer.echo("\nЗадачи:")
        for t in tasks:
            typer.echo(f"  {t['id']:>4}  {t.get('kind', ''):<8}  {t['title']}")


@app.command("task")
def task(task_id: int = typer.Argument(..., help="ID Task")):
    """Показать карточку Task/Subtask."""
    from copilot1c.projects import get_task, list_tasks, list_work_items

    with _connect() as g:
        item = get_task(g.conn, task_id)
        if item is None:
            typer.echo(f"Task #{task_id} не найден", err=True)
            raise typer.Exit(1)
        children = list_tasks(g.conn, parent_id=task_id, limit=20)
        all_wi = list_work_items(g.conn, limit=200)
        linked = [w for w in all_wi if w.get("parent_task_id") == task_id]
    typer.echo(f"#{item['id']}  {item['title']}")
    typer.echo(f"Вид: {item.get('kind', '')}   Epic: {item.get('epic_id')}   Создан: {item.get('created_by', '')}")
    if item.get("parent_id"):
        typer.echo(f"Родитель: {item['parent_id']}")
    if item.get("description"):
        typer.echo(f"\nОписание:\n{item['description']}")
    if item.get("result"):
        typer.echo(f"\nРезультат:\n{item['result']}")
    if children:
        typer.echo("\nПодзадачи:")
        for c in children:
            typer.echo(f"  {c['id']:>4}  {c.get('kind', ''):<8}  {c['title']}")
    if linked:
        typer.echo("\nWorkItem:")
        for w in linked:
            typer.echo(f"  {w['id']:>4}  {w['status']:<12}  {w['title']}")


@app.command("research-task")
def research_task(task_id: int = typer.Argument(..., help="ID Research Task")):
    """Показать карточку Research Task."""
    from copilot1c.projects import get_research_task

    with _connect() as g:
        item = get_research_task(g.conn, task_id)
    if item is None:
        typer.echo(f"Research Task #{task_id} не найден", err=True)
        raise typer.Exit(1)
    typer.echo(f"#{item['id']}  {item['title']}")
    typer.echo(f"Статус: {item.get('status', '')}   Создан: {item.get('created_by', '')}")
    if item.get("question"):
        typer.echo(f"\nВопрос:\n{item['question']}")
    if item.get("result"):
        typer.echo(f"\nРезультат:\n{item['result']}")
    if item.get("parent_id"):
        typer.echo(f"\nParent: {item['parent_id']}")


@app.command("recurring-task")
def recurring_task(task_id: int = typer.Argument(..., help="ID Recurring Task")):
    """Показать карточку Recurring Task."""
    from copilot1c.projects import get_recurring_task

    with _connect() as g:
        item = get_recurring_task(g.conn, task_id)
    if item is None:
        typer.echo(f"Recurring Task #{task_id} не найден", err=True)
        raise typer.Exit(1)
    typer.echo(f"#{item['id']}  {item['title']}")
    typer.echo(f"Статус: {item.get('status', '')}   Расписание: {item.get('schedule', '')}   Создан: {item.get('created_by', '')}")
    if item.get("description"):
        typer.echo(f"\nОписание:\n{item['description']}")
    if item.get("infra_ref"):
        typer.echo(f"\nИнфраструктура: {item['infra_ref']}")
    if item.get("condition"):
        typer.echo(f"Условие: {item['condition']}")


@app.command("research-task-status")
def research_task_status(task_id: int = typer.Argument(..., help="ID Research Task"),
                         status: str = typer.Argument(..., help="Новый статус: open / in_progress / done / blocked")):
    """Изменить статус Research Task."""
    from copilot1c.projects import update_research_task_status

    with _connect() as g:
        item = update_research_task_status(g.conn, task_id, status)
    if item is None:
        typer.echo(f"Research Task #{task_id} не найден", err=True)
        raise typer.Exit(1)
    typer.echo(f"Research Task #{item['id']}: {item['title']} → {item['status']}")


@app.command("research-task-priority")
def research_task_priority(task_id: int = typer.Argument(..., help="ID Research Task"),
                           priority: str = typer.Argument(..., help="Новый приоритет: low / medium / high / critical")):
    """Изменить приоритет Research Task."""
    from copilot1c.projects import get_research_task

    with _connect() as g:
        item = get_research_task(g.conn, task_id)
        if item is None:
            typer.echo(f"Research Task #{task_id} не найден", err=True)
            raise typer.Exit(1)
        g.conn.execute(
            "UPDATE research_tasks SET priority = %s, updated_at = CURRENT_TIMESTAMP WHERE id = %s",
            (priority, task_id)
        )
        g.conn.commit()
    typer.echo(f"Research Task #{task_id}: приоритет → {priority}")


@app.command("recurring-task-status")
def recurring_task_status(task_id: int = typer.Argument(..., help="ID Recurring Task"),
                          status: str = typer.Argument(..., help="Новый статус: active / paused / disabled")):
    """Изменить статус Recurring Task."""
    from copilot1c.projects import update_recurring_task_status

    with _connect() as g:
        item = update_recurring_task_status(g.conn, task_id, status)
    if item is None:
        typer.echo(f"Recurring Task #{task_id} не найден", err=True)
        raise typer.Exit(1)
    typer.echo(f"Recurring Task #{item['id']}: {item['title']} → {item['status']}")


@app.command("recurring-task-priority")
def recurring_task_priority(task_id: int = typer.Argument(..., help="ID Recurring Task"),
                            priority: str = typer.Argument(..., help="Новый приоритет: low / medium / high / critical")):
    """Изменить приоритет Recurring Task."""
    from copilot1c.projects import get_recurring_task

    with _connect() as g:
        item = get_recurring_task(g.conn, task_id)
        if item is None:
            typer.echo(f"Recurring Task #{task_id} не найден", err=True)
            raise typer.Exit(1)
        g.conn.execute(
            "UPDATE recurring_tasks SET priority = %s, updated_at = CURRENT_TIMESTAMP WHERE id = %s",
            (priority, task_id)
        )
        g.conn.commit()
    typer.echo(f"Recurring Task #{task_id}: приоритет → {priority}")


@app.command("research-task-result")
def research_task_result(task_id: int = typer.Argument(..., help="ID Research Task"),
                         result: str = typer.Argument(..., help="Результат исследования")):
    """Записать result у Research Task."""
    from copilot1c.projects import set_research_task_result

    with _connect() as g:
        item = set_research_task_result(g.conn, task_id, result)
    if item is None:
        typer.echo(f"Research Task #{task_id} не найден", err=True)
        raise typer.Exit(1)
    typer.echo(f"Research Task #{item['id']}: результат записан")


@app.command("project-status")
def project_status(project_id: int = typer.Argument(..., help="ID проекта"),
                   status: str = typer.Argument(..., help="Новый статус: active / archived / done")):
    """Изменить статус проекта."""
    from copilot1c.projects import update_project_status

    with _connect() as g:
        item = update_project_status(g.conn, project_id, status)
    if item is None:
        typer.echo(f"Проект #{project_id} не найден", err=True)
        raise typer.Exit(1)
    typer.echo(f"Проект #{item['id']}: {item['title']} → {item['status']}")


@app.command("epic-status")
def epic_status(epic_id: int = typer.Argument(..., help="ID Epic"),
                status: str = typer.Argument(..., help="Новый статус: open / in_progress / done / cancelled")):
    """Изменить статус Epic."""
    from copilot1c.projects import update_epic_status

    with _connect() as g:
        item = update_epic_status(g.conn, epic_id, status)
    if item is None:
        typer.echo(f"Epic #{epic_id} не найден", err=True)
        raise typer.Exit(1)
    typer.echo(f"Epic #{item['id']}: {item['title']} → {item['status']}")


@app.command("epic-priority")
def epic_priority(epic_id: int = typer.Argument(..., help="ID Epic"),
                  priority: str = typer.Argument(..., help="Новый приоритет: low / medium / high / critical")):
    """Изменить приоритет Epic."""
    from copilot1c.projects import get_epic

    with _connect() as g:
        item = get_epic(g.conn, epic_id)
        if item is None:
            typer.echo(f"Epic #{epic_id} не найден", err=True)
            raise typer.Exit(1)
        g.conn.execute(
            "UPDATE epics SET priority = %s, updated_at = CURRENT_TIMESTAMP WHERE id = %s",
            (priority, epic_id)
        )
        g.conn.commit()
    typer.echo(f"Epic #{epic_id}: приоритет → {priority}")


@app.command("task-status")
def task_status(task_id: int = typer.Argument(..., help="ID Task/Subtask"),
                status: str = typer.Argument(..., help="Новый статус: open / in_progress / done / blocked / cancelled")):
    """Изменить статус Task/Subtask."""
    from copilot1c.projects import update_task_status

    with _connect() as g:
        item = update_task_status(g.conn, task_id, status)
    if item is None:
        typer.echo(f"Task #{task_id} не найден", err=True)
        raise typer.Exit(1)
    typer.echo(f"Task #{item['id']}: {item['title']} → {item['status']}")


@app.command("task-priority")
def task_priority(task_id: int = typer.Argument(..., help="ID Task/Subtask"),
                  priority: str = typer.Argument(..., help="Новый приоритет: low / medium / high / critical")):
    """Изменить приоритет Task/Subtask."""
    from copilot1c.projects import get_task

    with _connect() as g:
        item = get_task(g.conn, task_id)
        if item is None:
            typer.echo(f"Task #{task_id} не найден", err=True)
            raise typer.Exit(1)
        g.conn.execute(
            "UPDATE tasks SET priority = %s, updated_at = CURRENT_TIMESTAMP WHERE id = %s",
            (priority, task_id)
        )
        g.conn.commit()
    typer.echo(f"Task #{task_id}: приоритет → {priority}")


@app.command("task-result")
def task_result(task_id: int = typer.Argument(..., help="ID Task/Subtask"),
                result: str = typer.Argument(..., help="Результат выполнения")):
    """Записать result у Task/Subtask."""
    from copilot1c.projects import set_task_result

    with _connect() as g:
        item = set_task_result(g.conn, task_id, result)
    if item is None:
        typer.echo(f"Task #{task_id} не найден", err=True)
        raise typer.Exit(1)
    typer.echo(f"Task #{item['id']}: результат записан")


@app.command("epic-result")
def epic_result(epic_id: int = typer.Argument(..., help="ID Epic"),
                result: str = typer.Argument(..., help="Результат")):
    """Записать result у Epic."""
    from copilot1c.projects import set_epic_result

    with _connect() as g:
        item = set_epic_result(g.conn, epic_id, result)
    if item is None:
        typer.echo(f"Epic #{epic_id} не найден", err=True)
        raise typer.Exit(1)
    typer.echo(f"Epic #{item['id']}: результат записан")


@app.command("project-priority")
def project_priority(project_id: int = typer.Argument(..., help="ID проекта"),
                     priority: str = typer.Argument(..., help="Новый приоритет: low / medium / high / critical")):
    """Изменить приоритет проекта."""
    from copilot1c.projects import update_project_priority

    with _connect() as g:
        item = update_project_priority(g.conn, project_id, priority)
    if item is None:
        typer.echo(f"Проект #{project_id} не найден", err=True)
        raise typer.Exit(1)
    typer.echo(f"Проект #{item['id']}: {item['title']} → приоритет {item['priority']}")



@app.command("project-tree")
def project_tree(project_id: int = typer.Argument(..., help="ID проекта")):
    """Показать дерево проекта: Project → Epic → Task/Subtask → WorkItem (только чтение)."""
    from copilot1c.projects import get_project, list_epics, list_tasks, list_work_items

    with _connect() as g:
        proj = get_project(g.conn, project_id)
        if proj is None:
            typer.echo(f"Проект #{project_id} не найден", err=True)
            raise typer.Exit(1)
        epics = list_epics(g.conn, project_id, limit=100)
        all_wi = list_work_items(g.conn, limit=500)
        # preload tasks per epic while connection is open
        epic_tasks = {}
        for epic in epics:
            epic_tasks[epic["id"]] = list_tasks(g.conn, epic_id=epic["id"], limit=200)

    typer.echo(f"Проект #{proj['id']}: {proj['title']}  [{proj.get('status','')}]")
    if not epics:
        typer.echo("  (нет Epic)")
        return
    for epic in epics:
        typer.echo(f"  Epic #{epic['id']}: {epic['title']}  [{epic.get('status','')}]")
        tasks = epic_tasks.get(epic["id"], [])
        by_parent: dict = {}
        for t in tasks:
            by_parent.setdefault(t.get("parent_id"), []).append(t)
        def print_tasks(parent_id, indent):
            for t in by_parent.get(parent_id, []):
                kind = t.get("kind") or "task"
                typer.echo(f"{indent}{kind.capitalize()} #{t['id']}: {t['title']}  [{t.get('status','')}]")
                wis = [w for w in all_wi if w.get("parent_task_id") == t["id"]]
                for w in wis:
                    deps = w.get("depends_on") or []
                    deps_str = f" deps:{','.join(map(str, deps))}" if deps else ""
                    typer.echo(f"{indent}  WorkItem #{w['id']}: {w['title']}  [{w['status']}]{deps_str}")
                print_tasks(t["id"], indent + "    ")
        print_tasks(None, "    ")



@app.command("recurring-run")
def recurring_run(limit: int = typer.Option(50, help="Максимум Recurring Task для обработки")):
    """Породить WorkItem из активных Recurring Task (ручной запуск)."""
    from copilot1c.projects import run_recurring

    with _connect() as g:
        created = run_recurring(g.conn, limit=limit)
    if not created:
        typer.echo("Новых WorkItem не создано")
        return
    typer.echo(f"Создано WorkItem: {len(created)}")
    for it in created:
        typer.echo(f"  #{it['id']}  {it['title']}")


@app.command("issue-to-work-item")
def issue_to_work_item(issue_id: int = typer.Argument(..., help="ID обращения"),
                       title: str = typer.Argument(None, help="Заголовок WorkItem (если не указан — берётся из обращения)"),
                       description: str = typer.Argument(None, help="Инструкция (если не указана — краткое описание)")):
    """Создать WorkItem по обращению (source_type=issue)."""
    from copilot1c.projects import create_work_item

    with _connect() as g:
        # получить обращение
        row = g.conn.execute("SELECT id, title, description FROM issues WHERE id = %s", (issue_id,)).fetchone()
        if row is None:
            typer.echo(f"Обращение #{issue_id} не найдено", err=True)
            raise typer.Exit(1)
        w_title = title or f"[issue] {row['title'] or 'без названия'}"
        w_desc = description or (row.get("description") or f"Обращение #{issue_id}")
        item = create_work_item(
            g.conn, w_title, w_desc,
            priority="medium", created_by="operator",
            source_type="issue", source_id=str(issue_id),
        )
    typer.echo(f"Создан WorkItem #{item['id']}: {item['title']} (из обращения #{issue_id})")



@app.command("focus")
def focus(n: int = typer.Option(2, help="Сколько следующих WorkItem показать")):
    """Показать 1–2 следующих готовых WorkItem (с учётом приоритета и зависимостей). Только чтение."""
    from copilot1c.projects import list_work_items

    with _connect() as g:
        items = list_work_items(g.conn, status="ready", limit=100)
        # отфильтровать те, у которых есть незакрытые deps
        ready = []
        for it in items:
            deps = it.get("depends_on") or []
            if not deps:
                ready.append(it)
                continue
            rows = g.conn.execute(
                "SELECT id FROM work_items WHERE id = ANY(%s) AND status = 'done'", (deps,)
            ).fetchall()
            if set(deps) <= {r["id"] for r in rows}:
                ready.append(it)
        # простая сортировка по приоритету
        prio = {"critical": 0, "high": 1, "medium": 2, "low": 3}
        ready.sort(key=lambda x: (prio.get(x.get("priority"), 9), x["id"]))
        top = ready[:n]
    if not top:
        typer.echo("Нет готовых WorkItem")
        return
    typer.echo(f"Focus (следующие {len(top)}):")
    for it in top:
        typer.echo(f"  #{it['id']}  [{it['priority']}]  {it['title']}")


@app.command("plan")
def plan(n: int = typer.Option(8, help="Сколько WorkItem показать на сессию")):
    """Показать загрузку на сессию (следующие N готовых WorkItem). Только чтение."""
    from copilot1c.projects import list_work_items

    with _connect() as g:
        items = list_work_items(g.conn, status="ready", limit=200)
        ready = []
        for it in items:
            deps = it.get("depends_on") or []
            if not deps:
                ready.append(it)
                continue
            rows = g.conn.execute(
                "SELECT id FROM work_items WHERE id = ANY(%s) AND status = 'done'", (deps,)
            ).fetchall()
            if set(deps) <= {r["id"] for r in rows}:
                ready.append(it)
        prio = {"critical": 0, "high": 1, "medium": 2, "low": 3}
        ready.sort(key=lambda x: (prio.get(x.get("priority"), 9), x["id"]))
        top = ready[:n]
    if not top:
        typer.echo("Нет готовых WorkItem")
        return
    typer.echo(f"Plan (следующие {len(top)}):")
    for i, it in enumerate(top, 1):
        typer.echo(f"  {i:>2}. #{it['id']}  [{it['priority']}]  {it['title']}")


@app.command("work-items-stats")
def work_items_stats():
    """Статистика по WorkItem: сколько закрыто за сегодня/неделю, сколько в blocked. Только чтение."""
    with _connect() as g:
        rows = g.conn.execute(
            """SELECT
                 count(*) FILTER (WHERE status = 'done' AND updated_at > now() - interval '1 day') AS done_today,
                 count(*) FILTER (WHERE status = 'done' AND updated_at > now() - interval '7 days') AS done_week,
                 count(*) FILTER (WHERE status = 'blocked') AS blocked,
                 count(*) FILTER (WHERE status = 'ready') AS ready,
                 count(*) FILTER (WHERE status = 'in_progress') AS in_progress,
                 count(*) AS total
               FROM work_items"""
        ).fetchone()
    if not rows:
        typer.echo("Нет данных")
        return
    typer.echo(f"Всего: {rows['total']}")
    typer.echo(f"  ready: {rows['ready']}   in_progress: {rows['in_progress']}   blocked: {rows['blocked']}")
    typer.echo(f"  done за сегодня: {rows['done_today']}   за неделю: {rows['done_week']}")


@app.command("infra-research")
def infra_research():
    """Создать типовые Research Task по инфраструктуре (если ещё не существуют)."""
    from copilot1c.projects import create_infra_research_templates

    with _connect() as g:
        created = create_infra_research_templates(g.conn, created_by="operator")
    if not created:
        typer.echo("Новых Research Task не создано (уже существуют)")
        return
    typer.echo(f"Создано Research Task: {len(created)}")
    for it in created:
        typer.echo(f"  #{it['id']}  {it['title']}")



@app.command("infra-fact-add")
def infra_fact_add(key: str = typer.Argument(..., help="Ключ факта"),
                   value: str = typer.Argument(..., help="Значение"),
                   source: str = typer.Option(None, help="Источник (опционально)")):
    """Добавить или обновить факт об инфраструктуре."""
    from copilot1c.projects import add_infra_fact

    with _connect() as g:
        fact = add_infra_fact(g.conn, key, value, source=source, created_by="operator")
    typer.echo(f"Факт '{fact['key']}' сохранён")


@app.command("infra-facts")
def infra_facts(limit: int = typer.Option(100, help="Максимум строк")):
    """Показать факты об инфраструктуре (только чтение)."""
    from copilot1c.projects import list_infra_facts

    with _connect() as g:
        facts = list_infra_facts(g.conn, limit=limit)
    if not facts:
        typer.echo("Факты не найдены")
        return
    for f in facts:
        typer.echo(f"{f['key']}: {f['value']}")


@app.command("work-item-history")
def work_item_history(item_id: int = typer.Argument(..., help="ID WorkItem"),
                      event_type: str = typer.Option(None, "--type", help="Фильтр по типу: status_change / result"),
                      limit: int = typer.Option(20, help="Максимум событий")):
    """Показать историю изменений WorkItem (только чтение)."""
    from copilot1c.projects import list_work_item_events, get_work_item

    with _connect() as g:
        item = get_work_item(g.conn, item_id)
        if item is None:
            typer.echo(f"WorkItem #{item_id} не найден", err=True)
            raise typer.Exit(1)
        events = list_work_item_events(g.conn, item_id, limit=limit)
        if event_type:
            events = [e for e in events if e.get("event_type") == event_type]
    typer.echo(f"История WorkItem #{item_id}: {item['title']}")
    if not events:
        typer.echo("  (нет событий)")
        return
    for e in events:
        typer.echo(f"  {e['created_at']}  {e['event_type']}: {e.get('old_value','')} → {e.get('new_value','')}")



@app.command("escalate")
def escalate(item_id: int = typer.Argument(..., help="ID WorkItem"),
             reason: str = typer.Argument(None, help="Причина эскалации (опционально)")):
    """Пометить WorkItem как требующий эксперта (добавляет заметку и событие)."""
    from copilot1c.projects import get_work_item, set_work_item_result

    with _connect() as g:
        item = get_work_item(g.conn, item_id)
        if item is None:
            typer.echo(f"WorkItem #{item_id} не найден", err=True)
            raise typer.Exit(1)
        note = f"[ESCALATE] Требуется эксперт. {reason or ''}".strip()
        # дописать в notes
        old_notes = item.get("notes") or ""
        new_notes = (old_notes + "\n" + note).strip() if old_notes else note
        set_work_item_result(g.conn, item_id, notes=new_notes)
        # записать событие
        g.conn.execute(
            """INSERT INTO work_item_events (work_item_id, event_type, new_value, created_by)
               VALUES (%s, 'escalate', %s, 'operator')""",
            (item_id, reason or "требуется эксперт"),
        )
        g.conn.commit()
    typer.echo(f"WorkItem #{item_id} помечен как требующий эксперта")



@app.command("infra-fact-get")
def infra_fact_get(key: str = typer.Argument(..., help="Ключ факта")):
    """Получить факт об инфраструктуре по ключу (только чтение)."""
    from copilot1c.projects import list_infra_facts

    with _connect() as g:
        facts = list_infra_facts(g.conn, limit=500)
        fact = next((f for f in facts if f["key"].lower() == key.lower()), None)
    if fact is None:
        typer.echo(f"Факт '{key}' не найден", err=True)
        raise typer.Exit(1)
    typer.echo(f"{fact['key']}: {fact['value']}")
    if fact.get("source"):
        typer.echo(f"  источник: {fact['source']}")


if __name__ == "__main__":
    app()
