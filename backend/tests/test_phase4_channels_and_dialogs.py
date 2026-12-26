"""Phase 4 tests: channel connections, omnichannel dialogs (Client+Task), Kwork sync, and VK refresh."""
from __future__ import annotations

from datetime import datetime
from unittest.mock import MagicMock

import pytest
from sqlalchemy import select

import channel_worker as worker
from app import conversation_links, models
from app.crypto import encrypt_secret
from app.database import utc_now
from app.offer_jobs import save_kwork_settings
from app.order_ops import OrderCreateData, insert_order
from app.routers import channels as channels_router

STRONG_SECRET = "phase4-strong-secret-key-at-least-32-chars-long"


def _login(client, username: str = "user1", password: str = "password1") -> dict[str, str]:
    resp = client.post("/api/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def test_connection_crud_encryption_weak_key_and_fk_safe_delete(
    client, seeded_session_factory, monkeypatch
):
    admin_h = _login(client, "user1", "password1")
    user_h = _login(client, "user2", "password2")

    # Non-admin cannot create connections, but can list them.
    resp = client.post(
        "/api/channels/connections",
        json={"provider": "telegram", "label": "Blocked"},
        headers=user_h,
    )
    assert resp.status_code == 403
    assert client.get("/api/channels/connections", headers=user_h).status_code == 200

    # Weak SECRET_KEY rejects credential storage with 503.
    monkeypatch.setenv("SECRET_KEY", "short")
    created = client.post(
        "/api/channels/connections",
        json={"provider": "kwork", "label": "Main Kwork"},
        headers=admin_h,
    )
    assert created.status_code == 201, created.text
    conn_data = created.json()
    conn_id = conn_data["id"]
    assert conn_data["source_id"] is not None
    assert "credentials" not in conn_data
    assert "cursor" not in conn_data
    assert conn_data["configured"] is False

    weak_resp = client.put(
        f"/api/channels/connections/{conn_id}/credentials",
        json={"data": {"login": "seller", "password": "secret-password"}},
        headers=admin_h,
    )
    assert weak_resp.status_code == 503

    # Strong SECRET_KEY stores encrypted credentials without leaking them.
    monkeypatch.setenv("SECRET_KEY", STRONG_SECRET)
    ok_resp = client.put(
        f"/api/channels/connections/{conn_id}/credentials",
        json={"data": {"login": "seller", "password": "secret-password"}},
        headers=admin_h,
    )
    assert ok_resp.status_code == 200, ok_resp.text
    body = ok_resp.json()
    assert body["configured"] is True
    assert "credentials" not in body
    assert "cursor" not in body
    assert "secret-password" not in ok_resp.text

    # Create conversation, message, read receipt, and order linked to connection's source.
    chat_resp = client.post(
        "/api/channels/conversations",
        json={"connection_id": conn_id, "external_id": "u-100", "title": "buyer_one"},
        headers=admin_h,
    )
    assert chat_resp.status_code == 201
    chat_id = chat_resp.json()["id"]

    with seeded_session_factory() as db:
        msg = models.ChannelMessage(
            conversation_id=chat_id,
            external_id="m-1",
            body="Привет!",
            direction="in",
            status="received",
        )
        db.add(msg)
        db.flush()
        order, _ = insert_order(
            db,
            OrderCreateData(
                title="Kwork Order",
                description="Details",
                url="https://kwork.ru/projects/999001",
                source_id=conn_data["source_id"],
            ),
            external_id="999001",
        )
        order_id = order.id
        db.commit()

    assert client.post(f"/api/channels/conversations/{chat_id}/read", headers=admin_h).status_code == 204

    # FK-safe delete removes connection, reads, messages, conversations, and source, keeping order unlinked.
    del_resp = client.delete(f"/api/channels/connections/{conn_id}", headers=admin_h)
    assert del_resp.status_code == 204

    with seeded_session_factory() as db:
        assert db.get(models.ChannelConnection, conn_id) is None
        assert db.get(models.ChannelConversation, chat_id) is None
        assert db.get(models.Source, conn_data["source_id"]) is None
        kept_order = db.get(models.Order, order_id)
        assert kept_order is not None
        assert kept_order.source_id is None


