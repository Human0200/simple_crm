"""Phase 3 tests: Kwork auto-offer, dual-mode OfferJob queue (SQL/Redis), worker, API & Fernet crypto."""
from __future__ import annotations

import json
from datetime import timedelta

import pytest
from fastapi import HTTPException

import app.ai_service as ai_service_mod
import app.offer_jobs as offer_jobs_mod
import kwork_offer
import kwork_offer_ai
import offer_worker
from app import models
from app.crypto import (
    CryptoConfigError,
    CryptoDecryptError,
    decrypt_secret,
    encrypt_secret,
)
from app.database import utc_now

VALID_SECRET = "test-secret-key-for-phase3-fernet-encryption-32plus"
LONG_OFFER_TEXT = (
    "Здравствуйте! Ознакомились с описанием вашей задачи по разработке Telegram-бота и интеграции с CRM. "
    "У нашей команды большой опыт подобных проектов, примеры работ: @AutoParseAlertBot и https://3d-group.space/. "
    "Готовы реализовать решение под ключ в указанные сроки с поддержкой 14 дней.\n\n"
    "С уважением,\nКоманда FlowTeam"
)


def _login(client, username: str, password: str) -> dict[str, str]:
    resp = client.post("/api/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _create_kwork_source_and_order(
    db,
    *,
    title: str = "Разработать Telegram-бота для CRM",
    description: str = "Нужен бот с интеграцией.\nБюджет источника: 5000\nДопустимый бюджет до: 12000",
    url: str = "https://kwork.ru/projects/777001",
    fingerprint: str = "fp-kwork-1",
):
    src = db.query(models.Source).filter(models.Source.kind == "kwork").first()
    if src is None:
        src = models.Source(name="Kwork", kind="kwork", url="https://kwork.ru/projects")
        db.add(src)
        db.flush()
    order = models.Order(
        source_id=src.id,
        title=title,
        description=description,
        url=url,
        fingerprint=fingerprint,
    )
    db.add(order)
    db.commit()
    db.refresh(order)
    return src, order


def _create_kwork_connection(db, secret: dict | None = None):
    payload = secret or {
        "login": "seller@example.com",
        "password": "secret-password",
        "storage_state": {"cookies": [{"name": "sid", "value": "old", "domain": ".kwork.ru"}]},
    }
    conn = models.ChannelConnection(
        provider="kwork",
        label="Kwork Main",
        enabled=True,
        status="connected",
        identity="seller@example.com",
        credentials=encrypt_secret(payload, as_http=False),
    )
    db.add(conn)
    db.commit()
    db.refresh(conn)
    return conn


def test_crypto_fernet_roundtrip_and_weak_secret_rejection(monkeypatch):
    monkeypatch.setenv("SECRET_KEY", VALID_SECRET)
    payload = {"login": "u@example.com", "storage_state": {"cookies": [{"name": "a", "value": "1"}]}}
    token = encrypt_secret(payload)
    assert isinstance(token, str) and token != json.dumps(payload)
    assert decrypt_secret(token) == payload

    with pytest.raises(CryptoDecryptError):
        decrypt_secret("not-a-valid-fernet-token")

    # Default insecure key rejected with 503 for API and RuntimeError for worker
    monkeypatch.setenv("SECRET_KEY", "dev-secret-key-change-me")
    with pytest.raises(HTTPException) as exc_info:
        encrypt_secret(payload, as_http=True)
    assert exc_info.value.status_code == 503

    with pytest.raises(CryptoConfigError):
        encrypt_secret(payload, as_http=False)

    # Too short key (< 32 chars) rejected with 503
    monkeypatch.setenv("SECRET_KEY", "short-key-only-20-ch")
    with pytest.raises(HTTPException) as exc_short:
        decrypt_secret(token, as_http=True)
    assert exc_short.value.status_code == 503

    with pytest.raises(CryptoConfigError):
        decrypt_secret(token, as_http=False)


