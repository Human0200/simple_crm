"""Phase 2 tests: Sources, RSS/SSRF, Orders, AI analysis, direct Order -> Task conversion, workers."""
from __future__ import annotations

import json
import socket
from datetime import timedelta
from decimal import Decimal

import httpx
import pytest
from fastapi import HTTPException

import ai_worker
import rss_adapter
import worker
from app import ai_service, models
from app.database import utc_now
from app.order_ops import (
    Analysis,
    OrderCreateData,
    clean_order_description,
    insert_order,
)
from app.routers.sources import (
    matches_source,
    normalize_kwork_source_url,
    pinned_source_url,
    public_url,
)


def _login(client, username: str = "user1", password: str = "password1") -> dict[str, str]:
    resp = client.post(
        "/api/auth/login", json={"username": username, "password": password}
    )
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _fake_public_getaddrinfo(host, port, *args, **kwargs):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port or 443))]


# ---------------------------------------------------------------------------
# 1. SSRF, URL pinning, Kwork URL normalization, presets & Sources CRUD
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_url",
    [
        "ftp://example.com/feed.xml",
        "file:///etc/passwd",
        "http://user:pass@example.com/feed.xml",
        "http://127.0.0.1/feed.xml",
        "http://10.0.0.1/feed.xml",
        "http://192.168.1.10/feed.xml",
        "http://172.16.0.5/feed.xml",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/feed.xml",
        "http://224.0.0.1/feed.xml",
        "http://[::1/rss",
        "http://example.com:99999/rss",
    ],
)
def test_public_url_blocks_ssrf_and_invalid_schemes(bad_url: str):
    with pytest.raises(HTTPException) as exc_info:
        public_url(bad_url)
    assert exc_info.value.status_code == 422


def test_public_url_blocks_dns_resolving_to_private_ip(monkeypatch):
    def fake_private(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_private)
    with pytest.raises(HTTPException) as exc_info:
        public_url("https://rebind.example.com/rss")
    assert exc_info.value.status_code == 422