def test_kwork_sync_reconcile_and_auto_offer_wiring(
    client, seeded_session_factory, monkeypatch
):
    monkeypatch.setenv("SECRET_KEY", STRONG_SECRET)
    admin_h = _login(client, "user1", "password1")

    created = client.post(
        "/api/channels/connections",
        json={"provider": "kwork", "label": "Kwork Exchange"},
        headers=admin_h,
    )
    assert created.status_code == 201
    conn_id = created.json()["id"]
    source_id = created.json()["source_id"]

    assert (
        client.put(
            f"/api/channels/connections/{conn_id}/credentials",
            json={"data": {"login": "seller", "password": "pw"}},
            headers=admin_h,
        ).status_code
        == 200
    )

    # Seed 5 orders: stale, kept, converted_to_task, offered, rejected, with_job.
    with seeded_session_factory() as db:
        admin = db.scalar(select(models.User).where(models.User.username == "user1"))
        stage = db.scalar(select(models.Stage).order_by(models.Stage.id))

        o_stale, _ = insert_order(
            db,
            OrderCreateData(
                title="Stale", description="d", url="https://kwork.ru/projects/1", source_id=source_id
            ),
            external_id="1",
        )
        o_kept, _ = insert_order(
            db,
            OrderCreateData(
                title="Kept", description="d", url="https://kwork.ru/projects/2", source_id=source_id
            ),
            external_id="2",
        )
        o_task, _ = insert_order(
            db,
            OrderCreateData(
                title="With Task", description="d", url="https://kwork.ru/projects/3", source_id=source_id
            ),
            external_id="3",
        )
        db.add(
            models.Task(
                title="Task from order",
                creator_id=admin.id,
                stage_id=stage.id,
                status=stage.key,
                order_id=o_task.id,
            )
        )
        o_offered, _ = insert_order(
            db,
            OrderCreateData(
                title="Offered", description="d", url="https://kwork.ru/projects/4", source_id=source_id
            ),
            external_id="4",
        )
        o_offered.offer_sent_at = utc_now()

        o_rejected, _ = insert_order(
            db,
            OrderCreateData(
                title="Rejected", description="d", url="https://kwork.ru/projects/5", source_id=source_id
            ),
            external_id="5",
        )
        o_rejected.rejected_at = utc_now()

        o_with_job, _ = insert_order(
            db,
            OrderCreateData(
                title="With Job", description="d", url="https://kwork.ru/projects/6", source_id=source_id
            ),
            external_id="6",
        )
        db.add(
            models.OfferJob(
                order_id=o_with_job.id,
                status="failed",
                text="x" * 160,
                price=3000,
                days=3,
            )
        )
        save_kwork_settings(db, auto_offer=True)
        db.commit()
        ids = {
            "stale": o_stale.id,
            "kept": o_kept.id,
            "task": o_task.id,
            "offered": o_offered.id,
            "rejected": o_rejected.id,
            "job": o_with_job.id,
        }

    auto_offered_order_ids: list[int] = []

    def fake_execute(provider, secret, operation="sync", **kwargs):
        assert provider == "kwork"
        return {
            "identity": "seller_kwork",
            "orders_snapshot_complete": True,
            "orders": [
                {
                    "external_id": "2",
                    "title": "Kept",
                    "description": "d",
                    "url": "https://kwork.ru/projects/2",
                },
                {
                    "external_id": "777",
                    "title": "Brand New Kwork Order",
                    "description": "Need FastAPI backend",
                    "url": "https://kwork.ru/projects/777",
                },
            ],
            "dialogs": [],
        }

    def fake_auto_offer(db, order):
        auto_offered_order_ids.append(order.id)
        return {"queued": True, "job_id": 1}

    monkeypatch.setattr(channels_router, "execute", fake_execute)
    monkeypatch.setattr(channels_router, "maybe_enqueue_kwork_auto_offer", fake_auto_offer)

    # Trigger via /api/sources/{source_id}/sync to verify delegation too!
    sync_resp = client.post(f"/api/sources/{source_id}/sync", headers=admin_h)
    assert sync_resp.status_code == 200, sync_resp.text
    assert sync_resp.json()["imported"] == 1
    assert len(auto_offered_order_ids) == 1

    with seeded_session_factory() as db:
        assert db.get(models.Order, ids["stale"]) is None
        assert db.get(models.Order, ids["kept"]) is not None
        assert db.get(models.Order, ids["task"]) is not None
        assert db.get(models.Order, ids["offered"]) is not None
        assert db.get(models.Order, ids["rejected"]) is not None
        assert db.get(models.Order, ids["job"]) is not None