def test_kwork_integration_settings_admin_vs_non_admin(client):
    admin_headers = _login(client, "user1", "password1")
    non_admin_headers = _login(client, "user2", "password2")

    assert client.get("/api/integrations/kwork", headers=non_admin_headers).status_code == 403
    assert (
        client.put(
            "/api/integrations/kwork",
            headers=non_admin_headers,
            json={"auto_offer": True},
        ).status_code
        == 403
    )

    res = client.get("/api/integrations/kwork", headers=admin_headers)
    assert res.status_code == 200
    assert res.json() == {"auto_offer": False}

    res = client.put(
        "/api/integrations/kwork", headers=admin_headers, json={"auto_offer": True}
    )
    assert res.status_code == 200
    assert res.json() == {"auto_offer": True}

    res = client.get("/api/integrations/kwork", headers=admin_headers)
    assert res.status_code == 200
    assert res.json() == {"auto_offer": True}

    res = client.put(
        "/api/integrations/kwork", headers=admin_headers, json={"auto_offer": False}
    )
    assert res.status_code == 200
    assert res.json() == {"auto_offer": False}


def test_kwork_max_order_price_and_cap_extraction():
    o1 = models.Order(
        title="Нужен бот",
        description="Сделать Telegram-бота\nБюджет источника: 5000\nДопустимый бюджет до: 15000",
        url="https://kwork.ru/projects/1001",
        fingerprint="fp-max-1",
    )
    assert offer_jobs_mod.kwork_max_order_price(o1) == 15000

    o2 = models.Order(
        title="Сайт под ключ",
        description="Лендинг на Vue\nБюджет источника: 30 000",
        url="https://kwork.ru/projects/1002",
        fingerprint="fp-max-2",
    )
    assert offer_jobs_mod.kwork_max_order_price(o2) == 30000

    o3 = models.Order(
        title="Консультация",
        description="Без указания цены",
        url="https://kwork.ru/projects/1003",
        fingerprint="fp-max-3",
    )
    assert offer_jobs_mod.kwork_max_order_price(o3) == 15000

    assert kwork_offer._extract_cap_price_from_errors(["Стоимость не более 12 000 ₽"]) == 12000
    assert kwork_offer._extract_cap_price_from_errors(["Цена достигла предельной суммы 25000"]) == 25000
    assert kwork_offer._extract_cap_price_from_errors(["Не заполнено описание"]) is None


