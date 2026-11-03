"""Проверка доступа к Yandex Cloud: copilot1c check-cloud и GET /health/cloud.

Каждая проба — один короткий запрос к облаку тем же ключом и каталогом, что у ядра. По набору ответов
выводится диагноз: что именно отказывает (ключ, роль, область действия ключа, биллинг, сеть, адрес или схема
авторизации OpenAI-совместимого API) и что сделать. Ключ в отчёт не попадает — только последние 6 символов,
как MASKED KEY в `yc iam api-key list`.

Пробы:
  embeddings        — эмбеддинг запроса, как при каждом поиске по базе (OpenAI-совместимый API ядра);
  chat              — модель агента (model_orchestrator), как при каждом ответе;
  chat:<модель>     — остальные модели из настроек (флаг --all-models);
  embeddings_apikey — тот же эмбеддинг с заголовком «Api-Key …» вместо «Bearer …», если основной отказал;
  embeddings_alt    — тот же эмбеддинг через другой адрес (ai.api ↔ llm.api), если основной отказал;
  native            — нативный API (foundationModels/v1/textEmbedding): отделяет отказ OpenAI-совместимого входа
                      от отказа ключу целиком;
  search_api        — Yandex Search API v2 (веб-поиск агента, погода «Секретаря»), если они включены.
"""

from __future__ import annotations

import socket
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

import httpx

from copilot1c.config import Settings

NATIVE_EMBED_URL = "https://llm.api.cloud.yandex.net/foundationModels/v1/textEmbedding"
SEARCH_URL = "https://searchapi.api.cloud.yandex.net/v2/web/search"
ALT_BASES = {"ai.api.cloud.yandex.net": "https://llm.api.cloud.yandex.net/v1",
             "llm.api.cloud.yandex.net": "https://ai.api.cloud.yandex.net/v1"}
TRACE_HEADERS = ("x-request-id", "x-server-trace-id", "x-client-request-id", "x-trace-id")
PROBE_TEXT = "проверка доступа"


@dataclass
class Probe:
    name: str
    title: str
    target: str  # адрес и модель — без ключа
    required: bool = True
    ok: bool = False
    status: int | None = None  # HTTP-код; None — запрос не дошёл
    ms: int | None = None
    error: str = ""
    request_id: str = ""
    skipped: str = ""  # причина, если проба не запускалась

    def line(self) -> str:
        if self.skipped:
            return f"·  {self.name:20} пропущено: {self.skipped}"
        mark = "✓" if self.ok else "✗"
        code = str(self.status) if self.status is not None else "—"
        tail = f"  {self.error}" if self.error else ""
        rid = f"  [request-id {self.request_id}]" if self.request_id and not self.ok else ""
        ms = f"{self.ms} мс" if self.ms is not None else ""
        return f"{mark}  {self.name:20} {code:>4}  {ms:>8}  {self.target}{tail}{rid}"


@dataclass
class Report:
    ok: bool
    checked_at: str
    folder: str
    key: str  # маска ключа
    base_url: str
    auth: str
    probes: list[Probe] = field(default_factory=list)
    diagnosis: list[str] = field(default_factory=list)
    actions: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["probes"] = [asdict(p) for p in self.probes]
        return d

    def summary(self) -> dict[str, Any]:
        """Коротко — для /health."""
        failed = [p.name for p in self.probes if not p.ok and not p.skipped and p.required]
        return {"ok": self.ok, "checked_at": self.checked_at, "failed": failed,
                "diagnosis": self.diagnosis[:1], "optional": True}


def mask_key(key: str) -> str:
    return f"…{key[-6:]}" if len(key) >= 10 else ("задан" if key else "не задан")


def _auth_value(s: Settings, scheme: str) -> str:
    return f"Api-Key {s.yc_api_key}" if scheme == "api-key" else f"Bearer {s.yc_api_key}"