def test_conversation_reconcile_and_telegram_merge(seeded_session_factory):
    with seeded_session_factory() as db:
        admin = db.scalar(select(models.User).where(models.User.username == "user1"))
        active_stage = db.scalar(
            select(models.Stage).where(models.Stage.is_final.is_(False)).order_by(models.Stage.id)
        )
        final_stage = db.scalar(
            select(models.Stage).where(models.Stage.is_final.is_(True)).order_by(models.Stage.id)
        )
        assert active_stage is not None and final_stage is not None

        tg = models.ChannelConnection(provider="telegram", label="TG")
        mx = models.ChannelConnection(provider="max", label="MAX")
        vk = models.ChannelConnection(provider="vk", label="VK")
        kw = models.ChannelConnection(provider="kwork", label="KW")
        db.add_all([tg, mx, vk, kw])
        db.flush()

        # Client 1: 1 active task -> should auto-link client_id and task_id
        c1 = models.Client(name="Alice", telegram="@alice_dev")
        # Client 2: 2 active tasks -> should link client_id, NOT task_id
        c2 = models.Client(name="Bob", max_id="55501")
        # Client 3: only final task -> should link client_id, NOT task_id
        c3 = models.Client(name="Carol", vk_id="77701")
        # Client 4: 0 tasks -> should link client_id, NOT task_id
        c4 = models.Client(name="Dave", kwork="https://kwork.ru/inbox/dave_buyer")
        db.add_all([c1, c2, c3, c4])
        db.flush()

        t1 = models.Task(title="Alice Active", creator_id=admin.id, stage_id=active_stage.id, status=active_stage.key, client_id=c1.id)
        t2a = models.Task(title="Bob Active 1", creator_id=admin.id, stage_id=active_stage.id, status=active_stage.key, client_id=c2.id)
        t2b = models.Task(title="Bob Active 2", creator_id=admin.id, stage_id=active_stage.id, status=active_stage.key, client_id=c2.id)
        t3_done = models.Task(title="Carol Done", creator_id=admin.id, stage_id=final_stage.id, status=final_stage.key, client_id=c3.id)
        db.add_all([t1, t2a, t2b, t3_done])
        db.flush()

        ch_tg = models.ChannelConversation(connection_id=tg.id, external_id="alice_dev", title="Alice")
        ch_mx = models.ChannelConversation(connection_id=mx.id, external_id="55501", title="Bob")
        ch_vk = models.ChannelConversation(connection_id=vk.id, external_id="77701", title="Carol")
        ch_kw = models.ChannelConversation(connection_id=kw.id, external_id="9001", title="dave_buyer")
        db.add_all([ch_tg, ch_mx, ch_vk, ch_kw])
        db.flush()

        conversation_links.reconcile(db)
        db.flush()

        assert ch_tg.client_id == c1.id and ch_tg.task_id == t1.id
        assert ch_mx.client_id == c2.id and ch_mx.task_id is None
        assert ch_vk.client_id == c3.id and ch_vk.task_id is None
        assert ch_kw.client_id == c4.id and ch_kw.task_id is None

        # Duplicate Telegram dialogs for c1 (@username vs numeric peer_id) with overlapping external_id
        ch_tg_num = models.ChannelConversation(
            connection_id=tg.id, external_id="123456789", title="Alice", client_id=c1.id
        )
        db.add(ch_tg_num)
        db.flush()
        db.add_all([
            models.ChannelMessage(conversation_id=ch_tg.id, external_id="dup-1", body="Hello", direction="in"),
            models.ChannelMessage(conversation_id=ch_tg.id, external_id="uniq-2", body="From username", direction="in"),
            models.ChannelMessage(conversation_id=ch_tg_num.id, external_id="dup-1", body="Hello", direction="in"),
        ])
        db.flush()

        merged = conversation_links._merge_telegram_client_dialogs(db, tg.id)
        assert merged == 1
        remaining = list(db.scalars(select(models.ChannelConversation).where(models.ChannelConversation.connection_id == tg.id)))
        assert len(remaining) == 1
        assert remaining[0].external_id == "123456789"
        assert remaining[0].task_id == t1.id
        msgs = list(db.scalars(select(models.ChannelMessage).where(models.ChannelMessage.conversation_id == remaining[0].id)))
        assert {m.external_id for m in msgs} == {"dup-1", "uniq-2"}

        # Ghost pruning for MAX: empty ghost removed when real dialog with messages exists
        ch_mx_ghost = models.ChannelConversation(
            connection_id=mx.id, external_id="55502", title="Bob Ghost", client_id=c2.id
        )
        db.add(ch_mx_ghost)
        db.add(models.ChannelMessage(conversation_id=ch_mx.id, external_id="mx-1", body="Real msg", direction="in"))
        db.flush()
        pruned = conversation_links._prune_ghost_client_dialogs(db, mx.id, provider="max")
        assert pruned == 1
        db.commit()