def test_maybe_enqueue_kwork_auto_offer_flow(db_session, monkeypatch):
    monkeypatch.setenv("REDIS_URL", "")
    monkeypatch.setattr(
        offer_jobs_mod,
        "load_ai_config",
        lambda _db: {"configured": True, "base_url": "http://ai", "api_key": "k", "model": "m"},
    )
    monkeypatch.setattr(
        ai_service_mod,
        "load_ai_config",
        lambda _db: {"configured": True, "base_url": "http://ai", "api_key": "k", "model": "m"},
    )

    _, order_rel = _create_kwork_source_and_order(
        db_session,
        title="Разработать Telegram-бота для CRM",
        description="Нужен бот с интеграцией.\nБюджет источника: 500\nДопустимый бюджет до: 12000",
        url="https://kwork.ru/projects/777001",
        fingerprint="fp-auto-1",
    )
    _, order_irrel = _create_kwork_source_and_order(
        db_session,
        title="Написать 10 статей про ремонт",
        description="Копирайтинг текста\nБюджет источника: 1000",
        url="https://kwork.ru/projects/777002",
        fingerprint="fp-auto-2",
    )
    _, order_sent = _create_kwork_source_and_order(
        db_session,
        title="Telegram-бот (уже отправлен)",
        description="Допустимый бюджет до: 10000",
        url="https://kwork.ru/projects/777003",
        fingerprint="fp-auto-3",
    )
    order_sent.offer_sent_at = utc_now()
    _, order_rejected = _create_kwork_source_and_order(
        db_session,
        title="Telegram-бот (отклонён)",
        description="Допустимый бюджет до: 10000",
        url="https://kwork.ru/projects/777004",
        fingerprint="fp-auto-4",
    )
    order_rejected.rejected_at = utc_now()
    db_session.commit()

    # Disabled by default
    offer_jobs_mod.save_kwork_settings(db_session, False)
    assert offer_jobs_mod.maybe_enqueue_kwork_auto_offer(db_session, order_rel)["reason"] == "disabled"

    # Enable auto-offer
    offer_jobs_mod.save_kwork_settings(db_session, True)

    monkeypatch.setattr(
        kwork_offer_ai,
        "evaluate_kwork_auto_offer",
        lambda _s, title, _desc: (
            {"ok": True, "relevant": True, "reason": "IT-разработка бота", "days": 5}
            if "Telegram" in title
            else {"ok": True, "relevant": False, "reason": "Копирайтинг", "days": 2}
        ),
    )
    monkeypatch.setattr(
        kwork_offer_ai,
        "generate_offer_description",
        lambda _s, _title, _desc, price=None, days=None: {
            "ok": True,
            "text": LONG_OFFER_TEXT,
        },
    )

    assert offer_jobs_mod.maybe_enqueue_kwork_auto_offer(db_session, order_sent)["reason"] == "already_handled"
    assert offer_jobs_mod.maybe_enqueue_kwork_auto_offer(db_session, order_rejected)["reason"] == "already_handled"

    res_irrel = offer_jobs_mod.maybe_enqueue_kwork_auto_offer(db_session, order_irrel)
    assert res_irrel["queued"] is False
    assert res_irrel["reason"] == "Копирайтинг"

    res_rel = offer_jobs_mod.maybe_enqueue_kwork_auto_offer(db_session, order_rel)
    assert res_rel["queued"] is True
    assert res_rel["price"] == 12000
    assert res_rel["days"] == 5

    job = db_session.get(models.OfferJob, res_rel["job_id"])
    assert job is not None
    assert job.status == "queued"
    assert job.use_max_price is True
    assert job.price == 12000
    assert job.days == 5
    assert "@AutoParseAlertBot" in job.text

    # Calling again while job is active returns already_queued
    res_dup = offer_jobs_mod.maybe_enqueue_kwork_auto_offer(db_session, order_rel)
    assert res_dup["queued"] is False
    assert res_dup["reason"] == "already_queued"


def test_sql_mode_worker_success_refreshes_credentials_and_records_throttle(
    db_session, monkeypatch
):
    monkeypatch.setenv("REDIS_URL", "")
    monkeypatch.setenv("SECRET_KEY", VALID_SECRET)
    monkeypatch.setenv("KWORK_OFFER_THROTTLE_SECONDS", "0")

    _, order = _create_kwork_source_and_order(db_session, fingerprint="fp-worker-ok")
    conn = _create_kwork_connection(db_session)

    job = offer_jobs_mod.create_offer_job(
        db_session,
        order,
        text=LONG_OFFER_TEXT,
        price=12000,
        days=4,
        use_max_price=True,
    )
    assert offer_jobs_mod.redis_configured() is False

    refreshed_state = {
        "cookies": [{"name": "sid", "value": "refreshed-cookie", "domain": ".kwork.ru"}]
    }
    calls: list[dict] = []

    def fake_submit_offer(project_id, text, price, days, **kwargs):
        calls.append({"project_id": project_id, "price": price, "days": days, **kwargs})
        return {
            "ok": True,
            "project_id": str(project_id),
            "price": 11500,
            "deadline_days": days,
            "url": f"https://kwork.ru/projects/{project_id}",
            "storage_state": refreshed_state,
        }

    monkeypatch.setattr(kwork_offer, "submit_offer", fake_submit_offer)

    processed_id = offer_worker.run_once(db_session)
    assert processed_id == str(job.id)
    assert len(calls) == 1
    assert calls[0]["use_max_price"] is True

    db_session.refresh(job)
    db_session.refresh(order)
    db_session.refresh(conn)

    assert job.status == "succeeded"
    assert job.attempts == 1
    assert job.price == 11500
    assert order.offer_sent_at is not None
    assert order.offer_price == 11500
    assert order.offer_days == 4

    updated_secret = decrypt_secret(conn.credentials, as_http=False)
    assert updated_secret["storage_state"] == refreshed_state

    throttle_row = db_session.get(
        models.IntegrationSettings, offer_jobs_mod.OFFER_THROTTLE_SETTINGS_ID
    )
    assert throttle_row is not None
    throttle_data = json.loads(throttle_row.data_json)
    assert isinstance(throttle_data.get("last_sent_at"), float)

    # No more jobs left
    assert offer_worker.run_once(db_session) is None