def test_pinned_source_url_pins_public_ip(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", _fake_public_getaddrinfo)
    target, host_header, hostname = pinned_source_url(
        "https://feeds.example.com/projects.xml?cat=1"
    )
    assert target == "https://93.184.216.34/projects.xml?cat=1"
    assert host_header == "feeds.example.com"
    assert hostname == "feeds.example.com"


def test_normalize_kwork_source_url():
    assert (
        normalize_kwork_source_url("https://www.kwork.ru/projects?hiring-from=40&page=3")
        == "https://kwork.ru/projects?hiring-from=40"
    )
    assert (
        normalize_kwork_source_url("https://kwork.ru/seller/projects/")
        == "https://kwork.ru/seller/projects"
    )
    with pytest.raises(HTTPException) as exc_info:
        normalize_kwork_source_url("https://evil.example/projects")
    assert exc_info.value.status_code == 422


def test_source_presets_and_sources_crud(client, seeded_session_factory, monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", _fake_public_getaddrinfo)
    admin_h = _login(client, "user1", "password1")
    user_h = _login(client, "user2", "password2")

    # Presets available to any authenticated user
    presets_resp = client.get("/api/source-presets", headers=user_h)
    assert presets_resp.status_code == 200
    presets = presets_resp.json()
    assert len(presets) >= 2
    assert any(p["id"] == "fl-rss" for p in presets)

    # Non-admin cannot create sources
    resp_forbidden = client.post(
        "/api/sources",
        headers=user_h,
        json={"name": "FL", "kind": "rss", "url": "https://example.com/rss.xml"},
    )
    assert resp_forbidden.status_code == 403

    # Kwork creation via /api/sources is rejected with 400
    resp_kwork = client.post(
        "/api/sources",
        headers=admin_h,
        json={"name": "Kwork", "kind": "kwork", "url": "https://kwork.ru/projects"},
    )
    assert resp_kwork.status_code == 400
    assert "/api/channels/connections" in resp_kwork.json()["detail"]

    # SSRF URL rejected at POST /api/sources
    resp_ssrf = client.post(
        "/api/sources",
        headers=admin_h,
        json={"name": "Bad", "kind": "rss", "url": "http://169.254.169.254/rss"},
    )
    assert resp_ssrf.status_code == 422

    # Create valid RSS source
    resp_create = client.post(
        "/api/sources",
        headers=admin_h,
        json={
            "name": "FL RSS",
            "kind": "rss",
            "url": "https://example.com/rss.xml",
            "include_keywords": "python, crm",
            "exclude_keywords": "вакансия",
        },
    )
    assert resp_create.status_code == 201, resp_create.text
    source_id = resp_create.json()["id"]

    # Attach a ChannelConnection and an Order to verify PATCH sync + FK-safe DELETE
    with seeded_session_factory() as db:
        conn = models.ChannelConnection(
            provider="rss", label="linked", enabled=True, source_id=source_id
        )
        db.add(conn)
        order, created = insert_order(
            db,
            OrderCreateData(
                title="Python CRM",
                description="Need CRM",
                url="https://example.com/p/1",
                source_id=source_id,
            ),
        )
        assert created is True
        db.commit()
        conn_id = conn.id
        order_id = order.id

    # PATCH enabled=False syncs ChannelConnection.enabled
    resp_patch = client.patch(
        f"/api/sources/{source_id}",
        headers=admin_h,
        json={"enabled": False, "name": "FL RSS Updated"},
    )
    assert resp_patch.status_code == 200
    assert resp_patch.json()["enabled"] is False
    assert resp_patch.json()["name"] == "FL RSS Updated"
    with seeded_session_factory() as db:
        assert db.get(models.ChannelConnection, conn_id).enabled is False

    # DELETE source unlinks Order.source_id and ChannelConnection.source_id safely under FK=ON
    resp_del = client.delete(f"/api/sources/{source_id}", headers=admin_h)
    assert resp_del.status_code == 204
    with seeded_session_factory() as db:
        assert db.get(models.Source, source_id) is None
        assert db.get(models.Order, order_id).source_id is None
        assert db.get(models.ChannelConnection, conn_id).source_id is None


# ---------------------------------------------------------------------------
# 2. RSS parsing, HTML stripping, keyword matching, fingerprint dedup, sync & worker
# ---------------------------------------------------------------------------


def test_rss_parsing_keyword_matching_and_dedup(db_session):
    entry = {
        "title": "<b>Разработка CRM на Python</b>",
        "summary": "<p>Нужна интеграция&nbsp;API<script>alert(1)</script></p>",
        "link": "/projects/42",
        "tags": [{"term": "Web"}, {"term": "Python"}],
    }
    post = rss_adapter.normalize_entry(entry, "https://example.com/rss.xml")
    assert post["title"] == "Разработка CRM на Python"
    assert "alert(1)" not in post["description"]
    assert "Нужна интеграция API" in post["description"]
    assert post["url"] == "https://example.com/projects/42"

    src = models.Source(
        name="Test",
        kind="rss",
        url="https://example.com/rss.xml",
        include_keywords="python, crm",
        exclude_keywords="вакансия, стажировка",
    )
    db_session.add(src)
    db_session.commit()

    assert matches_source(src, "<b>Python</b> CRM", "нужен сайт") is True
    # exclude takes priority over include
    assert matches_source(src, "Python CRM", "Открыта ВАКАНСИЯ разработчика") is False
    assert matches_source(src, "Дизайн логотипа", "Иллюстратор") is False

    o1, created1 = insert_order(
        db_session,
        OrderCreateData(
            title=post["title"],
            description=post["description"],
            url=post["url"],
            source_id=src.id,
        ),
    )
    o2, created2 = insert_order(
        db_session,
        OrderCreateData(
            title=post["title"],
            description=post["description"],
            url=post["url"],
            source_id=src.id,
        ),
    )
    db_session.commit()
    assert created1 is True
    assert created2 is False
    assert o1.id == o2.id


def test_rss_sync_endpoint_and_worker_cycle(client, seeded_session_factory, monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", _fake_public_getaddrinfo)
    rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>Jobs</title>
      <item>
        <title>Python FastAPI CRM</title>
        <description>&lt;p&gt;Build CRM backend&lt;/p&gt;</description>
        <link>https://example.com/job/1</link>
      </item>
      <item>
        <title>Python вакансия в офис</title>
        <description>Ищем в штат</description>
        <link>https://example.com/job/2</link>
      </item>
    </channel></rss>""".encode("utf-8")

    class _FakeStreamResp:
        def __init__(self, body: bytes):
            self._body = body

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def raise_for_status(self):
            return None

        def iter_bytes(self):
            yield self._body

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            assert kwargs.get("follow_redirects") is False
            assert kwargs.get("trust_env") is False

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def stream(self, method, url, **kwargs):
            return _FakeStreamResp(rss_xml)

    monkeypatch.setattr(httpx, "Client", _FakeClient)

    admin_h = _login(client)
    create_resp = client.post(
        "/api/sources",
        headers=admin_h,
        json={
            "name": "RSS Jobs",
            "kind": "rss",
            "url": "https://example.com/rss.xml",
            "include_keywords": "python",
            "exclude_keywords": "вакансия",
            "sync_interval_seconds": 60,
        },
    )
    assert create_resp.status_code == 201
    source_id = create_resp.json()["id"]

    # Sync via endpoint
    sync_resp = client.post(f"/api/sources/{source_id}/sync", headers=admin_h)
    assert sync_resp.status_code == 200, sync_resp.text
    body = sync_resp.json()
    assert body["imported"] == 1
    assert body["rejected"] == 1
    assert body["source"]["last_synced_at"] is not None
    assert body["source"]["last_error"] is None

    # Second sync is idempotent (0 new orders)
    sync_resp2 = client.post(f"/api/sources/{source_id}/sync", headers=admin_h)
    assert sync_resp2.status_code == 200
    assert sync_resp2.json()["imported"] == 0

    # Worker skips recently synced source, then runs once interval elapsed
    with seeded_session_factory() as db:
        c1 = worker.run_cycle(db)
        assert c1["succeeded"] == 0
        assert c1["skipped"] == 1

        src = db.get(models.Source, source_id)
        src.last_synced_at = utc_now() - timedelta(seconds=120)
        db.commit()

        c2 = worker.run_cycle(db)
        assert c2["succeeded"] == 1
        assert c2["failed"] == 0


# ---------------------------------------------------------------------------
# 3. AI Settings CRUD, secret safety, and mocked provider test
# ---------------------------------------------------------------------------


def test_ai_settings_crud_and_test_endpoint(client, monkeypatch):
    monkeypatch.delenv("AI_BASE_URL", raising=False)
    monkeypatch.delenv("AI_API_KEY", raising=False)
    monkeypatch.delenv("AI_MODEL", raising=False)

    admin_h = _login(client, "user1", "password1")
    user_h = _login(client, "user2", "password2")

    # Initial /api/settings for regular user
    s0 = client.get("/api/settings", headers=user_h)
    assert s0.status_code == 200
    assert s0.json()["ai_configured"] is False
    assert "api_key" not in s0.json()["ai"]

    # Non-admin blocked from /api/integrations/ai/settings
    assert client.get("/api/integrations/ai/settings", headers=user_h).status_code == 403

    # Save AI settings with secret key
    put1 = client.put(
        "/api/integrations/ai/settings",
        headers=admin_h,
        json={
            "base_url": "https://routerai.ru/api/v1/",
            "api_key": "sk-super-secret-123",
            "model": "openai/gpt-4o-mini",
            "enabled": True,
        },
    )
    assert put1.status_code == 200
    data1 = put1.json()
    assert data1["configured"] is True
    assert data1["api_key_set"] is True
    assert data1["base_url"] == "https://routerai.ru/api/v1"
    assert "api_key" not in data1
    assert "sk-super-secret-123" not in json.dumps(data1)

    # Update model with empty api_key preserves previous api_key
    put2 = client.put(
        "/api/integrations/ai/settings",
        headers=admin_h,
        json={
            "base_url": "https://routerai.ru/api/v1",
            "api_key": "",
            "model": "deepseek/deepseek-v4-pro",
            "enabled": True,
        },
    )
    assert put2.status_code == 200
    assert put2.json()["configured"] is True
    assert put2.json()["api_key_set"] is True
    assert put2.json()["model"] == "deepseek/deepseek-v4-pro"
    assert "sk-super-secret-123" not in json.dumps(put2.json())

    # Mocked POST /api/integrations/ai/test
    class _FakeResp:
        status_code = 200

        def json(self):
            return {"choices": [{"message": {"content": "ok"}}]}

    captured = {}

    def fake_post(url, headers=None, json=None, timeout=None):
        captured["url"] = url
        captured["auth"] = headers["Authorization"]
        return _FakeResp()

    monkeypatch.setattr(httpx, "post", fake_post)
    test_resp = client.post("/api/integrations/ai/test", headers=admin_h)
    assert test_resp.status_code == 200
    assert test_resp.json()["ok"] is True
    assert captured["url"] == "https://routerai.ru/api/v1/chat/completions"
    assert captured["auth"] == "Bearer sk-super-secret-123"
    assert "sk-super-secret-123" not in test_resp.text


# ---------------------------------------------------------------------------
# 4. Order AI Analysis, failure handling, ai_worker 3-attempt cap & filtering
# ---------------------------------------------------------------------------


def test_order_analyze_valid_invalid_and_ai_worker_cap(
    client, seeded_session_factory, monkeypatch
):
    admin_h = _login(client)
    # Configure AI
    client.put(
        "/api/integrations/ai/settings",
        headers=admin_h,
        json={
            "base_url": "https://routerai.ru/api/v1",
            "api_key": "sk-test-key",
            "model": "openai/gpt-4o-mini",
            "enabled": True,
        },
    )

    o1_resp = client.post(
        "/api/orders",
        headers=admin_h,
        json={
            "title": "Разработать Telegram-бота",
            "description": "Бот для приёма заявок и интеграции с CRM",
            "url": "https://example.com/order/101",
        },
    )
    assert o1_resp.status_code == 201
    o1_id = o1_resp.json()["id"]

    # 1) Invalid JSON from AI provider -> 502, NO fake analysis, attempts incremented, error saved
    monkeypatch.setattr(
        "app.order_ops.chat_completion",
        lambda *args, **kwargs: "not valid json at all",
    )
    fail_resp = client.post(f"/api/orders/{o1_id}/analyze", headers=admin_h)
    assert fail_resp.status_code == 502
    detail_after_fail = client.get(f"/api/orders/{o1_id}", headers=admin_h).json()
    assert detail_after_fail["analysis"] is None
    assert detail_after_fail["analysis_attempts"] == 1
    assert detail_after_fail["analysis_error"]

    # 2) Valid JSON from AI provider -> 200, validated Analysis stored, error cleared
    valid_analysis = Analysis(
        summary="Разработка Telegram-бота с интеграцией в CRM",
        score=87,
        risks=["Не указан бюджет"],
        technologies=["Python", "FastAPI", "Telegram"],
        recommendation="Откликаться",
        response_draft="Здравствуйте! Готовы разработать бота.",
    ).model_dump_json()

    monkeypatch.setattr(
        "app.order_ops.chat_completion",
        lambda *args, **kwargs: valid_analysis,
    )
    ok_resp = client.post(f"/api/orders/{o1_id}/analyze", headers=admin_h)
    assert ok_resp.status_code == 200, ok_resp.text
    ok_data = ok_resp.json()
    assert ok_data["analysis"]["score"] == 87
    assert ok_data["analysis"]["model"] == "openai/gpt-4o-mini"
    assert ok_data["analysis_attempts"] == 2
    assert ok_data["analysis_error"] is None

    # 3) Create second order with low score and third order that hits 3-attempt cap in ai_worker
    o2_id = client.post(
        "/api/orders",
        headers=admin_h,
        json={
            "title": "Простой лендинг",
            "description": "Сверстать 1 страницу",
            "url": "https://example.com/order/102",
        },
    ).json()["id"]
    o3_id = client.post(
        "/api/orders",
        headers=admin_h,
        json={
            "title": "Проблемный заказ",
            "description": "Симуляция сбоя",
            "url": "https://example.com/order/103",
        },
    ).json()["id"]
    o4_rejected_id = client.post(
        "/api/orders",
        headers=admin_h,
        json={
            "title": "Отклонённый заказ",
            "description": "Не интересен",
            "url": "https://example.com/order/104",
        },
    ).json()["id"]
    assert (
        client.post(f"/api/orders/{o4_rejected_id}/reject", headers=admin_h).status_code
        == 200
    )

    # Analyze o2 with score=35
    low_analysis = Analysis(
        summary="Лендинг",
        score=35,
        risks=[],
        technologies=["HTML"],
        recommendation="Пропустить",
        response_draft="Добрый день!",
    ).model_dump_json()
    monkeypatch.setattr(
        "app.order_ops.chat_completion",
        lambda *args, **kwargs: low_analysis,
    )
    assert client.post(f"/api/orders/{o2_id}/analyze", headers=admin_h).status_code == 200

    # Test GET /api/orders filters
    all_active = client.get("/api/orders", headers=admin_h).json()
    assert {o["id"] for o in all_active} == {o1_id, o2_id, o3_id}

    with_rejected = client.get(
        "/api/orders", headers=admin_h, params={"include_rejected": True}
    ).json()
    assert {o["id"] for o in with_rejected} == {o1_id, o2_id, o3_id, o4_rejected_id}

    high_score = client.get(
        "/api/orders", headers=admin_h, params={"min_score": 80}
    ).json()
    assert [o["id"] for o in high_score] == [o1_id]

    unanalyzed = client.get(
        "/api/orders", headers=admin_h, params={"has_analysis": False}
    ).json()
    assert [o["id"] for o in unanalyzed] == [o3_id]

    # ai_worker.run_cycle respects 3-attempt cap and skips rejected orders
    monkeypatch.setattr(
        "app.order_ops.chat_completion",
        lambda *args, **kwargs: "broken",
    )
    with seeded_session_factory() as db:
        for _ in range(3):
            res = ai_worker.run_cycle(db, limit=5)
            assert res == {"analyzed": 0, "failed": 1}
        # 4th cycle should NOT attempt o3 again (attempts == 3) and should skip rejected o4
        res4 = ai_worker.run_cycle(db, limit=5)
        assert res4 == {"analyzed": 0, "failed": 0}
        assert db.get(models.Order, o3_id).analysis_attempts == 3
        assert db.get(models.Order, o4_rejected_id).analysis_attempts == 0


# ---------------------------------------------------------------------------
# 5. Idempotent Order -> Task conversion, 409 guards, FK-safe delete & suggest-tasks
# ---------------------------------------------------------------------------


def test_order_convert_idempotent_guards_fk_delete_and_suggest_tasks(
    client, seeded_session_factory, monkeypatch
):
    admin_h = _login(client)

    # Create a client and a custom funnel with a stage
    cli_resp = client.post(
        "/api/clients",
        headers=admin_h,
        json={"name": "Иван Петров", "company": "ООО Вектор"},
    )
    assert cli_resp.status_code in (200, 201)
    client_id = cli_resp.json()["id"]

    funnel_resp = client.post(
        "/api/funnels",
        headers=admin_h,
        json={"name": "Продажи", "with_default_stages": True},
    )
    assert funnel_resp.status_code in (200, 201)
    funnel = funnel_resp.json()
    funnel_id = funnel["id"]
    first_stage_id = funnel["stages"][0]["id"]

    # Create order with HTML description
    order_resp = client.post(
        "/api/orders",
        headers=admin_h,
        json={
            "title": "Интеграция 1С и CRM",
            "description": "<p>Нужно <b>синхронизировать</b> заказы</p>",
            "url": "https://example.com/order/500",
        },
    )
    assert order_resp.status_code == 201
    order_id = order_resp.json()["id"]

    # Convert order -> task in chosen funnel with client and amount
    conv1 = client.post(
        f"/api/orders/{order_id}/convert",
        headers=admin_h,
        json={
            "funnel_id": funnel_id,
            "client_id": client_id,
            "amount": "150000.00",
        },
    )
    assert conv1.status_code == 200, conv1.text
    task1 = conv1.json()
    assert task1["order_id"] == order_id
    assert task1["stage_id"] == first_stage_id
    assert task1["client"]["id"] == client_id
    assert Decimal(str(task1["amount"])) == Decimal("150000.00")
    assert "<b>" not in task1["description"]
    assert "синхронизировать" in task1["description"]

    # Verify TimelineEvent(CREATED) and ClientTimelineEvent(ORDER_CONVERTED)
    with seeded_session_factory() as db:
        t_events = (
            db.query(models.TimelineEvent)
            .filter(models.TimelineEvent.task_id == task1["id"])
            .all()
        )
        assert any(
            e.event_type == models.TimelineEventType.CREATED
            and json.loads(e.meta_json).get("order_id") == order_id
            for e in t_events
        )
        c_events = (
            db.query(models.ClientTimelineEvent)
            .filter(models.ClientTimelineEvent.client_id == client_id)
            .all()
        )
        assert any(
            e.event_type == models.ClientEventType.ORDER_CONVERTED
            and json.loads(e.meta_json).get("task_id") == task1["id"]
            for e in c_events
        )

    # Idempotent second convert returns the exact same task
    conv2 = client.post(f"/api/orders/{order_id}/convert", headers=admin_h)
    assert conv2.status_code == 200
    assert conv2.json()["id"] == task1["id"]

    # Filter converted=true / converted=false
    converted_orders = client.get(
        "/api/orders", headers=admin_h, params={"converted": True}
    ).json()
    assert [o["id"] for o in converted_orders] == [order_id]
    assert converted_orders[0]["task_id"] == task1["id"]

    # 409 on reject and delete of a converted order
    assert client.post(f"/api/orders/{order_id}/reject", headers=admin_h).status_code == 409
    assert client.delete(f"/api/orders/{order_id}", headers=admin_h).status_code == 409

    # FK-safe delete of an unconverted order that has an OfferJob
    order2_id = client.post(
        "/api/orders",
        headers=admin_h,
        json={
            "title": "Удаляемый заказ",
            "description": "Связанный с OfferJob",
            "url": "https://example.com/order/501",
        },
    ).json()["id"]
    with seeded_session_factory() as db:
        db.add(
            models.OfferJob(
                order_id=order2_id,
                text="Тестовый отклик для проверки FK",
                price=5000,
                days=3,
            )
        )
        db.commit()

    del_resp = client.delete(f"/api/orders/{order2_id}", headers=admin_h)
    assert del_resp.status_code == 204
    with seeded_session_factory() as db:
        assert db.get(models.Order, order2_id) is None
        assert (
            db.query(models.OfferJob)
            .filter(models.OfferJob.order_id == order2_id)
            .count()
            == 0
        )

    # POST /api/tasks/{task_id}/suggest-tasks with mocked AI
    client.put(
        "/api/integrations/ai/settings",
        headers=admin_h,
        json={
            "base_url": "https://routerai.ru/api/v1",
            "api_key": "sk-test-key",
            "model": "openai/gpt-4o-mini",
            "enabled": True,
        },
    )
    suggested_json = json.dumps(
        {
            "tasks": [
                {
                    "title": "Уточнить конфигурацию 1С",
                    "description": "Запросить версию 1С и права доступа",
                    "due_days": 2,
                },
                {
                    "title": "Согласовать схему обмена",
                    "description": "Подготовить JSON-контракт",
                    "due_days": 5,
                },
                {
                    "title": "Подготовить оценку",
                    "description": "Оценить трудозатраты и сроки",
                    "due_days": 20,  # should clamp to 14
                },
            ]
        },
        ensure_ascii=False,
    )
    monkeypatch.setattr(
        "app.routers.orders.chat_completion",
        lambda *args, **kwargs: suggested_json,
    )
    sug_resp = client.post(
        f"/api/tasks/{task1['id']}/suggest-tasks", headers=admin_h
    )
    assert sug_resp.status_code == 200, sug_resp.text
    tasks_out = sug_resp.json()["tasks"]
    assert len(tasks_out) == 3
    assert tasks_out[0]["title"] == "Уточнить конфигурацию 1С"
    assert tasks_out[2]["due_days"] == 14

    # clean_order_description sanity check
    assert clean_order_description("<p>Привет<br/>мир</p>") == "Привет\nмир"


def test_order_convert_permission_checks_and_bool_score_filter(
    client, seeded_session_factory
):
    admin_h = _login(client, "user1", "password1")
    creator_h = _login(client, "user2", "password2")

    # Configure roles and teams:
    # - user2 (CREATOR) in team A
    # - user3 (OBSERVER) in team A -> cannot be assigned as assignee
    # - user4 (CREATOR) in team B (unconnected) -> cannot be assigned/observed by user2
    with seeded_session_factory() as db:
        u2 = db.query(models.User).filter(models.User.username == "user2").first()
        u3 = db.query(models.User).filter(models.User.username == "user3").first()
        u4 = db.query(models.User).filter(models.User.username == "user4").first()
        u2.role = models.UserRole.CREATOR
        u3.role = models.UserRole.OBSERVER
        u4.role = models.UserRole.CREATOR
        team_a = models.Team(name="Team A")
        team_b = models.Team(name="Team B")
        team_a.members.extend([u2, u3])
        team_b.members.append(u4)
        db.add_all([team_a, team_b])
        db.commit()
        u3_id, u4_id = u3.id, u4.id

    order_id = client.post(
        "/api/orders",
        headers=creator_h,
        json={
            "title": "Проверка прав при конвертации",
            "description": "Описание заявки",
            "url": "https://example.com/order/perm-1",
        },
    ).json()["id"]

    # 1) CREATOR cannot assign an OBSERVER user
    resp_obs = client.post(
        f"/api/orders/{order_id}/convert",
        headers=creator_h,
        json={"assignee_ids": [u3_id]},
    )
    assert resp_obs.status_code == 403

    # 2) CREATOR cannot assign or add observer from unconnected team
    resp_team_assignee = client.post(
        f"/api/orders/{order_id}/convert",
        headers=creator_h,
        json={"assignee_ids": [u4_id]},
    )
    assert resp_team_assignee.status_code == 403

    resp_team_observer = client.post(
        f"/api/orders/{order_id}/convert",
        headers=creator_h,
        json={"observer_ids": [u4_id]},
    )
    assert resp_team_observer.status_code == 403

    # 3) Admin converts the order into a task that user2 is not part of;
    #    user2 calling convert on that already-converted order must get 403.
    admin_conv = client.post(f"/api/orders/{order_id}/convert", headers=admin_h)
    assert admin_conv.status_code == 200
    hidden_conv = client.post(f"/api/orders/{order_id}/convert", headers=creator_h)
    assert hidden_conv.status_code == 403

    # 4) Malformed boolean score in analysis_json must not match min_score=1
    with seeded_session_factory() as db:
        order = db.get(models.Order, order_id)
        order.analysis_json = json.dumps({"score": True})
        db.commit()

    min_score_rows = client.get(
        "/api/orders", headers=admin_h, params={"min_score": 1}
    ).json()
    assert all(row["id"] != order_id for row in min_score_rows)