def _short_error(r: httpx.Response) -> str:
    try:
        body = r.json()
    except ValueError:
        return (r.text or r.reason_phrase or "").strip().replace("\n", " ")[:200]
    err = body.get("error", body) if isinstance(body, dict) else body
    if isinstance(err, dict):
        parts = [str(err.get(k)) for k in ("message", "type", "code") if err.get(k)]
        msg = " · ".join(dict.fromkeys(parts))
        return msg[:200] or str(body)[:200]
    return str(err)[:200]


def _request_id(r: httpx.Response) -> str:
    for h in TRACE_HEADERS:
        if r.headers.get(h):
            return r.headers[h]
    return ""


def _post(c: httpx.Client, probe: Probe, url: str, *, json: dict, headers: dict[str, str]) -> Probe:
    t0 = time.monotonic()
    try:
        r = c.post(url, json=json, headers=headers)
    except httpx.TimeoutException:
        probe.error = "таймаут — облако не ответило"
    except httpx.HTTPError as exc:
        probe.error = f"запрос не дошёл: {type(exc).__name__}: {str(exc)[:150]}"
    else:
        probe.status = r.status_code
        probe.ok = r.status_code == 200
        if not probe.ok:
            probe.error = _short_error(r)
            probe.request_id = _request_id(r)
    probe.ms = int((time.monotonic() - t0) * 1000)
    return probe


def _openai_headers(s: Settings, scheme: str) -> dict[str, str]:
    # Те же заголовки, что шлёт SDK openai в ядре: ключ и каталог (OpenAI-Project)
    return {"Authorization": _auth_value(s, scheme), "OpenAI-Project": s.yc_folder_id}


def _embed_probe(c: httpx.Client, s: Settings, name: str, title: str, base: str, scheme: str,
                 required: bool) -> Probe:
    model = s.embedding_uri(s.embedding_query)
    p = Probe(name, title, f"{base}/embeddings · {model}" + (" · Api-Key" if scheme == "api-key" else ""),
              required=required)
    return _post(c, p, f"{base.rstrip('/')}/embeddings", headers=_openai_headers(s, scheme),
                 json={"model": model, "input": PROBE_TEXT, "encoding_format": "float"})


def _chat_probe(c: httpx.Client, s: Settings, name: str, model_name: str, scheme: str, required: bool) -> Probe:
    model = s.model_uri(model_name)
    p = Probe(name, f"модель {model_name}", f"{s.ai_base_url}/chat/completions · {model}", required=required)
    # Рассуждающим моделям (gpt-oss) мало пары токенов — иначе пустой ответ или ошибка длины
    return _post(c, p, f"{s.ai_base_url.rstrip('/')}/chat/completions", headers=_openai_headers(s, scheme),
                 json={"model": model, "messages": [{"role": "user", "content": "Ответь одним словом: ок"}],
                       "max_tokens": 64, "temperature": 0})


def _native_probe(c: httpx.Client, s: Settings) -> Probe:
    model = s.embedding_uri(s.embedding_query)
    p = Probe("native", "нативный API AI Studio", f"{NATIVE_EMBED_URL} · {model}", required=False)
    return _post(c, p, NATIVE_EMBED_URL, json={"modelUri": model, "text": PROBE_TEXT},
                 headers={"Authorization": f"Api-Key {s.yc_api_key}", "x-folder-id": s.yc_folder_id})


def _search_probe(c: httpx.Client, s: Settings) -> Probe:
    p = Probe("search_api", "Yandex Search API (веб-поиск, погода)", SEARCH_URL, required=False)
    # Поля и перечисления — как в web.py (полные имена значений, иначе HTTP 400)
    body = {"query": {"searchType": "SEARCH_TYPE_RU", "queryText": "погода", "familyMode": "FAMILY_MODE_STRICT",
                      "page": "0"},
            "groupSpec": {"groupMode": "GROUP_MODE_DEEP", "groupsOnPage": "1", "docsInGroup": "1"},
            "maxPassages": "1", "region": "225", "l10n": "LOCALIZATION_RU", "folderId": s.yc_folder_id,
            "responseFormat": "FORMAT_XML"}
    return _post(c, p, SEARCH_URL, json=body, headers={"Authorization": f"Api-Key {s.yc_api_key}"})