def test_sql_mode_worker_transient_retry_then_failed(db_session, monkeypatch):
    monkeypatch.setenv("REDIS_URL", "")
    monkeypatch.setenv("SECRET_KEY", VALID_SECRET)
    monkeypatch.setenv("KWORK_OFFER_THROTTLE_SECONDS", "0")
    monkeypatch.setenv("KWORK_OFFER_RETRY_DELAY_SECONDS", "15")

    _, order = _create_kwork_source_and_order(db_session, fingerprint="fp-worker-retry")
    _create_kwork_connection(db_session)

    job = offer_jobs_mod.create_offer_job(
        db_session, order, text=LONG_OFFER_TEXT, price=8000, days=3
    )
    job.max_attempts = 2
    db_session.commit()

    monkeypatch.setattr(
        kwork_offer,
        "submit_offer",
        lambda *args, **kwargs: {"ok": False, "error": "Temporary network timeout"},
    )

    # Attempt 1 -> retry with future next_attempt_at
    assert offer_worker.run_once(db_session) == str(job.id)
    db_session.refresh(job)
    assert job.status == "retry"
    assert job.attempts == 1
    assert job.next_attempt_at > utc_now()
    assert "Temporary network timeout" in job.last_error

    # Not due yet -> worker skips
    assert offer_worker.run_once(db_session) is None

    # Move next_attempt_at into the past -> Attempt 2 hits max_attempts -> failed
    job.next_attempt_at = utc_now() - timedelta(seconds=5)
    db_session.commit()

    assert offer_worker.run_once(db_session) == str(job.id)
    db_session.refresh(job)
    assert job.status == "failed"
    assert job.attempts == 2


def test_sql_mode_worker_permanent_error_fails_immediately(db_session, monkeypatch):
    monkeypatch.setenv("REDIS_URL", "")
    monkeypatch.setenv("SECRET_KEY", VALID_SECRET)
    monkeypatch.setenv("KWORK_OFFER_THROTTLE_SECONDS", "0")

    _, order = _create_kwork_source_and_order(db_session, fingerprint="fp-worker-perm")
    _create_kwork_connection(db_session)

    job = offer_jobs_mod.create_offer_job(
        db_session, order, text=LONG_OFFER_TEXT, price=50000, days=5
    )

    monkeypatch.setattr(
        kwork_offer,
        "submit_offer",
        lambda *args, **kwargs: {
            "ok": False,
            "error": "Форма не принята: Стоимость не более 15 000 ₽",
        },
    )

    assert offer_worker.run_once(db_session) == str(job.id)
    db_session.refresh(job)
    assert job.status == "failed"
    assert job.attempts == 1
    assert "не более" in job.last_error


