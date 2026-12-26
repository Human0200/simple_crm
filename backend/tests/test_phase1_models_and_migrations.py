import sqlite3
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app import models
from app.auth import hash_password
from app.database import create_db_engine, is_sqlite, lock_for_update, utc_now
from app.migrate import migrate
from app.ws import _get_user_from_token


EXPECTED_NEW_TABLES = {
    "integration_settings",
    "sources",
    "orders",
    "offer_jobs",
    "channel_connections",
    "channel_conversations",
    "channel_messages",
    "channel_conversation_reads",
    "workflow_rules",
    "automation_executions",
    "agent_jobs",
}

FORBIDDEN_TABLES = {"leads", "lead_events", "sales_stages"}


def _auth_headers(client, username: str = "user1", password: str = "password1") -> dict:
    resp = client.post(
        "/api/auth/login", json={"username": username, "password": password}
    )
    assert resp.status_code == 200, resp.text
    token = resp.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def test_fresh_sqlite_migration_enables_wal_fk_and_creates_all_tables(tmp_path: Path):
    db_file = tmp_path / "fresh.db"
    eng = create_db_engine(f"sqlite:///{db_file}")
    try:
        migrate(eng)

        with eng.connect() as conn:
            journal_mode = conn.execute(text("PRAGMA journal_mode")).scalar()
            foreign_keys = conn.execute(text("PRAGMA foreign_keys")).scalar()
            busy_timeout = conn.execute(text("PRAGMA busy_timeout")).scalar()

        assert str(journal_mode).lower() == "wal"
        assert int(foreign_keys) == 1
        assert int(busy_timeout) == 5000

        insp = inspect(eng)
        tables = set(insp.get_table_names())
        assert EXPECTED_NEW_TABLES.issubset(tables)
        assert FORBIDDEN_TABLES.isdisjoint(tables)
        assert FORBIDDEN_TABLES.isdisjoint(set(models.Base.metadata.tables.keys()))
    finally:
        eng.dispose()


def test_database_helpers_sqlite_vs_non_sqlite(db_engine, db_session):
    now = utc_now()
    assert isinstance(now, datetime)
    assert now.tzinfo is None

    assert is_sqlite(db_engine) is True
    assert is_sqlite(db_session) is True
    with db_engine.connect() as conn:
        assert is_sqlite(conn) is True

    fake_pg = MagicMock()
    fake_pg.dialect.name = "postgresql"
    assert is_sqlite(fake_pg) is False

    q = MagicMock()
    assert lock_for_update(q, db_session, skip_locked=True) is q
    q.with_for_update.assert_not_called()

    locked = lock_for_update(q, fake_pg, skip_locked=True)
    q.with_for_update.assert_called_once_with(skip_locked=True)
    assert locked == q.with_for_update.return_value