def _dns(hosts: list[str]) -> list[str]:
    bad = []
    for h in hosts:
        try:
            socket.getaddrinfo(h, 443)
        except OSError:
            bad.append(h)
    return bad


def run_checks(s: Settings, *, client: httpx.Client | None = None, all_models: bool = False,
               search: bool | None = None, resolve_dns: bool = True) -> Report:
    scheme = s.ai_auth
    rep = Report(ok=False, checked_at=datetime.now(UTC).isoformat(timespec="seconds"), folder=s.yc_folder_id,
                 key=mask_key(s.yc_api_key), base_url=s.ai_base_url, auth=scheme)
    if not (s.yc_api_key and s.yc_folder_id):
        rep.diagnosis.append("В .env ядра не задан ключ или каталог AI Studio.")
        rep.actions.append("Задайте COPILOT_YC_API_KEY и COPILOT_YC_FOLDER_ID в /opt/1c-copilot/.env и "
                           "перезапустите службу: sudo systemctl restart copilot1c-core")
        return rep
    host = urlparse(s.ai_base_url).hostname or ""
    if resolve_dns:
        bad = _dns([h for h in {host, "llm.api.cloud.yandex.net", "searchapi.api.cloud.yandex.net"} if h])
        if bad:
            rep.diagnosis.append(f"Имена не разрешаются: {', '.join(sorted(bad))} — нет сети или DNS на хосте.")
            rep.actions.append("Проверьте сеть хоста: resolvectl query ai.api.cloud.yandex.net; ping 77.88.8.8")
    want_search = (s.web_search or s.secretary_weather) if search is None else search
    other = "bearer" if scheme == "api-key" else "api-key"
    c = client or httpx.Client(timeout=30)
    try:
        probes = [_embed_probe(c, s, "embeddings", "эмбеддинг вопроса (поиск по базе)", s.ai_base_url, scheme, True),
                  _chat_probe(c, s, "chat", s.model_orchestrator, scheme, True)]
        models = [s.model_batch]
        if all_models:
            models += [s.model_code, s.model_long_context, s.model_business_text]
        for m in dict.fromkeys(models):
            if m != s.model_orchestrator:
                probes.append(_chat_probe(c, s, f"chat:{m.split('/')[0]}", m, scheme, False))
        main_fail = not probes[0].ok and probes[0].status in (401, 403, 404)
        if main_fail:
            probes.append(_embed_probe(c, s, f"embeddings_{other.replace('-', '')}", "та же проба, другая схема ключа",
                                       s.ai_base_url, other, False))
            alt = ALT_BASES.get(host)
            if alt:
                probes.append(_embed_probe(c, s, "embeddings_alt", "та же проба, другой адрес", alt, scheme, False))
        probes.append(_native_probe(c, s))
        if want_search:
            probes.append(_search_probe(c, s))
        else:
            probes.append(Probe("search_api", "Yandex Search API", SEARCH_URL, required=False,
                                skipped="веб-поиск и погода выключены"))
    finally:
        if client is None:
            c.close()
    rep.probes = probes
    rep.ok = all(p.ok for p in probes if p.required)
    diagnose(rep, other_scheme=other, alt_base=ALT_BASES.get(host))
    return rep


def _by(rep: Report, name: str) -> Probe | None:
    return next((p for p in rep.probes if p.name == name and not p.skipped), None)


