"""Проверка доступа к Yandex Cloud (cloudcheck.py, copilot1c check-cloud, GET /health/cloud) — на заглушках httpx."""

import json

import httpx
import openai
import pytest
from fastapi.testclient import TestClient

from copilot1c import cloudcheck, server
from copilot1c.cloudcheck import run_checks
from copilot1c.config import Settings

KEY = "AQVNsecret-key-123456"
FORBIDDEN = {"error": {"message": "Forbidden", "type": "forbidden"}}


def _s(**kw) -> Settings:
    base = {"yc_api_key": KEY, "yc_folder_id": "b1gfolder", "web_search": True, "secretary_weather": False}
    return Settings(**{**base, **kw})


def _mock(rule):
    """rule(kind, request) -> (status, body); kind: emb | chat | native | search."""
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        kind = ("native" if "foundationModels" in url else "search" if "searchapi" in url
                else "emb" if url.endswith("/embeddings") else "chat")
        status, body = rule(kind, request)
        return httpx.Response(status, json=body, headers={"x-request-id": f"req-{kind}"})
    return httpx.Client(transport=httpx.MockTransport(handler))


def _ok(kind):
    return {"emb": {"data": [{"embedding": [0.1]}]}, "chat": {"choices": [{"message": {"content": "ок"}}]},
            "native": {"embedding": [0.1]}, "search": {"rawData": ""}}[kind]


def test_all_ok_and_key_not_leaked():
    rep = run_checks(_s(), client=_mock(lambda k, r: (200, _ok(k))), resolve_dns=False)
    assert rep.ok and rep.key == "…123456"
    names = [p.name for p in rep.probes]
    assert names[:2] == ["embeddings", "chat"] and "search_api" in names and "native" in names
    assert "embeddings_alt" not in names  # дополнительные пробы — только при отказе
    assert KEY not in json.dumps(rep.to_dict(), ensure_ascii=False)
    assert "работают" in rep.diagnosis[0]


def test_sdk_headers_are_reproduced():
    seen = {}

    def rule(kind, req):
        seen.setdefault(kind, req.headers)
        return 200, _ok(kind)

    run_checks(_s(), client=_mock(rule), resolve_dns=False)
    assert seen["emb"]["authorization"] == f"Bearer {KEY}" and seen["emb"]["openai-project"] == "b1gfolder"
    assert seen["native"]["authorization"] == f"Api-Key {KEY}" and seen["native"]["x-folder-id"] == "b1gfolder"


def test_everything_forbidden_points_to_account_not_code():
    rep = run_checks(_s(), client=_mock(lambda k, r: (403, FORBIDDEN)), resolve_dns=False)
    assert not rep.ok
    assert {p.name for p in rep.probes} >= {"embeddings_apikey", "embeddings_alt", "native", "search_api"}
    emb = rep.probes[0]
    assert emb.status == 403 and "Forbidden" in emb.error and emb.request_id == "req-emb"
    text = " ".join(rep.diagnosis + rep.actions)
    assert "отказывает этому ключу во всём" in text and "billing" in text and "российского IP" in text
    assert "req-emb" in emb.line()


def test_bearer_rejected_but_api_key_accepted():
    def rule(kind, req):
        if kind in ("emb", "chat") and req.headers["authorization"].startswith("Bearer"):
            return 403, FORBIDDEN
        return 200, _ok(kind)

    rep = run_checks(_s(), client=_mock(rule), resolve_dns=False)
    assert not rep.ok
    assert "COPILOT_AI_AUTH=api-key" in " ".join(rep.actions)


def test_alternative_base_url_works():
    def rule(kind, req):
        if kind in ("emb", "chat") and req.url.host == "ai.api.cloud.yandex.net":
            return 403, FORBIDDEN
        return 200, _ok(kind)

    rep = run_checks(_s(), client=_mock(rule), resolve_dns=False)
    assert "COPILOT_AI_BASE_URL=https://llm.api.cloud.yandex.net/v1" in " ".join(rep.actions)


def test_models_denied_search_allowed_means_key_scope():
    rep = run_checks(_s(), client=_mock(lambda k, r: (200, _ok(k)) if k == "search" else (403, FORBIDDEN)),
                     resolve_dns=False)
    text = " ".join(rep.diagnosis + rep.actions)
    assert "yc.ai.foundationModels.execute" in text and "ai.languageModels.user" in text