def test_legacy_sqlite_migration_is_idempotent_and_preserves_rows(tmp_path: Path):
    legacy_db = tmp_path / "legacy_crm.db"
    raw = sqlite3.connect(legacy_db)
    try:
        raw.executescript(
            """
            CREATE TABLE users (
                id INTEGER PRIMARY KEY,
                username VARCHAR NOT NULL UNIQUE,
                full_name VARCHAR NOT NULL,
                password_hash VARCHAR NOT NULL,
                email VARCHAR NOT NULL DEFAULT '',
                bio TEXT DEFAULT '',
                avatar_url VARCHAR,
                is_admin BOOLEAN NOT NULL DEFAULT 0,
                role VARCHAR NOT NULL DEFAULT 'CREATOR',
                created_at DATETIME
            );
            CREATE TABLE clients (
                id INTEGER PRIMARY KEY,
                name VARCHAR NOT NULL,
                company VARCHAR DEFAULT '',
                email VARCHAR DEFAULT '',
                phone VARCHAR DEFAULT '',
                notes TEXT DEFAULT '',
                owner_team_id INTEGER,
                created_at DATETIME,
                updated_at DATETIME
            );
            CREATE TABLE tasks (
                id INTEGER PRIMARY KEY,
                title VARCHAR NOT NULL,
                description TEXT DEFAULT '',
                status VARCHAR NOT NULL DEFAULT 'backlog',
                stage_id INTEGER,
                due_date DATE,
                creator_id INTEGER NOT NULL REFERENCES users(id),
                client_id INTEGER REFERENCES clients(id),
                created_at DATETIME,
                updated_at DATETIME
            );
            CREATE TABLE api_tokens (
                id INTEGER PRIMARY KEY,
                name VARCHAR NOT NULL,
                token_prefix VARCHAR NOT NULL,
                token_hash VARCHAR NOT NULL UNIQUE,
                created_by_id INTEGER NOT NULL REFERENCES users(id),
                actor_user_id INTEGER NOT NULL REFERENCES users(id),
                enabled BOOLEAN NOT NULL DEFAULT 1,
                created_at DATETIME,
                last_used_at DATETIME,
                revoked_at DATETIME
            );
            INSERT INTO users (id, username, full_name, password_hash, email, is_admin, role, created_at)
            VALUES (1, 'legacy_admin', 'Legacy Admin', 'hash', 'admin@legacy.local', 1, 'CREATOR', '2026-01-01 00:00:00');

            INSERT INTO clients (id, name, company, email, phone, notes, created_at, updated_at)
            VALUES (10, 'ООО Ромашка', 'Ромашка', 'info@romashka.ru', '+79991112233', 'Старый клиент', '2026-01-01 00:00:00', '2026-01-01 00:00:00');

            INSERT INTO tasks (id, title, description, status, creator_id, client_id, created_at, updated_at)
            VALUES (20, 'Старая задача', 'Описание', 'backlog', 1, 10, '2026-01-01 00:00:00', '2026-01-01 00:00:00');

            INSERT INTO api_tokens (id, name, token_prefix, token_hash, created_by_id, actor_user_id, enabled, created_at)
            VALUES (30, 'Legacy Key', 'scrm_legacy_', 'deadbeef1234', 1, 1, 1, '2026-01-01 00:00:00');
            """
        )
        raw.commit()
    finally:
        raw.close()

    eng = create_db_engine(f"sqlite:///{legacy_db}")
    try:
        # Run migrate() TWICE to verify idempotency.
        migrate(eng)
        migrate(eng)

        Session = sessionmaker(autocommit=False, autoflush=False, bind=eng)
        with Session() as db:
            user = db.query(models.User).filter(models.User.id == 1).one()
            assert user.username == "legacy_admin"
            assert user.active is True

            client = db.query(models.Client).filter(models.Client.id == 10).one()
            assert client.name == "ООО Ромашка"
            assert client.inn is None
            assert client.website == ""
            assert client.telegram == ""
            assert client.max_id == ""
            assert client.vk_id == ""
            assert client.whatsapp == ""
            assert client.kwork == ""
            assert client.industry == ""
            assert client.specialization == ""
            assert client.vk == ""
            assert client.telegram_url == ""
            assert client.max_url == ""

            task = db.query(models.Task).filter(models.Task.id == 20).one()
            assert task.title == "Старая задача"
            assert task.client_id == 10
            assert task.stage_id is not None
            assert task.order_id is None
            assert task.automation_rule_id is None
            assert task.amount is None
            assert task.version == 1

            token = db.query(models.ApiToken).filter(models.ApiToken.id == 30).one()
            assert token.name == "Legacy Key"
            assert token.scopes_json == '["read", "write"]'
            assert token.expires_at is None
    finally:
        eng.dispose()