def test_create_task_from_conversation_idempotency_and_permissions(
    client, seeded_session_factory
):
    admin_h = _login(client, "user1", "password1")
    user2_h = _login(client, "user2", "password2")

    conn = client.post(
        "/api/channels/connections",
        json={"provider": "kwork", "label": "Kwork"},
        headers=admin_h,
    ).json()
    chat = client.post(
        "/api/channels/conversations",
        json={"connection_id": conn["id"], "external_id": "kw-42", "title": "client_42"},
        headers=admin_h,
    ).json()

    with seeded_session_factory() as db:
        db.add(
            models.ChannelMessage(
                conversation_id=chat["id"],
                external_id="m1",
                body="Нужен CRM-модуль",
                direction="in",
            )
        )
        db.commit()

    # Admin creates task from conversation
    r1 = client.post(
        f"/api/channels/conversations/{chat['id']}/create-task",
        json={"title": "CRM-модуль для client_42", "amount": 25000},
        headers=admin_h,
    )
    assert r1.status_code == 200, r1.text
    d1 = r1.json()
    assert d1["created"] is True
    assert d1["task"]["title"] == "CRM-модуль для client_42"
    assert d1["client"]["kwork"] == "https://kwork.ru/inbox/client_42"
    assert d1["conversation"]["task_id"] == d1["task"]["id"]
    assert d1["conversation"]["client_id"] == d1["client"]["id"]

    # Second call via /create-lead compatibility alias is idempotent
    r2 = client.post(
        f"/api/channels/conversations/{chat['id']}/create-lead",
        headers=admin_h,
    )
    assert r2.status_code == 200, r2.text
    d2 = r2.json()
    assert d2["created"] is False
    assert d2["task"]["id"] == d1["task"]["id"]

    # Non-admin user2 cannot view admin's private task -> 403 on idempotent return
    r_forbidden = client.post(
        f"/api/channels/conversations/{chat['id']}/create-task",
        headers=user2_h,
    )
    assert r_forbidden.status_code == 403

    # Non-admin user2 in Team A cannot assign user3 in Team B without TeamPermission -> 403
    chat2 = client.post(
        "/api/channels/conversations",
        json={"connection_id": conn["id"], "external_id": "kw-43", "title": "client_43"},
        headers=admin_h,
    ).json()
    with seeded_session_factory() as db:
        u2 = db.scalar(select(models.User).where(models.User.username == "user2"))
        u3 = db.scalar(select(models.User).where(models.User.username == "user3"))
        team_a = models.Team(name="Team A", members=[u2])
        team_b = models.Team(name="Team B", members=[u3])
        db.add_all([team_a, team_b])
        db.commit()
        u3_id = u3.id
    r_assign = client.post(
        f"/api/channels/conversations/{chat2['id']}/create-task",
        json={"assignee_ids": [u3_id]},
        headers=user2_h,
    )
    assert r_assign.status_code == 403