def test_invalid_key_401():
    rep = run_checks(_s(), client=_mock(lambda k, r: (401, {"error": {"message": "Unauthorized"}})),
                     resolve_dns=False)
    assert "401" in rep.diagnosis[0] and "…123456" in rep.actions[0]


def test_network_down():
    def handler(request):
        raise httpx.ConnectError("no route")

    rep = run_checks(_s(), client=httpx.Client(transport=httpx.MockTransport(handler)), resolve_dns=False)
    assert rep.probes[0].status is None and "сети" in rep.diagnosis[0]


def test_no_key_configured():
    rep = run_checks(_s(yc_api_key=""), resolve_dns=False)
    assert not rep.ok and not rep.probes and "COPILOT_YC_API_KEY" in rep.actions[0]


def test_search_skipped_when_disabled():
    rep = run_checks(_s(web_search=False), client=_mock(lambda k, r: (200, _ok(k))), resolve_dns=False)
    sp = next(p for p in rep.probes if p.name == "search_api")
    assert sp.skipped and rep.ok


def test_ai_auth_setting_and_client_header():
    from copilot1c.index import yandex

    assert Settings(ai_auth="API_KEY").ai_auth == "api-key"
    with pytest.raises(ValueError):
        Settings(ai_auth="token")
    c = yandex.client(_s(ai_auth="api-key"))
    assert c.default_headers["Authorization"] == f"Api-Key {KEY}"
    assert "Api-Key" not in str(yandex.client(_s()).default_headers.get("Authorization"))


def test_describe_error_403():
    resp = httpx.Response(403, request=httpx.Request("POST", "https://ai.api.cloud.yandex.net/v1/embeddings"))
    exc = openai.PermissionDeniedError("Error code: 403", response=resp, body=FORBIDDEN)
    text = cloudcheck.describe_error(exc)
    assert "PermissionDeniedError" in text and "облако отказало" in text and "check-cloud" in text


# --- демон ---

def _app(monkeypatch, **kw) -> TestClient:
    monkeypatch.setattr(server, "_check_postgres", lambda s: {"ok": True, "tables": 9, "chunks": 3, "searchable": 2})
    cloudcheck.reset_cache()
    return TestClient(server.create_app(_s(intent_llm=False, onec_bin="/nonexistent", ocr_backend="none", **kw)))


def test_health_cloud_endpoint_and_summary(monkeypatch, tmp_path):
    calls = []

    def fake(s, **kw):
        calls.append(kw)
        return run_checks(s, client=_mock(lambda k, r: (403, FORBIDDEN)), resolve_dns=False)

    monkeypatch.setattr(cloudcheck, "run_checks", fake)
    c = _app(monkeypatch, cache_dir=str(tmp_path))
    assert "cloud" not in c.get("/health").json()["checks"]  # /health сам облако не дёргает
    body = c.get("/health/cloud").json()
    assert body["ok"] is False and body["probes"][0]["status"] == 403 and KEY not in json.dumps(body)
    c.get("/health/cloud")  # из кэша
    assert len(calls) == 1
    c.get("/health/cloud?refresh=true")
    assert len(calls) == 2
    cloud = c.get("/health").json()["checks"]["cloud"]
    assert cloud["ok"] is False and cloud["optional"] is True and "embeddings" in cloud["failed"]


def test_ask_error_names_the_failing_step(monkeypatch, tmp_path):
    resp = httpx.Response(403, request=httpx.Request("POST", "https://ai.api.cloud.yandex.net/v1/embeddings"))

    def denied(*a, **kw):
        raise openai.PermissionDeniedError("Error code: 403", response=resp, body=FORBIDDEN)

    monkeypatch.setattr(server, "search_sources", denied)
    c = _app(monkeypatch, cache_dir=str(tmp_path))
    r = c.post("/ask", json={"question": "почему 11.5.27?"})
    detail = r.json()["detail"]
    assert r.status_code == 502 and detail.startswith("Ошибка поиска или Yandex AI Studio")
    assert "эмбеддинг вопроса" in detail and "check-cloud" in detail

    monkeypatch.setattr(server, "search_sources", lambda *a, **kw: [])
    monkeypatch.setattr(server, "run_question", denied)
    detail = c.post("/ask", json={"question": "почему 11.5.27?"}).json()["detail"]
    assert "ответ агента (модель gpt-oss-120b/latest)" in detail