def test_task_order_id_uniqueness_allows_multiple_nulls(db_session):
    user = models.User(
        username="u_unique",
        full_name="Unique Tester",
        password_hash=hash_password("secret"),
        is_admin=True,
    )
    source = models.Source(name="Kwork", kind="kwork", url="https://kwork.ru/projects")
    db_session.add_all([user, source])
    db_session.flush()

    order = models.Order(
        source_id=source.id,
        title="Разработать CRM",
        description="Нужна миграция бэкенда",
        url="https://kwork.ru/projects/123",
        fingerprint="a" * 64,
    )
    db_session.add(order)
    db_session.flush()

    # Multiple tasks with order_id=None must succeed.
    t_null_1 = models.Task(title="Task without order 1", creator_id=user.id, order_id=None)
    t_null_2 = models.Task(title="Task without order 2", creator_id=user.id, order_id=None)
    t_linked_1 = models.Task(
        title="Converted order task",
        creator_id=user.id,
        order_id=order.id,
        amount=Decimal("45000.50"),
    )
    db_session.add_all([t_null_1, t_null_2, t_linked_1])
    db_session.commit()

    db_session.refresh(order)
    assert order.task is not None
    assert order.task.id == t_linked_1.id
    assert t_linked_1.order.id == order.id

    # Second task referencing the same non-null order_id must raise IntegrityError.
    t_linked_dup = models.Task(
        title="Duplicate order task",
        creator_id=user.id,
        order_id=order.id,
    )
    db_session.add(t_linked_dup)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_new_phase1_models_crud_and_constraints(db_session):
    user = models.User(
        username="u_models",
        full_name="Models Tester",
        password_hash=hash_password("secret"),
        is_admin=True,
    )
    client_row = models.Client(name="Клиент Диалогов", telegram="@client_tg")
    db_session.add_all([user, client_row])
    db_session.flush()

    token = models.ApiToken(
        name="Agent Token",
        token_prefix="scrm_agent__",
        token_hash="1" * 64,
        created_by_id=user.id,
        actor_user_id=user.id,
    )
    settings_row = models.IntegrationSettings(id=2, data_json='{"model":"gpt-4o-mini"}')
    source = models.Source(name="Habr RSS", kind="rss", url="https://example.com/rss")
    db_session.add_all([token, settings_row, source])
    db_session.flush()

    order = models.Order(
        source_id=source.id,
        title="Интеграция Telegram",
        fingerprint="b" * 64,
    )
    db_session.add(order)
    db_session.flush()

    offer_job = models.OfferJob(
        order_id=order.id,
        text="Готовы выполнить проект в срок",
        price=25000,
        days=5,
    )
    task = models.Task(
        title="Сделка по заявке",
        creator_id=user.id,
        client_id=client_row.id,
        order_id=order.id,
    )
    conn = models.ChannelConnection(
        provider="telegram",
        label="Основной Telegram",
        status="connected",
        identity="@sales_bot",
        source_id=source.id,
    )
    rule = models.WorkflowRule(kind="agent", data_json='{"event":"order_received"}')
    db_session.add_all([offer_job, task, conn, rule])
    db_session.flush()

    conv = models.ChannelConversation(
        connection_id=conn.id,
        external_id="tg_chat_42",
        title="Клиент Диалогов",
        client_id=client_row.id,
        task_id=task.id,
    )
    db_session.add(conv)
    db_session.flush()

    msg = models.ChannelMessage(
        conversation_id=conv.id,
        external_id="msg_1001",
        client_key="ck_1001",
        body="Здравствуйте!",
        direction="in",
        status="received",
    )
    read_state = models.ChannelConversationRead(
        conversation_id=conv.id,
        user_id=user.id,
        last_message_id=1,
    )
    exec_row = models.RuleExecution(rule_id=rule.id, event_key="order_received:1")
    agent_job = models.AgentJob(
        rule_id=rule.id,
        event="order_received",
        payload_json='{"order_id": 1}',
        leased_by=token.id,
    )
    db_session.add_all([msg, read_state, exec_row, agent_job])
    db_session.commit()

    # Duplicate RuleExecution(rule_id, event_key) must fail unique constraint.
    db_session.add(models.RuleExecution(rule_id=rule.id, event_key="order_received:1"))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Duplicate ChannelConversation(connection_id, external_id) must fail unique constraint.
    db_session.add(
        models.ChannelConversation(connection_id=conn.id, external_id="tg_chat_42")
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_api_regression_clients_tasks_funnels_automation_and_external_v1(
    client, seeded_session_factory
):
    headers = _auth_headers(client)

    # 1. Funnels & stages
    funnels_resp = client.get("/api/funnels", headers=headers)
    assert funnels_resp.status_code == 200, funnels_resp.text
    funnels = funnels_resp.json()
    assert len(funnels) >= 1
    first_stage_id = funnels[0]["stages"][0]["id"]

    # 2. Clients CRUD: legacy payload + extended messenger/profile payload
    c1_resp = client.post(
        "/api/clients",
        headers=headers,
        json={"name": "Клиент Без Мессенджеров", "email": "old@client.ru"},
    )
    assert c1_resp.status_code == 200, c1_resp.text
    c1 = c1_resp.json()
    assert c1["telegram"] == ""
    assert c1["inn"] is None

    c2_resp = client.post(
        "/api/clients",
        headers=headers,
        json={
            "name": "ООО ТехноСофт",
            "company": "ТехноСофт",
            "email": "hello@technosoft.ru",
            "phone": "+79001234567",
            "inn": "7707083893",
            "website": "https://technosoft.ru",
            "telegram": "@technosoft",
            "max_id": "998877",
            "vk_id": "123456",
            "whatsapp": "+79001234567",
            "kwork": "https://kwork.ru/inbox/technosoft",
            "industry": "IT",
            "specialization": "SaaS",
            "vk": "https://vk.com/technosoft",
            "telegram_url": "https://t.me/technosoft",
            "max_url": "https://max.ru/technosoft",
        },
    )
    assert c2_resp.status_code == 200, c2_resp.text
    c2 = c2_resp.json()
    assert c2["inn"] == "7707083893"
    assert c2["telegram"] == "@technosoft"
    assert c2["kwork"] == "https://kwork.ru/inbox/technosoft"

    # Legacy Vue update payload (without messenger fields) MUST NOT wipe existing messenger fields.
    c2_legacy_upd = client.put(
        f"/api/clients/{c2['id']}",
        headers=headers,
        json={
            "name": "ООО ТехноСофт Обновлённый",
            "company": "ТехноСофт",
            "email": "hello@technosoft.ru",
            "phone": "+79001234567",
            "notes": "Обновлено из старой формы",
        },
    )
    assert c2_legacy_upd.status_code == 200, c2_legacy_upd.text
    assert c2_legacy_upd.json()["telegram"] == "@technosoft"
    assert c2_legacy_upd.json()["inn"] == "7707083893"

    # Explicit update of messenger fields works as expected.
    c2_msg_upd = client.put(
        f"/api/clients/{c2['id']}",
        headers=headers,
        json={
            "name": "ООО ТехноСофт Обновлённый",
            "telegram": "@technosoft_new",
        },
    )
    assert c2_msg_upd.status_code == 200, c2_msg_upd.text
    assert c2_msg_upd.json()["telegram"] == "@technosoft_new"

    # 3. Tasks CRUD + optimistic version check + deletion with ChannelConversation attached
    with seeded_session_factory() as db:
        order = models.Order(
            title="Заказ с биржи",
            description="Описание",
            fingerprint="c" * 64,
        )
        conn = models.ChannelConnection(
            provider="telegram", label="TG", status="connected"
        )
        db.add_all([order, conn])
        db.commit()
        order_id = order.id
        conn_id = conn.id

    t_resp = client.post(
        "/api/tasks",
        headers=headers,
        json={
            "title": "КП для ТехноСофт",
            "description": "Подготовить КП",
            "client_id": c2["id"],
            "stage_id": first_stage_id,
            "order_id": order_id,
            "amount": "120000.00",
        },
    )
    assert t_resp.status_code == 200, t_resp.text
    t_data = t_resp.json()
    assert t_data["order_id"] == order_id
    assert Decimal(str(t_data["amount"])) == Decimal("120000.00")
    assert t_data["version"] == 1
    assert t_data["client"]["telegram"] == "@technosoft_new"

    # Duplicate order_id via API returns 409 Conflict (not unhandled 500).
    dup_resp = client.post(
        "/api/tasks",
        headers=headers,
        json={"title": "Дубль заказа", "order_id": order_id},
    )
    assert dup_resp.status_code == 409

    # Legacy Vue update omitting `version` succeeds and increments version -> 2.
    upd_no_ver = client.put(
        f"/api/tasks/{t_data['id']}",
        headers=headers,
        json={
            "title": "КП для ТехноСофт v2",
            "description": "Подготовить КП",
            "client_id": c2["id"],
            "assignee_ids": [],
            "observer_ids": [],
        },
    )
    assert upd_no_ver.status_code == 200, upd_no_ver.text
    assert upd_no_ver.json()["version"] == 2

    # Stale `version=1` raises 409 Conflict.
    upd_stale = client.put(
        f"/api/tasks/{t_data['id']}",
        headers=headers,
        json={
            "title": "Устаревшее изменение",
            "description": "",
            "client_id": c2["id"],
            "version": 1,
        },
    )
    assert upd_stale.status_code == 409

    # Matching `version=2` succeeds and increments version -> 3.
    upd_match = client.put(
        f"/api/tasks/{t_data['id']}",
        headers=headers,
        json={
            "title": "КП для ТехноСофт v3",
            "description": "Согласовано",
            "client_id": c2["id"],
            "amount": "150000.00",
            "version": 2,
        },
    )
    assert upd_match.status_code == 200, upd_match.text
    assert upd_match.json()["version"] == 3
    assert Decimal(str(upd_match.json()["amount"])) == Decimal("150000.00")

    # Attach ChannelConversation + MailMessage to both client & task, then delete task and client!
    with seeded_session_factory() as db:
        conv = models.ChannelConversation(
            connection_id=conn_id,
            external_id="chat_technosoft",
            title="ТехноСофт Чат",
            client_id=c2["id"],
            task_id=t_data["id"],
        )
        mail = models.MailMessage(
            client_id=c2["id"],
            task_id=t_data["id"],
            direction=models.MailDirection.OUTBOUND,
            subject="КП",
            body="Текст",
        )
        db.add_all([conv, mail])
        db.commit()
        conv_id = conv.id

    del_task = client.delete(f"/api/tasks/{t_data['id']}", headers=headers)
    assert del_task.status_code == 204, del_task.text

    with seeded_session_factory() as db:
        conv_after_task = db.get(models.ChannelConversation, conv_id)
        assert conv_after_task is not None
        assert conv_after_task.task_id is None
        assert conv_after_task.client_id == c2["id"]

    del_client = client.delete(f"/api/clients/{c2['id']}", headers=headers)
    assert del_client.status_code == 204, del_client.text

    with seeded_session_factory() as db:
        conv_after_client = db.get(models.ChannelConversation, conv_id)
        assert conv_after_client is not None
        assert conv_after_client.client_id is None

    # 4. Admin automation endpoint
    me = client.get("/api/auth/me", headers=headers).json()
    auto_create = client.post(
        "/api/admin/automation",
        headers=headers,
        json={
            "name": "Ежедневная проверка",
            "enabled": True,
            "trigger_type": "schedule",
            "action_type": "create_task",
            "schedule_interval": "daily",
            "schedule_time": "09:00",
            "title_template": "Проверка {date}",
            "creator_id": me["id"],
        },
    )
    assert auto_create.status_code == 200, auto_create.text
    auto_list = client.get("/api/admin/automation", headers=headers)
    assert auto_list.status_code == 200
    assert any(r["name"] == "Ежедневная проверка" for r in auto_list.json())

    # 5. External API (/api/v1/clients & /api/v1/tasks) with API token
    tok_resp = client.post(
        "/api/admin/api-tokens",
        headers=headers,
        json={"name": "Integration Test Key", "scopes": ["read", "write"]},
    )
    assert tok_resp.status_code == 200, tok_resp.text
    raw_api_token = tok_resp.json()["token"]
    ext_headers = {"X-API-Key": raw_api_token}

    ext_c_resp = client.post(
        "/api/v1/clients",
        headers=ext_headers,
        json={
            "name": "Внешний Клиент",
            "telegram": "@ext_client",
            "inn": "7701234567",
        },
    )
    assert ext_c_resp.status_code == 201, ext_c_resp.text
    ext_c = ext_c_resp.json()
    assert ext_c["telegram"] == "@ext_client"
    assert ext_c["inn"] == "7701234567"

    ext_c_search = client.get("/api/v1/clients?q=@ext_client", headers=ext_headers)
    assert ext_c_search.status_code == 200
    assert len(ext_c_search.json()) == 1

    ext_t_resp = client.post(
        "/api/v1/tasks",
        headers=ext_headers,
        json={
            "title": "Задача из v1",
            "client_id": ext_c["id"],
            "amount": "55000.00",
        },
    )
    assert ext_t_resp.status_code == 201, ext_t_resp.text
    ext_t = ext_t_resp.json()
    assert ext_t["version"] == 1
    assert Decimal(str(ext_t["amount"])) == Decimal("55000.00")

    ext_t_conflict = client.put(
        f"/api/v1/tasks/{ext_t['id']}",
        headers=ext_headers,
        json={"title": "Конфликт v1", "version": 99},
    )
    assert ext_t_conflict.status_code == 409

    ext_t_upd = client.put(
        f"/api/v1/tasks/{ext_t['id']}",
        headers=ext_headers,
        json={"title": "Задача из v1 обновлённая", "version": 1},
    )
    assert ext_t_upd.status_code == 200, ext_t_upd.text
    assert ext_t_upd.json()["version"] == 2

    ext_t_get = client.get(f"/api/v1/tasks/{ext_t['id']}", headers=ext_headers)
    assert ext_t_get.status_code == 200, ext_t_get.text
    assert ext_t_get.json()["version"] == 2

    ext_c_get = client.get(f"/api/v1/clients/{ext_c['id']}", headers=ext_headers)
    assert ext_c_get.status_code == 200, ext_c_get.text
    assert ext_c_get.json()["telegram"] == "@ext_client"

    assert client.delete(f"/api/v1/tasks/{ext_t['id']}", headers=ext_headers).status_code == 204
    assert client.delete(f"/api/v1/clients/{ext_c['id']}", headers=ext_headers).status_code == 204

    # Expired API token should be rejected with 401.
    exp_tok_resp = client.post(
        "/api/admin/api-tokens",
        headers=headers,
        json={
            "name": "Expired Key",
            "expires_at": (utc_now() - timedelta(minutes=5)).isoformat(),
        },
    )
    assert exp_tok_resp.status_code == 200
    exp_raw = exp_tok_resp.json()["token"]
    assert (
        client.get("/api/v1/tasks", headers={"X-API-Key": exp_raw}).status_code == 401
    )


def test_admin_fk_safe_deletions_team_user_funnel_stage_and_token(
    client, seeded_session_factory
):
    headers = _auth_headers(client)

    # Create team, user, funnel, stage, api-token + AgentJob referencing token
    team_r = client.post("/api/admin/teams", headers=headers, json={"name": "Отдел Продаж"})
    assert team_r.status_code == 200, team_r.text
    team_id = team_r.json()["id"]

    user_r = client.post(
        "/api/admin/users",
        headers=headers,
        json={
            "username": "temp_mgr",
            "full_name": "Temp Manager",
            "password": "pass",
            "role": "executor",
            "is_admin": False,
        },
    )
    assert user_r.status_code == 200, user_r.text
    temp_user_id = user_r.json()["id"]

    assert (
        client.post(
            f"/api/admin/teams/{team_id}/members",
            headers=headers,
            json={"user_id": temp_user_id},
        ).status_code
        == 200
    )

    funnel_r = client.post(
        "/api/funnels",
        headers=headers,
        json={"name": "Тестовая воронка", "team_id": team_id, "with_default_stages": True},
    )
    assert funnel_r.status_code == 200, funnel_r.text
    funnel = funnel_r.json()
    extra_stage_id = funnel["stages"][-1]["id"]

    tok_r = client.post(
        "/api/admin/api-tokens",
        headers=headers,
        json={"name": "Leased Token", "actor_user_id": temp_user_id},
    )
    assert tok_r.status_code == 200
    token_id = tok_r.json()["id"]

    with seeded_session_factory() as db:
        job = models.AgentJob(
            event="order_received",
            payload_json="{}",
            leased_by=token_id,
        )
        db.add(job)
        db.commit()
        job_id = job.id

    assert client.delete(f"/api/stages/{extra_stage_id}", headers=headers).status_code == 204
    assert client.delete(f"/api/funnels/{funnel['id']}", headers=headers).status_code == 204
    assert client.delete(f"/api/admin/teams/{team_id}", headers=headers).status_code == 204
    assert client.delete(f"/api/admin/api-tokens/{token_id}", headers=headers).status_code == 204
    assert client.delete(f"/api/admin/users/{temp_user_id}", headers=headers).status_code == 204

    with seeded_session_factory() as db:
        saved_job = db.get(models.AgentJob, job_id)
        assert saved_job is not None
        assert saved_job.leased_by is None


def test_inactive_user_blocked_across_login_jwt_api_token_and_ws(
    client, seeded_session_factory
):
    admin_headers = _auth_headers(client)

    # Create a dedicated active user so we can deactivate them without affecting admin.
    create_r = client.post(
        "/api/admin/users",
        headers=admin_headers,
        json={
            "username": "deactivatable",
            "full_name": "Deactivatable User",
            "password": "secret-password",
            "role": "executor",
            "is_admin": False,
        },
    )
    assert create_r.status_code == 200, create_r.text
    target_user_id = create_r.json()["id"]

    # Login while active and capture JWT.
    login_ok = client.post(
        "/api/auth/login",
        json={"username": "deactivatable", "password": "secret-password"},
    )
    assert login_ok.status_code == 200, login_ok.text
    user_jwt = login_ok.json()["access_token"]
    user_headers = {"Authorization": f"Bearer {user_jwt}"}

    # Issue an API token acting as this user.
    tok_r = client.post(
        "/api/admin/api-tokens",
        headers=admin_headers,
        json={"name": "User Actor Key", "actor_user_id": target_user_id},
    )
    assert tok_r.status_code == 200, tok_r.text
    api_headers = {"X-API-Key": tok_r.json()["token"]}

    # Verify active user works across JWT, API token, and WS helper.
    assert client.get("/api/auth/me", headers=user_headers).status_code == 200
    assert client.get("/api/v1/tasks", headers=api_headers).status_code == 200
    with seeded_session_factory() as db:
        assert _get_user_from_token(user_jwt, db) is not None

    # Deactivate user in DB.
    with seeded_session_factory() as db:
        u = db.get(models.User, target_user_id)
        assert u is not None
        u.active = False
        db.commit()

    # All authentication paths must now reject the inactive user.
    login_blocked = client.post(
        "/api/auth/login",
        json={"username": "deactivatable", "password": "secret-password"},
    )
    assert login_blocked.status_code == 401

    assert client.get("/api/auth/me", headers=user_headers).status_code == 401
    assert client.get("/api/v1/tasks", headers=api_headers).status_code == 401
    with seeded_session_factory() as db:
        assert _get_user_from_token(user_jwt, db) is None


def test_api_token_timezone_aware_expires_at_normalized(client):
    headers = _auth_headers(client)

    past_aware = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat().replace("+00:00", "Z")
    past_resp = client.post(
        "/api/admin/api-tokens",
        headers=headers,
        json={"name": "Past Aware Key", "expires_at": past_aware},
    )
    assert past_resp.status_code == 200, past_resp.text
    assert (
        client.get("/api/v1/tasks", headers={"X-API-Key": past_resp.json()["token"]}).status_code
        == 401
    )

    # +03:00 offset 1 hour in the future must be accepted without TypeError.
    tz_plus_3 = timezone(timedelta(hours=3))
    future_aware = (datetime.now(tz_plus_3) + timedelta(hours=1)).isoformat()
    future_resp = client.post(
        "/api/admin/api-tokens",
        headers=headers,
        json={"name": "Future Aware Key", "expires_at": future_aware},
    )
    assert future_resp.status_code == 200, future_resp.text
    assert (
        client.get("/api/v1/tasks", headers={"X-API-Key": future_resp.json()["token"]}).status_code
        == 200
    )