def test_inbound_timeline_events_outbox_idempotency_reads_and_file_proxy_ssrf(
    client, seeded_session_factory, monkeypatch
):
    monkeypatch.setenv("SECRET_KEY", STRONG_SECRET)
    admin_h = _login(client, "user1", "password1")

    conn = client.post(
        "/api/channels/connections",
        json={"provider": "kwork", "label": "Kwork"},
        headers=admin_h,
    ).json()
    assert (
        client.put(
            f"/api/channels/connections/{conn['id']}/credentials",
            json={"data": {"login": "seller", "password": "pw"}},
            headers=admin_h,
        ).status_code
        == 200
    )

    # Create client + active task, then ingest inbound message via upsert_chat
    workflow_events: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        channels_router,
        "emit_workflow_event",
        lambda db, ev, payload: workflow_events.append((ev, payload)),
    )

    with seeded_session_factory() as db:
        admin = db.scalar(select(models.User).where(models.User.username == "user1"))
        stage = db.scalar(
            select(models.Stage).where(models.Stage.is_final.is_(False)).order_by(models.Stage.id)
        )
        crm_client = models.Client(name="Kwork Buyer", kwork="https://kwork.ru/inbox/kbuyer")
        db.add(crm_client)
        db.flush()
        task = models.Task(
            title="Active Deal",
            creator_id=admin.id,
            stage_id=stage.id,
            status=stage.key,
            client_id=crm_client.id,
        )
        db.add(task)
        db.flush()

        chat = channels_router.upsert_chat(
            db,
            conn["id"],
            {
                "external_id": "kb-1",
                "title": "kbuyer",
                "messages": [
                    {"external_id": "in-1", "body": "Когда созвон?", "direction": "in"},
                    {"external_id": "in-2", "body": "Жду ответ", "direction": "in"},
                ],
            },
        )
        db.commit()
        chat_id = chat.id
        client_id = crm_client.id
        task_id = task.id

    assert len(workflow_events) == 2
    assert all(ev == "message_received" for ev, _ in workflow_events)

    with seeded_session_factory() as db:
        c_events = list(
            db.scalars(
                select(models.ClientTimelineEvent).where(
                    models.ClientTimelineEvent.client_id == client_id,
                    models.ClientTimelineEvent.event_type == models.ClientEventType.MESSAGE_RECEIVED,
                )
            )
        )
        t_events = list(
            db.scalars(
                select(models.TimelineEvent).where(
                    models.TimelineEvent.task_id == task_id,
                    models.TimelineEvent.event_type == models.TimelineEventType.MESSAGE_RECEIVED,
                )
            )
        )
        assert len(c_events) == 2
        assert len(t_events) == 2

    # Unread count before and after read / read-all
    convs = client.get("/api/channels/conversations", headers=admin_h).json()
    target = next(c for c in convs if c["id"] == chat_id)
    assert target["unread"] == 2

    assert client.post("/api/channels/conversations/read-all", headers=admin_h).status_code == 200
    convs_after = client.get("/api/channels/conversations", headers=admin_h).json()
    assert next(c for c in convs_after if c["id"] == chat_id)["unread"] == 0

    # Outbound message idempotency by client_key
    send_calls = 0

    def fake_send(provider, secret, operation="sync", chat=None, body=None, **kwargs):
        nonlocal send_calls
        send_calls += 1
        return {"external_id": f"ext-out-{send_calls}"}

    monkeypatch.setattr(channels_router, "execute", fake_send)
    key = "idempotent_key_1234567890"
    m1 = client.post(
        f"/api/channels/conversations/{chat_id}/messages",
        json={"body": "Добрый день!", "client_key": key},
        headers=admin_h,
    )
    m2 = client.post(
        f"/api/channels/conversations/{chat_id}/messages",
        json={"body": "Добрый день!", "client_key": key},
        headers=admin_h,
    )
    assert m1.status_code == 200 and m2.status_code == 200
    assert m1.json()["id"] == m2.json()["id"]
    assert send_calls == 1

    # Kwork file proxy SSRF guard
    for bad_url in (
        "http://127.0.0.1:8000/api/health",
        "https://evil.example/files/secret.pdf",
        "https://kwork.ru/inbox/secret",
        "https://kwork.ru/files/../secret",
    ):
        r_bad = client.get(
            f"/api/channels/connections/{conn['id']}/files",
            params={"url": bad_url},
            headers=admin_h,
        )
        assert r_bad.status_code == 422, f"Expected 422 for {bad_url}, got {r_bad.status_code}"