def diagnose(rep: Report, *, other_scheme: str, alt_base: str | None) -> None:
    d, a = rep.diagnosis, rep.actions
    emb, chat, native = _by(rep, "embeddings"), _by(rep, "chat"), _by(rep, "native")
    other = _by(rep, f"embeddings_{other_scheme.replace('-', '')}")
    alt, search = _by(rep, "embeddings_alt"), _by(rep, "search_api")
    cloud = [p for p in rep.probes if not p.skipped]
    if rep.ok:
        d.append("Облако отвечает: эмбеддинги и модель агента работают.")
        for p in cloud:
            if not p.ok:
                d.append(f"Но не работает «{p.title}» ({p.name}): HTTP {p.status} {p.error}".rstrip())
        if search and not search.ok and search.status in (401, 403):
            a.append("Search API: роль search-api.webSearch.user у сервисного аккаунта и область действия ключа "
                     "yc.search-api.execute.")
        return
    statuses = {p.status for p in cloud}
    if statuses == {None}:
        d.append("Ни один запрос не дошёл до Yandex Cloud — проблема сети хоста (DNS, прокси, файрвол).")
        a.append("curl -sv https://ai.api.cloud.yandex.net/v1/models -o /dev/null — где обрывается соединение.")
        return
    if other and other.ok:
        flag = "api-key" if other_scheme == "api-key" else "bearer"
        d.append(f"OpenAI-совместимый API принимает ключ только в виде «{_scheme_label(other_scheme)}», "
                 f"а ядро шлёт «{_scheme_label(rep.auth)}».")
        a.append(f"В .env ядра: COPILOT_AI_AUTH={flag}, затем sudo systemctl restart copilot1c-core.")
        return
    if alt and alt.ok and alt_base:
        d.append(f"Адрес {rep.base_url} отказывает, а {alt_base} с тем же ключом работает.")
        a.append(f"В .env ядра: COPILOT_AI_BASE_URL={alt_base}, затем sudo systemctl restart copilot1c-core.")
        return
    if 401 in statuses and all(p.status in (401, None) for p in cloud):
        d.append("Ключ не принят (401): удалён, перевыпущен, истёк срок действия или скопирован с ошибкой.")
        a.append(f"Сверьте маску {rep.key} с `yc iam api-key list --service-account-name <SA>` (MASKED KEY, "
                 "EXPIRES AT); при необходимости выпустите новый ключ и замените COPILOT_YC_API_KEY.")
        return
    ai_denied = [p for p in (emb, chat, native) if p and p.status == 403]
    if ai_denied and len(ai_denied) == len([p for p in (emb, chat, native) if p]):
        if search and search.ok:
            d.append("Search API этим ключом работает, а все запросы к моделям получают 403: у ключа нет области "
                     "действия для моделей или у сервисного аккаунта нет роли на модели.")
            a.append("yc iam api-key get <id> — в scopes должен быть yc.ai.foundationModels.execute; если нет, "
                     "выпустите ключ: yc iam api-key create --service-account-name <SA> "
                     "--scopes yc.ai.foundationModels.execute,yc.search-api.execute")
            a.append(f"yc resource-manager folder list-access-bindings {rep.folder} — у SA должна быть роль "
                     "ai.languageModels.user (или ai.models.user).")
            return
        d.append("Yandex Cloud отказывает этому ключу во всём (403 на эмбеддинги, модели"
                 + (" и Search API" if search and search.status == 403 else "")
                 + "), в том числе через нативный API. Код ядра и адрес API ни при чём — отказ на стороне "
                 "аккаунта, ключа или сети.")
        a.append("Биллинг: yc billing account list — статус должен быть ACTIVE (после аварии 7–9 октября и при "
                 "долге аккаунт могут приостановить); проверьте почту, привязанную к облаку.")
        a.append(f"Каталог: yc resource-manager folder get {rep.folder} — существует, статус ACTIVE; "
                 f"list-access-bindings — у SA роль ai.languageModels.user.")
        a.append("Ключ: yc iam api-key get <id> — scopes включают yc.ai.foundationModels.execute; "
                 "не стоит ли политика авторизации, запрещающая API-ключи.")
        a.append("Сеть: тот же `copilot1c check-cloud` с российского IP (VPN или другая машина). "
                 "Если там всё ✓ — отказ по адресу, откуда идут запросы.")
        a.append("Если всё в порядке — тикет в поддержку с request-id из этого отчёта.")
        return
    if emb and not emb.ok and chat and chat.ok:
        d.append(f"Модель агента отвечает, а эмбеддинги — нет (HTTP {emb.status}): поиск по базе не работает.")
        a.append(f"Проверьте имя модели эмбеддингов (COPILOT_EMBEDDING_QUERY={emb.target.split(' · ')[-1]}) "
                 "и роль SA на каталог (ai.languageModels.user / ai.models.user).")
        return
    if emb and emb.ok and chat and not chat.ok:
        d.append(f"Эмбеддинги работают, а модель агента — нет (HTTP {chat.status} {chat.error}).")
        if chat.status == 404:
            a.append("Модели с таким именем нет в каталоге: проверьте COPILOT_MODEL_ORCHESTRATOR по Model Gallery.")
        else:
            a.append("Проверьте доступ каталога к этой модели (некоторые модели требуют отдельного включения) "
                     "или временно смените COPILOT_MODEL_ORCHESTRATOR.")
        return
    if 429 in statuses:
        d.append("Квота каталога исчерпана (429). После аварии в октябре квоты могли урезать.")
        a.append("Консоль → Квоты каталога; увеличение — через техподдержку.")
        return
    if any(s and s >= 500 for s in statuses):
        d.append("Сервис AI Studio отвечает ошибкой 5xx — сбой на стороне облака.")
        a.append("https://status.yandex.cloud — статус сервисов; повторите проверку позже.")
        return
    first = next((p for p in cloud if not p.ok), None)
    if first:
        d.append(f"Не работает «{first.title}»: HTTP {first.status} {first.error}".rstrip())
        a.append("Пришлите отчёт `copilot1c check-cloud --json` — разберём по ответам облака.")


