"""Phase 5 tests: WorkflowRule event/schedule engine, mail probes/templates, agent queue & /api/v1."""
from __future__ import annotations

import json
from datetime import timedelta

import pytest

from app import email_service, models
from app.automation import emit, scheduled_cycle
from app.database import utc_now
from app.order_ops import analyze_order
from app.routers.channels import upsert_chat
import integration_worker


def _login(client, username: str = "user1", password: str = "password1") -> dict[str, str]:
    resp = client.post("/api/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return {"Authorization": "Bearer " + resp.json()["access_token"]}


def _setup_funnel_stages(client, admin_headers: dict[str, str]):
    funnel = client.post(
        "/api/funnels",
        headers=admin_headers,
        json={"name": "Workflow Funnel", "with_default_stages": False},
    )
    assert funnel.status_code == 200, funnel.text
    fid = funnel.json()["id"]

    def _mk_stage(name: str, key: str, pos: int, is_final: bool = False, requires_result: bool = False):
        r = client.post(
            "/api/stages",
            headers=admin_headers,
            json={
                "funnel_id": fid,
                "name": name,
                "key": key,
                "position": pos,
                "is_final": is_final,
                "requires_result": requires_result,
                "assignee_can_set": True,
            },
        )
        assert r.status_code == 200, r.text
        return r.json()

    s_new = _mk_stage("Новая", "wf_new", 0)
    s_wait = _mk_stage("Ожидание", "wf_wait", 1)
    s_prog = _mk_stage("В работе", "wf_prog", 2)
    s_done = _mk_stage("Готово", "wf_done", 3, is_final=True, requires_result=True)
    return fid, s_new, s_wait, s_prog, s_done


def test_workflow_chain_order_analyzed_to_task_completed_and_upsert(
    client, seeded_session_factory, monkeypatch
):
    headers = _login(client)
    fid, s_new, _s_wait, s_prog, s_done = _setup_funnel_stages(client, headers)

    # 1. Create order_analyzed -> convert_order rule with minimum_score=70 & workflow_key
    r1 = client.post(
        "/api/integrations/automations",
        headers=headers,
        json={
            "name": "High score order -> task",
            "event": "order_analyzed",
            "workflow_key": "wf-high-score-convert",
            "minimum_score": 70,
            "action_type": "convert_order",
            "target_funnel_id": fid,
            "target_stage_id": s_new["id"],
            "enabled": True,
        },
    )
    assert r1.status_code == 200, r1.text
    rule_convert = r1.json()

    # Upsert with same workflow_key updates idempotently (same rule ID)
    r1_upd = client.post(
        "/api/integrations/automations",
        headers=headers,
        json={
            "name": "High score order -> task (updated)",
            "event": "order_analyzed",
            "workflow_key": "wf-high-score-convert",
            "minimum_score": 75,
            "action_type": "convert_order",
            "target_funnel_id": fid,
            "target_stage_id": s_new["id"],
            "enabled": True,
        },
    )
    assert r1_upd.status_code == 200, r1_upd.text
    assert r1_upd.json()["id"] == rule_convert["id"]
    assert r1_upd.json()["minimum_score"] == 75

    # 2. Agent trigger on task_created
    r_agent = client.post(
        "/api/integrations/agent/triggers",
        headers=headers,
        json={
            "name": "Notify agent on task_created",
            "event": "task_created",
            "condition_funnel_id": fid,
            "prompt": "Prepare checklist for task",
            "enabled": True,
        },
    )
    assert r_agent.status_code == 200, r_agent.text

    # 3. Follow-up rule on task_completed requiring result and matching condition_task_rule_id
    r_follow = client.post(
        "/api/integrations/automations",
        headers=headers,
        json={
            "name": "Follow-up after convert task done",
            "event": "task_completed",
            "condition_task_rule_id": rule_convert["id"],
            "require_result": True,
            "action_type": "create_task",
            "target_stage_id": s_prog["id"],
            "title_template": "QA: {task_title}",
            "description_template": "Result was: {task_result}",
            "enabled": True,
        },
    )
    assert r_follow.status_code == 200, r_follow.text

    # Reject creating create_task targeting a final stage
    r_bad_stage = client.post(
        "/api/integrations/automations",
        headers=headers,
        json={
            "name": "Invalid final target",
            "event": "task_created",
            "action_type": "create_task",
            "target_stage_id": s_done["id"],
            "title_template": "Bad",
            "enabled": True,
        },
    )
    assert r_bad_stage.status_code == 422

    # Create order & analyze with mocked AI (score 88 >= 75)
    order_resp = client.post(
        "/api/orders",
        headers=headers,
        json={"title": "Build CRM Portal", "description": "Full stack CRM needed"},
    )
    assert order_resp.status_code == 201, order_resp.text
    order_id = order_resp.json()["id"]

    monkeypatch.setattr(
        "app.order_ops.require_ai",
        lambda db: {"base_url": "https://mock", "api_key": "k", "model": "mock-m", "configured": True},
    )
    monkeypatch.setattr(
        "app.order_ops.chat_completion",
        lambda db, **kwargs: json.dumps(
            {
                "summary": "Great CRM project",
                "score": 88,
                "risks": [],
                "technologies": ["Python", "Vue"],
                "recommendation": "Take it",
                "response_draft": "Добрый день, готовы обсудить!",
            },
            ensure_ascii=False,
        ),
    )

    with seeded_session_factory() as db:
        order = db.get(models.Order, order_id)
        analyze_order(db, order)
        task = db.query(models.Task).filter(models.Task.order_id == order_id).first()
        assert task is not None
        assert task.stage_id == s_new["id"]
        assert task.automation_rule_id == rule_convert["id"]
        task_id = task.id

        # AgentJob should have been enqueued on task_created
        jobs = db.query(models.AgentJob).filter(models.AgentJob.event == "task_created").all()
        assert len(jobs) == 1

    # Add result comment and move task to final stage -> triggers task_completed -> creates QA task
    c_resp = client.post(
        f"/api/tasks/{task_id}/comments",
        headers=headers,
        json={"text": "Deployed to staging", "is_result": True},
    )
    assert c_resp.status_code == 200, c_resp.text

    st_resp = client.patch(
        f"/api/tasks/{task_id}/status",
        headers=headers,
        json={"stage_id": s_done["id"]},
    )
    assert st_resp.status_code == 200, st_resp.text

    tasks_list = client.get("/api/tasks", headers=headers).json()
    qa_tasks = [t for t in tasks_list if t["title"] == "QA: Build CRM Portal"]
    assert len(qa_tasks) == 1
    assert qa_tasks[0]["stage_id"] == s_prog["id"]
    assert qa_tasks[0]["description"] == "Result was: Deployed to staging"

    # FK-safe delete of rule that has RuleExecution rows
    del_resp = client.delete(
        f"/api/integrations/automations/{rule_convert['id']}", headers=headers
    )
    assert del_resp.status_code == 204


def test_message_received_moves_waiting_task(client, seeded_session_factory):
    headers = _login(client)
    _fid, _s_new, s_wait, s_prog, _s_done = _setup_funnel_stages(client, headers)

    crm_client = client.post(
        "/api/clients", headers=headers, json={"name": "Chat Client"}
    ).json()

    rule_resp = client.post(
        "/api/integrations/automations",
        headers=headers,
        json={
            "name": "Inbound chat moves waiting task",
            "event": "message_received",
            "action_type": "move_tasks",
            "move_scope": "client_stage",
            "move_from_stage_ids": [s_wait["id"]],
            "target_stage_id": s_prog["id"],
            "enabled": True,
        },
    )
    assert rule_resp.status_code == 200, rule_resp.text

    with seeded_session_factory() as db:
        admin = db.query(models.User).filter(models.User.username == "user1").one()
        task = models.Task(
            title="Waiting for reply",
            description="",
            status=s_wait["key"],
            stage_id=s_wait["id"],
            creator_id=admin.id,
            client_id=crm_client["id"],
            version=1,
        )
        db.add(task)
        conn = models.ChannelConnection(
            provider="kwork", label="Kwork", enabled=True, status="ready"
        )
        db.add(conn)
        db.flush()
        chat = models.ChannelConversation(
            connection_id=conn.id,
            external_id="peer-chat-1",
            title="Chat Client",
            client_id=crm_client["id"],
            task_id=task.id,
        )
        db.add(chat)
        db.commit()
        task_id = task.id
        conn_id = conn.id

        upsert_chat(
            db,
            conn_id,
            {
                "external_id": "peer-chat-1",
                "title": "Chat Client",
                "messages": [
                    {"external_id": "m-in-1", "body": "Готовы начинать!", "direction": "in"}
                ],
            },
        )
        db.commit()

        moved = db.get(models.Task, task_id)
        assert moved.stage_id == s_prog["id"]
        assert moved.status == s_prog["key"]
        assert moved.version >= 2


def test_cycle_protection_and_idempotency(client, seeded_session_factory):
    headers = _login(client)
    _fid, _s_new, s_wait, s_prog, _s_done = _setup_funnel_stages(client, headers)

    # Rule A: stage_changed -> s_wait moves task to s_prog
    r_a = client.post(
        "/api/integrations/automations",
        headers=headers,
        json={
            "name": "Ping",
            "event": "stage_changed",
            "watch_to_stage_id": s_wait["id"],
            "action_type": "move_tasks",
            "move_scope": "trigger_task",
            "move_from_stage_id": s_wait["id"],
            "target_stage_id": s_prog["id"],
            "enabled": True,
        },
    )
    assert r_a.status_code == 200
    # Rule B: stage_changed -> s_prog moves task back to s_wait (potential A->B->A loop)
    r_b = client.post(
        "/api/integrations/automations",
        headers=headers,
        json={
            "name": "Pong",
            "event": "stage_changed",
            "watch_to_stage_id": s_prog["id"],
            "action_type": "move_tasks",
            "move_scope": "trigger_task",
            "move_from_stage_id": s_prog["id"],
            "target_stage_id": s_wait["id"],
            "enabled": True,
        },
    )
    assert r_b.status_code == 200

    # Also test idempotency with a create_task rule
    r_idem = client.post(
        "/api/integrations/automations",
        headers=headers,
        json={
            "name": "Idempotent rule",
            "event": "mail_received",
            "action_type": "create_task",
            "target_stage_id": s_prog["id"],
            "title_template": "Mail: {mail_subject}",
            "enabled": True,
        },
    )
    assert r_idem.status_code == 200

    with seeded_session_factory() as db:
        admin = db.query(models.User).filter(models.User.username == "user1").one()
        task = models.Task(
            title="Bounce task",
            description="",
            status=s_wait["key"],
            stage_id=s_wait["id"],
            creator_id=admin.id,
            version=1,
        )
        db.add(task)
        db.flush()

        # Should terminate cleanly without RecursionError!
        emit(
            db,
            "stage_changed",
            {"task_id": task.id, "stage_id": s_wait["id"], "event_key": "bounce-1"},
        )
        db.commit()
        assert task.version <= 5

        # Idempotency: emit same event_key twice -> only 1 task created
        emit(db, "mail_received", {"subject": "Hello"}, event_key="dup-key-1")
        emit(db, "mail_received", {"subject": "Hello"}, event_key="dup-key-1")
        db.commit()
        created = db.query(models.Task).filter(models.Task.title == "Mail: Hello").all()
        assert len(created) == 1


def test_scheduled_cycle_and_integration_worker(client, seeded_session_factory):
    headers = _login(client)
    _fid, s_new, _s_wait, s_prog, _s_done = _setup_funnel_stages(client, headers)

    r_inact = client.post(
        "/api/integrations/automations",
        headers=headers,
        json={
            "name": "Stale task alert",
            "event": "task_inactive",
            "inactivity_days": 5,
            "action_type": "create_task",
            "target_stage_id": s_prog["id"],
            "title_template": "Follow up: {task_title}",
            "enabled": True,
        },
    )
    assert r_inact.status_code == 200

    r_sched = client.post(
        "/api/integrations/agent/triggers",
        headers=headers,
        json={
            "name": "Hourly agent check",
            "event": "schedule",
            "interval_minutes": 10,
            "prompt": "Check pipeline",
            "enabled": True,
        },
    )
    assert r_sched.status_code == 200

    with seeded_session_factory() as db:
        admin = db.query(models.User).filter(models.User.username == "user1").one()
        stale = models.Task(
            title="Old Task",
            description="",
            status=s_new["key"],
            stage_id=s_new["id"],
            creator_id=admin.id,
            created_at=utc_now() - timedelta(days=10),
            updated_at=utc_now() - timedelta(days=10),
        )
        db.add(stale)
        db.commit()

        counts = integration_worker.run_cycle(db)
        assert counts["workflow_fired"] >= 2
        assert db.query(models.Task).filter(models.Task.title == "Follow up: Old Task").count() == 1
        assert db.query(models.AgentJob).filter(models.AgentJob.event == "schedule").count() == 1


def test_mail_integration_shared_settings_probe_and_safe_templates(
    client, seeded_session_factory, monkeypatch
):
    admin_headers = _login(client, "user1", "password1")
    user2_headers = _login(client, "user2", "password2")

    # Save via /api/admin/email, verify visible via /api/integrations/mail/settings without leaking secrets
    put_admin = client.put(
        "/api/admin/email",
        headers=admin_headers,
        json={
            "smtp_host": "smtp.example.com",
            "smtp_port": 587,
            "smtp_user": "bot@example.com",
            "smtp_password": "secret-smtp-password",
            "from_email": "bot@example.com",
            "from_name": "CRM Bot",
            "use_tls": True,
            "use_ssl": False,
            "imap_host": "imap.example.com",
            "imap_port": 993,
            "imap_user": "bot@example.com",
            "imap_password": "secret-imap-password",
            "imap_use_ssl": True,
            "imap_folder": "INBOX",
        },
    )
    assert put_admin.status_code == 200, put_admin.text

    get_int = client.get("/api/integrations/mail/settings", headers=admin_headers)
    assert get_int.status_code == 200
    body = get_int.json()
    assert body["smtp_host"] == "smtp.example.com"
    assert body["imap_host"] == "imap.example.com"
    assert body["smtp_password"] == ""
    assert body["imap_password"] == ""
    assert body["smtp_password_configured"] is True
    assert body["imap_password_configured"] is True

    # Blank password on PUT preserves existing password
    put_int = client.put(
        "/api/integrations/mail/settings",
        headers=admin_headers,
        json={
            "smtp_host": "smtp.example.com",
            "smtp_port": 587,
            "smtp_user": "bot@example.com",
            "smtp_password": "",
            "from_email": "bot@example.com",
            "imap_host": "imap.example.com",
            "imap_port": 993,
            "imap_user": "bot@example.com",
            "imap_password": "",
        },
    )
    assert put_int.status_code == 200
    with seeded_session_factory() as db:
        s = email_service.get_settings(db)
        assert s.smtp_password == "secret-smtp-password"
        assert s.imap_password == "secret-imap-password"

    # Mocked non-sending SMTP noop + IMAP select(readonly=True)
    probe_calls: list[str] = []

    class FakeSMTP:
        def __init__(self, host, port, timeout=15):
            probe_calls.append(f"smtp:{host}:{port}")

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def ehlo(self):
            probe_calls.append("smtp:ehlo")

        def starttls(self, context=None):
            probe_calls.append("smtp:starttls")

        def login(self, user, pwd):
            probe_calls.append(f"smtp:login:{user}")

        def noop(self):
            probe_calls.append("smtp:noop")
            return (250, b"OK")

    class FakeIMAP:
        def __init__(self, host, port, timeout=15):
            probe_calls.append(f"imap:{host}:{port}")

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def login(self, user, pwd):
            probe_calls.append(f"imap:login:{user}")

        def select(self, folder, readonly=False):
            probe_calls.append(f"imap:select:{folder}:readonly={readonly}")
            return ("OK", [b"1"])

    monkeypatch.setattr(email_service.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(email_service.imaplib, "IMAP4_SSL", FakeIMAP)

    test_resp = client.post("/api/integrations/mail/test", headers=admin_headers)
    assert test_resp.status_code == 200, test_resp.text
    assert test_resp.json()["ok"] is True
    assert test_resp.json()["smtp"]["ok"] is True
    assert test_resp.json()["imap"]["ok"] is True
    assert "smtp:noop" in probe_calls
    assert "imap:select:INBOX:readonly=True" in probe_calls

    # Mail templates: reject unsafe attribute traversal on create
    bad_tpl = client.post(
        "/api/integrations/mail/templates",
        headers=admin_headers,
        json={
            "name": "Evil",
            "subject_template": "Hi {task_title.__class__}",
            "body_template": "Body",
        },
    )
    assert bad_tpl.status_code == 422

    # Valid template & safe render
    good_tpl = client.post(
        "/api/integrations/mail/templates",
        headers=admin_headers,
        json={
            "name": "Greeting",
            "subject_template": "Re: {task_title}",
            "body_template": "Hello {client_name}, task #{task_id}!",
        },
    )
    assert good_tpl.status_code == 201, good_tpl.text
    tpl_id = good_tpl.json()["id"]

    c_row = client.post(
        "/api/clients", headers=admin_headers, json={"name": "Acme Corp", "email": "a@acme.io"}
    ).json()
    t_row = client.post(
        "/api/tasks",
        headers=admin_headers,
        json={"title": "Landing Page", "client_id": c_row["id"]},
    ).json()

    rendered = client.post(
        f"/api/integrations/mail/templates/{tpl_id}/render",
        headers=admin_headers,
        json={"task_id": t_row["id"]},
    )
    assert rendered.status_code == 200, rendered.text
    assert rendered.json()["subject"] == "Re: Landing Page"
    assert rendered.json()["body"] == f"Hello Acme Corp, task #{t_row['id']}!"

    # Non-admin user2 cannot render using a task they cannot view (403)
    denied = client.post(
        f"/api/integrations/mail/templates/{tpl_id}/render",
        headers=user2_headers,
        json={"task_id": t_row["id"]},
    )
    assert denied.status_code == 403

    # Also verify unsafe template stored directly in DB is rejected at render time
    with seeded_session_factory() as db:
        evil = models.MessageTemplate(
            name="DB Evil",
            subject_template="Hi",
            body_template="{task_title.__class__.__mro__}",
        )
        db.add(evil)
        db.commit()
        evil_id = evil.id

    evil_render = client.post(
        f"/api/integrations/mail/templates/{evil_id}/render",
        headers=admin_headers,
        json={"task_id": t_row["id"]},
    )
    assert evil_render.status_code == 422


def test_agent_tokens_scopes_jobs_claim_complete_and_v1_endpoints(
    client, seeded_session_factory
):
    admin_headers = _login(client, "user1", "password1")

    # 1. Create legacy scrm_ token via /api/admin/api-tokens (read+write)
    scrm_resp = client.post(
        "/api/admin/api-tokens",
        headers=admin_headers,
        json={"name": "Legacy Token", "scopes": ["read", "write"]},
    )
    assert scrm_resp.status_code == 200, scrm_resp.text
    scrm_raw = scrm_resp.json()["token"]
    assert scrm_raw.startswith("scrm_")

    # 2. Create crm_ agent token (admin read+write)
    crm_resp = client.post(
        "/api/integrations/agent/tokens",
        headers=admin_headers,
        json={"name": "Admin Agent", "scopes": ["read", "write"], "expires_days": 30},
    )
    assert crm_resp.status_code == 201, crm_resp.text
    crm_raw = crm_resp.json()["token"]
    crm_token_id = crm_resp.json()["id"]
    assert crm_raw.startswith("crm_")

    # 3. Create read-only crm_ token
    ro_resp = client.post(
        "/api/integrations/agent/tokens",
        headers=admin_headers,
        json={"name": "Read Only Agent", "scopes": ["read"]},
    )
    assert ro_resp.status_code == 201
    ro_raw = ro_resp.json()["token"]

    # 4. Create non-admin user2 write token
    with seeded_session_factory() as db:
        user2 = db.query(models.User).filter(models.User.username == "user2").one()
        user2_id = user2.id

    non_admin_resp = client.post(
        "/api/integrations/agent/tokens",
        headers=admin_headers,
        json={"name": "User2 Agent", "scopes": ["read", "write"], "actor_user_id": user2_id},
    )
    assert non_admin_resp.status_code == 201
    non_admin_raw = non_admin_resp.json()["token"]

    # Both scrm_ and crm_ work; accidental "Bearer ..." + quotes in X-API-Key stripped
    assert client.get("/api/v1/funnels", headers={"X-API-Key": f'  "Bearer {scrm_raw}"  '}).status_code == 200
    assert client.get("/api/v1/funnels", headers={"Authorization": f"Bearer {crm_raw}"}).status_code == 200

    # Read-only token can GET but is blocked on POST/PATCH (403)
    assert client.get("/api/v1/clients", headers={"X-API-Key": ro_raw}).status_code == 200
    assert (
        client.post(
            "/api/v1/clients",
            headers={"X-API-Key": ro_raw},
            json={"name": "Blocked"},
        ).status_code
        == 403
    )

    # Atomic intake: creates Client + Order + Task
    intake_resp = client.post(
        "/api/v1/intake",
        headers={"Authorization": f"Bearer {crm_raw}"},
        json={
            "title": "Mobile App MVP",
            "description": "Need iOS + Android app",
            "url": "https://example.com/rfp/1",
            "client": {
                "name": "Example Client",
                "website": "https://www.Example.com/company",
                "email": "ceo@example.com",
            },
        },
    )
    assert intake_resp.status_code == 201, intake_resp.text
    intake_data = intake_resp.json()
    task_id = intake_data["task"]["id"]
    client_id = intake_data["client"]["id"]
    assert intake_data["order"]["id"] == intake_data["task"]["order_id"]

    # Add another client with similar-looking domain to test exact host match
    client.post(
        "/api/v1/clients",
        headers={"Authorization": f"Bearer {crm_raw}"},
        json={"name": "Decoy", "website": "https://notexample.com"},
    )

    # Filter clients by ?domain=example.com
    dom_resp = client.get(
        "/api/v1/clients?domain=example.com",
        headers={"Authorization": f"Bearer {crm_raw}"},
    )
    assert dom_resp.status_code == 200
    dom_ids = [c["id"] for c in dom_resp.json()]
    assert dom_ids == [client_id]

    # PATCH /api/v1/clients/{id}
    patch_c = client.patch(
        f"/api/v1/clients/{client_id}",
        headers={"Authorization": f"Bearer {crm_raw}"},
        json={"notes": "VIP lead"},
    )
    assert patch_c.status_code == 200
    assert patch_c.json()["notes"] == "VIP lead"

    # Comments & timeline on /api/v1/tasks/{id}
    c_add = client.post(
        f"/api/v1/tasks/{task_id}/comments",
        headers={"Authorization": f"Bearer {crm_raw}"},
        json={"text": "Agent analyzed requirements", "is_result": False},
    )
    assert c_add.status_code == 201, c_add.text
    assert len(client.get(f"/api/v1/tasks/{task_id}/comments", headers={"Authorization": f"Bearer {crm_raw}"}).json()) >= 1
    assert len(client.get(f"/api/v1/tasks/{task_id}/timeline", headers={"Authorization": f"Bearer {crm_raw}"}).json()) >= 1

    # Channels & Mail /api/v1 endpoints
    assert client.get("/api/v1/channels/connections", headers={"Authorization": f"Bearer {crm_raw}"}).status_code == 200
    assert client.get("/api/v1/mail/messages", headers={"Authorization": f"Bearer {crm_raw}"}).status_code == 200

    # --- Agent Job Queue claim / complete tests ---
    with seeded_session_factory() as db:
        job1 = models.AgentJob(event="order_received", payload_json='{"order_id": 1}', status="pending")
        job2 = models.AgentJob(
            event="order_received",
            payload_json='{"order_id": 2}',
            status="leased",
            lease_token="expired-tok",
            leased_by=crm_token_id,
            lease_until=utc_now() - timedelta(minutes=5),
        )
        db.add_all([job1, job2])
        db.commit()
        job1_id, job2_id = job1.id, job2.id

    # Non-admin token rejected on claim (403)
    assert (
        client.post("/api/v1/jobs/claim", headers={"Authorization": f"Bearer {non_admin_raw}"}).status_code
        == 403
    )

    # Admin claims job1
    claim1 = client.post("/api/v1/jobs/claim", headers={"Authorization": f"Bearer {crm_raw}"})
    assert claim1.status_code == 200
    claimed1 = claim1.json()["job"]
    assert claimed1["id"] == job1_id
    assert claimed1["lease_token"]

    # GET /api/integrations/agent/jobs NEVER leaks lease_token
    jobs_admin = client.get("/api/integrations/agent/jobs", headers=admin_headers).json()
    assert all("lease_token" not in j for j in jobs_admin)

    # Empty lease_token -> 422, wrong lease_token -> 403 (never 500)
    assert (
        client.post(
            f"/api/v1/jobs/{job1_id}/complete",
            headers={"Authorization": f"Bearer {crm_raw}"},
            json={"lease_token": "", "result": {}},
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"/api/v1/jobs/{job1_id}/complete",
            headers={"Authorization": f"Bearer {crm_raw}"},
            json={"lease_token": "wrong-token", "result": {}},
        ).status_code
        == 403
    )

    # Valid complete -> done
    done1 = client.post(
        f"/api/v1/jobs/{job1_id}/complete",
        headers={"Authorization": f"Bearer {crm_raw}"},
        json={"lease_token": claimed1["lease_token"], "result": {"summary": "ok"}, "success": True},
    )
    assert done1.status_code == 200
    assert done1.json()["status"] == "done"

    # Expired lease job2 is reclaimable
    claim2 = client.post("/api/v1/jobs/claim", headers={"Authorization": f"Bearer {crm_raw}"})
    assert claim2.status_code == 200
    claimed2 = claim2.json()["job"]
    assert claimed2["id"] == job2_id
    assert claimed2["lease_token"] != "expired-tok"

    # Demoted user blocked on complete (403)
    with seeded_session_factory() as db:
        u1 = db.query(models.User).filter(models.User.username == "user1").one()
        u1.is_admin = False
        db.commit()

    demoted_complete = client.post(
        f"/api/v1/jobs/{job2_id}/complete",
        headers={"Authorization": f"Bearer {crm_raw}"},
        json={"lease_token": claimed2["lease_token"], "result": {}},
    )
    assert demoted_complete.status_code == 403

    # Restore admin, then test revoked & expired token rejection (401)
    with seeded_session_factory() as db:
        u1 = db.query(models.User).filter(models.User.username == "user1").one()
        u1.is_admin = True
        db.commit()

    rev = client.delete(f"/api/integrations/agent/tokens/{crm_token_id}", headers=admin_headers)
    assert rev.status_code == 204
    assert client.get("/api/v1/funnels", headers={"Authorization": f"Bearer {crm_raw}"}).status_code == 401


def test_mail_messages_and_send_enforce_task_and_client_access_control(
    client, seeded_session_factory
):
    admin_headers = _login(client, "user1", "password1")
    user2_headers = _login(client, "user2", "password2")

    # Create two separate teams: Exec Team (user1) and Sales Team (user2)
    team = client.post("/api/admin/teams", headers=admin_headers, json={"name": "Exec Team"}).json()
    team2 = client.post("/api/admin/teams", headers=admin_headers, json={"name": "Sales Team"}).json()
    with seeded_session_factory() as db:
        u1 = db.query(models.User).filter(models.User.username == "user1").one()
        u2 = db.query(models.User).filter(models.User.username == "user2").one()
        u1_id, u2_id = u1.id, u2.id

    client.post(
        f"/api/admin/teams/{team['id']}/members",
        headers=admin_headers,
        json={"user_id": u1_id},
    )
    client.post(
        f"/api/admin/teams/{team2['id']}/members",
        headers=admin_headers,
        json={"user_id": u2_id},
    )

    # Create a private funnel owned by Exec Team so user2 has no visibility into it
    priv_funnel = client.post(
        "/api/funnels",
        headers=admin_headers,
        json={"name": "Exec Funnel", "team_id": team["id"], "with_default_stages": True},
    ).json()
    priv_stage_id = priv_funnel["stages"][0]["id"]
    priv_stage_key = priv_funnel["stages"][0]["key"]

    # Create a private client owned by Exec Team and a private task for user1
    with seeded_session_factory() as db:
        priv_client = models.Client(
            name="Private Client",
            email="secret@private.example",
            owner_team_id=team["id"],
        )
        db.add(priv_client)
        db.flush()
        priv_task = models.Task(
            title="Private Task",
            description="",
            status=priv_stage_key,
            stage_id=priv_stage_id,
            creator_id=u1_id,
            client_id=priv_client.id,
        )
        db.add(priv_task)
        db.flush()

        # Seed 3 emails: private task mail, private client-only mail, and unlinked mail
        db.add_all(
            [
                models.MailMessage(
                    client_id=priv_client.id,
                    task_id=priv_task.id,
                    direction=models.MailDirection.INBOUND,
                    subject="Secret Task Mail",
                    body="Confidential task details",
                    from_addr="secret@private.example",
                    to_addrs='["crm@example.com"]',
                    cc_addrs="[]",
                    message_id="<priv-task-1@example.com>",
                ),
                models.MailMessage(
                    client_id=priv_client.id,
                    task_id=None,
                    direction=models.MailDirection.INBOUND,
                    subject="Secret Client Mail",
                    body="Confidential client details",
                    from_addr="secret@private.example",
                    to_addrs='["crm@example.com"]',
                    cc_addrs="[]",
                    message_id="<priv-client-1@example.com>",
                ),
                models.MailMessage(
                    client_id=None,
                    task_id=None,
                    direction=models.MailDirection.OUTBOUND,
                    subject="Unlinked Admin Mail",
                    body="Internal admin note",
                    from_addr="crm@example.com",
                    to_addrs='["someone@example.com"]',
                    cc_addrs="[]",
                    message_id="<unlinked-1@example.com>",
                ),
            ]
        )
        db.commit()
        priv_client_id = priv_client.id
        priv_task_id = priv_task.id

    # Admin can see all 3 messages
    admin_msgs = client.get("/api/integrations/mail/messages", headers=admin_headers)
    assert admin_msgs.status_code == 200
    assert len(admin_msgs.json()) >= 3

    # Non-admin user2: unfiltered GET excludes private task, private client, and unlinked mail
    u2_list = client.get("/api/integrations/mail/messages", headers=user2_headers)
    assert u2_list.status_code == 200
    assert u2_list.json() == []

    # Non-admin user2: explicit task_id or client_id returns 403
    assert (
        client.get(
            f"/api/integrations/mail/messages?task_id={priv_task_id}",
            headers=user2_headers,
        ).status_code
        == 403
    )
    assert (
        client.get(
            f"/api/integrations/mail/messages?client_id={priv_client_id}",
            headers=user2_headers,
        ).status_code
        == 403
    )

    # Non-admin user2: POST /api/integrations/mail/send with private client_id returns 403
    send_denied = client.post(
        "/api/integrations/mail/send",
        headers=user2_headers,
        json={
            "to_email": "secret@private.example",
            "subject": "Spoof",
            "body": "Trying to attach to private client",
            "client_id": priv_client_id,
        },
    )
    assert send_denied.status_code == 403

    # Same enforcement via /api/v1/mail/* using a non-admin user2 API token
    u2_tok = client.post(
        "/api/integrations/agent/tokens",
        headers=admin_headers,
        json={"name": "User2 Mail Token", "scopes": ["read", "write"], "actor_user_id": u2_id},
    ).json()["token"]
    u2_api_headers = {"Authorization": f"Bearer {u2_tok}"}

    assert client.get("/api/v1/mail/messages", headers=u2_api_headers).json() == []
    assert (
        client.get(
            f"/api/v1/mail/messages?task_id={priv_task_id}", headers=u2_api_headers
        ).status_code
        == 403
    )
    assert (
        client.get(
            f"/api/v1/mail/messages?client_id={priv_client_id}", headers=u2_api_headers
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/mail/send",
            headers=u2_api_headers,
            json={
                "to_email": "secret@private.example",
                "subject": "Spoof v1",
                "body": "Trying via v1",
                "client_id": priv_client_id,
            },
        ).status_code
        == 403
    )