def test_channel_worker_vk_cookie_refresh_from_error_state(
    seeded_session_factory, monkeypatch
):
    monkeypatch.setenv("SECRET_KEY", STRONG_SECRET)
    monkeypatch.setattr(worker, "SessionLocal", seeded_session_factory)
    worker._vk_refresh_attempted.clear()

    # Unit checks for recoverability and interval floor (commit 64b09d8)
    assert worker._vk_token_error_recoverable(
        "error",
        "Токен VK истёк или отозван. Если вход был по QR — нажмите «Проверить».",
    )
    assert worker._vk_token_error_recoverable("error", "access token недействителен")
    assert not worker._vk_token_error_recoverable("ready", "Токен VK истёк")
    assert not worker._vk_token_error_recoverable("needs_login", "нужен QR")
    assert not worker._vk_token_error_recoverable("error", "прокси недоступен")

    monkeypatch.setenv("VK_TOKEN_REFRESH_INTERVAL_SECONDS", "10")
    assert worker._vk_refresh_interval_seconds() == 60
    monkeypatch.setenv("VK_TOKEN_REFRESH_INTERVAL_SECONDS", "600")
    assert worker._vk_refresh_interval_seconds() == 600

    # End-to-end cycle(): VK connection in status='error' with saved browser_state cookies is retried and recovered.
    with seeded_session_factory() as db:
        vk_conn = models.ChannelConnection(
            provider="vk",
            label="VK Main",
            enabled=True,
            status="error",
            last_error="Токен VK истёк или отозван.",
            credentials=encrypt_secret(
                {
                    "token": "old_expired_token_123456789012345",
                    "browser_state": {"cookies": [{"name": "remixsid", "value": "x", "domain": ".vk.ru"}], "origins": []},
                },
                as_http=False,
            ),
        )
        db.add(vk_conn)
        db.commit()
        vk_id = vk_conn.id

    def fake_vk_refresh(secret):
        return {
            "credentials": {
                "token": "fresh_new_vk_token_123456789012345",
                "browser_state": secret["browser_state"],
            },
            "identity": "VK User",
            "refreshed": True,
        }

    def fake_execute(provider, secret, operation="sync", **kwargs):
        assert provider == "vk"
        assert secret["token"] == "fresh_new_vk_token_123456789012345"
        return {"identity": "VK User", "dialogs": []}

    monkeypatch.setattr(channels_router, "vk_ensure_fresh_credentials", fake_vk_refresh)
    monkeypatch.setattr(channels_router, "execute", fake_execute)

    worker.cycle()

    with seeded_session_factory() as db:
        refreshed_conn = db.get(models.ChannelConnection, vk_id)
        assert refreshed_conn is not None
        assert refreshed_conn.status == "ready"
        assert refreshed_conn.last_error is None
        assert refreshed_conn.identity == "VK User"