def _scheme_label(scheme: str) -> str:
    return "Api-Key <ключ>" if scheme == "api-key" else "Bearer <ключ>"


# Последний результат для /health: проверка стоит токенов, поэтому /health её не запускает, а показывает кэш
_LAST: dict[str, Any] = {}
_LOCK = threading.Lock()
CACHE_SECONDS = 300


def cached_check(s: Settings, refresh: bool = False, **kw) -> Report:
    with _LOCK:
        rep, at = _LAST.get("report"), _LAST.get("at", 0.0)
        if rep is not None and not refresh and time.monotonic() - at < CACHE_SECONDS:
            return rep
    rep = run_checks(s, **kw)
    with _LOCK:
        _LAST.update(report=rep, at=time.monotonic())
    return rep


def last_summary() -> dict[str, Any] | None:
    with _LOCK:
        rep = _LAST.get("report")
    return rep.summary() if rep is not None else None


def reset_cache() -> None:
    with _LOCK:
        _LAST.clear()


def describe_error(exc: BaseException) -> str:
    """Ошибка вызова облака — коротко и с подсказкой (для текста ошибки /ask)."""
    status = getattr(exc, "status_code", None)
    if status is None:
        resp = getattr(exc, "response", None)
        status = getattr(resp, "status_code", None)
    base = f"{type(exc).__name__}: {str(exc)[:240]}"
    hint = {401: "ключ AI Studio не принят (удалён, истёк или неверен)",
            403: "облако отказало в доступе: роль или область действия ключа, биллинг или адрес, откуда идёт "
                 "запрос",
            404: "модель или адрес не найдены — проверьте имена моделей в .env",
            429: "квота каталога исчерпана"}.get(status or 0)
    if status and status >= 500:
        hint = "сбой на стороне Yandex Cloud"
    out = f"{base} — {hint}" if hint else base
    if status in (401, 403, 404):
        out += ". Подробно: copilot1c check-cloud (или GET /health/cloud)"
    return out