def test_order_offer_api_endpoints(client, seeded_session_factory, monkeypatch):
    monkeypatch.setenv("REDIS_URL", "")
    monkeypatch.setenv("SECRET_KEY", VALID_SECRET)

    admin_headers = _login(client, "user1", "password1")
    user_headers = _login(client, "user2", "password2")

    with seeded_session_factory() as db:
        _, order = _create_kwork_source_and_order(
            db,
            title="Сделать интернет-магазин",
            description="Нужен магазин с каталогом. Бюджет: 10000 - 20000",
            url="https://kwork.ru/projects/999001",
            fingerprint="fp-api-offer-1",
        )
        order_id = order.id
        _create_kwork_connection(db)

        manual_order = models.Order(
            title="Ручная заявка",
            description="Без Kwork",
            url="https://example.com/1",
            fingerprint="fp-api-manual-1",
        )
        db.add(manual_order)
        db.commit()
        manual_order_id = manual_order.id

    # Non-kwork compose -> 422
    res_non_kwork = client.post(
        f"/api/orders/{manual_order_id}/compose-offer", headers=admin_headers
    )
    assert res_non_kwork.status_code == 422

    # Compose without AI (template fallback)
    res_compose = client.post(
        f"/api/orders/{order_id}/compose-offer?use_ai=false", headers=admin_headers
    )
    assert res_compose.status_code == 200
    body = res_compose.json()
    assert body["kind"] == "kwork"
    assert body["project_id"] == "999001"
    assert body["can_submit"] is True
    assert body["ai_used"] is False
    assert body["price"] == 15000
    assert len(body["text"]) >= 150

    # Latest offer job before any submission
    res_latest_empty = client.get(
        f"/api/orders/{order_id}/offer-jobs/latest", headers=user_headers
    )
    assert res_latest_empty.status_code == 200
    assert res_latest_empty.json()["id"] is None

    # Submit offer with short text -> 422
    res_short = client.post(
        f"/api/orders/{order_id}/submit-offer",
        headers=admin_headers,
        json={"text": "Слишком коротко", "price": 15000, "days": 3},
    )
    assert res_short.status_code == 422

    # Submit valid offer -> queued
    res_submit = client.post(
        f"/api/orders/{order_id}/submit-offer",
        headers=admin_headers,
        json={"text": LONG_OFFER_TEXT, "price": 15000, "days": 4},
    )
    assert res_submit.status_code == 200, res_submit.text
    job_data = res_submit.json()
    assert job_data["queued"] is True
    assert job_data["status"] == "queued"
    job_id = job_data["id"]

    # Duplicate active submission -> 409
    res_dup = client.post(
        f"/api/orders/{order_id}/submit-offer",
        headers=admin_headers,
        json={"text": LONG_OFFER_TEXT, "price": 15000, "days": 4},
    )
    assert res_dup.status_code == 409

    # GET latest & GET by id (authenticated regular user)
    res_latest = client.get(
        f"/api/orders/{order_id}/offer-jobs/latest", headers=user_headers
    )
    assert res_latest.status_code == 200
    assert res_latest.json()["id"] == job_id

    res_by_id = client.get(
        f"/api/orders/{order_id}/offer-jobs/{job_id}", headers=user_headers
    )
    assert res_by_id.status_code == 200
    assert res_by_id.json()["id"] == job_id
    assert res_by_id.json()["status"] == "queued"

    # Wrong order_id for job -> 404
    res_wrong = client.get(
        f"/api/orders/{manual_order_id}/offer-jobs/{job_id}", headers=user_headers
    )
    assert res_wrong.status_code == 404

    # Mark offer sent
    res_mark = client.post(
        f"/api/orders/{order_id}/mark-offer-sent",
        headers=admin_headers,
        json={"sent": True, "price": 14000, "days": 5},
    )
    assert res_mark.status_code == 200
    marked = res_mark.json()
    assert marked["offer_sent_at"] is not None
    assert marked["offer_price"] == 14000
    assert marked["offer_days"] == 5

    # Clear offer sent
    res_unmark = client.post(
        f"/api/orders/{order_id}/mark-offer-sent",
        headers=admin_headers,
        json={"sent": False},
    )
    assert res_unmark.status_code == 200
    assert res_unmark.json()["offer_sent_at"] is None
