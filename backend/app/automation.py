"""Планировщик и исполнение правил автоматизации."""

import asyncio
import json
from datetime import datetime, date, timedelta
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from . import models
from . import email_service
from .database import SessionLocal, lock_for_update, utc_now
from .timeline import add_event, add_client_event, client_last_activity_at
from .stages import default_stage, get_stage


def _parse_ids(raw: str) -> list[int]:
    try:
        data = json.loads(raw or "[]")
        return [int(x) for x in data]
    except (TypeError, ValueError, json.JSONDecodeError):
        return []


def _render(template: str, context: dict) -> str:
    result = template or ""
    for key, value in context.items():
        result = result.replace("{" + key + "}", str(value))
    return result


def _stage_name(stage: Optional[models.Stage], fallback: str = "") -> str:
    return stage.name if stage else fallback


def _rule_context(
    rule: models.AutomationRule,
    *,
    source_task: Optional[models.Task] = None,
    source_client: Optional[models.Client] = None,
    source_mail: Optional[models.MailMessage] = None,
) -> dict:
    source_stage = source_task.stage if source_task else None
    client = source_client
    if client is None and source_task is not None:
        client = source_task.client
    return {
        "rule": rule.name,
        "date": date.today().isoformat(),
        "source_title": source_task.title if source_task else "",
        "source_id": source_task.id if source_task else "",
        "source_status": _stage_name(
            source_stage, getattr(source_task, "status", "") if source_task else ""
        ),
        "source_stage": _stage_name(source_stage),
        "client_name": client.name if client else "",
        "client_company": client.company if client else "",
        "client_id": client.id if client else "",
        "client_email": client.email if client else "",
        "client_phone": client.phone if client else "",
        "notes": client.notes if client else "",
        "mail_subject": source_mail.subject if source_mail else "",
        "mail_from": source_mail.from_addr if source_mail else "",
        "mail_body": (source_mail.body or "")[:2000] if source_mail else "",
    }


def _resolve_client(
    source_task: Optional[models.Task],
    source_client: Optional[models.Client],
) -> Optional[models.Client]:
    if source_client is not None:
        return source_client
    if source_task is not None:
        return source_task.client
    return None


def create_task_from_rule(
    db: Session,
    rule: models.AutomationRule,
    *,
    source_task: Optional[models.Task] = None,
    source_client: Optional[models.Client] = None,
    source_mail: Optional[models.MailMessage] = None,
) -> models.Task:
    context = _rule_context(
        rule,
        source_task=source_task,
        source_client=source_client,
        source_mail=source_mail,
    )
    title = _render(rule.title_template, context).strip() or rule.name
    description = _render(rule.description_template, context)

    assignee_ids = _parse_ids(rule.assignee_ids_json)
    observer_ids = _parse_ids(rule.observer_ids_json)
    assignees = (
        db.query(models.User).filter(models.User.id.in_(assignee_ids)).all()
        if assignee_ids
        else []
    )
    observers = (
        db.query(models.User).filter(models.User.id.in_(observer_ids)).all()
        if observer_ids
        else []
    )

    due_date = None
    if rule.due_offset_days is not None:
        due_date = date.today() + timedelta(days=rule.due_offset_days)

    client = _resolve_client(source_task, source_client)
    client_id = client.id if client else None

    stage = None
    if rule.target_stage_id:
        stage = get_stage(db, rule.target_stage_id)
    if stage is None and rule.condition_stage_id:
        stage = get_stage(db, rule.condition_stage_id)
    if stage is None:
        stage = default_stage(db)

    task = models.Task(
        title=title,
        description=description,
        due_date=due_date,
        creator_id=rule.creator_id,
        client_id=client_id,
        stage_id=stage.id,
        status=stage.key,
        assignees=assignees,
        observers=observers,
    )
    db.add(task)
    db.flush()

    detail = f"Правило «{rule.name}»"
    if source_task:
        detail += f" (по задаче #{source_task.id})"
    if client:
        detail += f" (по клиенту «{client.name}»)"
    add_event(
        db,
        task.id,
        models.TimelineEventType.AUTOMATION,
        "Задача создана автоматически",
        detail=detail,
        meta={
            "rule_id": rule.id,
            "source_task_id": source_task.id if source_task else None,
            "source_client_id": client.id if client else None,
        },
        mirror_to_client=False,
    )
    add_event(
        db,
        task.id,
        models.TimelineEventType.CREATED,
        "Задача создана",
        detail=title,
        meta={"via": "automation", "rule_id": rule.id},
        mirror_to_client=bool(client_id),
    )

    if client:
        add_client_event(
            db,
            client.id,
            models.ClientEventType.AUTOMATION,
            f"Автозадача: {title}",
            detail=detail,
            meta={"rule_id": rule.id, "task_id": task.id},
        )
    return task


def send_email_from_rule(
    db: Session,
    rule: models.AutomationRule,
    *,
    source_task: Optional[models.Task] = None,
    source_client: Optional[models.Client] = None,
    source_mail: Optional[models.MailMessage] = None,
) -> bool:
    """Отправить письмо по правилу. Возвращает True при успехе."""
    context = _rule_context(
        rule,
        source_task=source_task,
        source_client=source_client,
        source_mail=source_mail,
    )
    to_raw = _render(rule.email_to_template or "{client_email}", context).strip()
    subject = _render(rule.title_template, context).strip() or rule.name
    body = _render(rule.description_template, context)

    to_emails = [addr.strip() for addr in to_raw.replace(";", ",").split(",") if addr.strip()]
    if not to_emails:
        return False

    settings = email_service.get_settings(db)
    if settings is None or not email_service.is_configured(settings):
        return False

    try:
        email_service.send_email(
            settings,
            to_emails=to_emails,
            subject=subject,
            body=body,
        )
    except Exception:
        return False

    client = _resolve_client(source_task, source_client)
    detail = f"Правило «{rule.name}» · Кому: {', '.join(to_emails)}"
    meta = {
        "rule_id": rule.id,
        "to": to_emails,
        "subject": subject,
        "via": "automation",
    }

    if source_task is not None:
        add_event(
            db,
            source_task.id,
            models.TimelineEventType.EMAIL_SENT,
            f"Автописьмо: {subject}",
            actor_id=rule.creator_id,
            detail=f"{detail}\n\n{body[:500]}",
            meta=meta,
        )
    elif client is not None:
        add_client_event(
            db,
            client.id,
            models.ClientEventType.EMAIL_SENT,
            f"Автописьмо: {subject}",
            actor_id=rule.creator_id,
            detail=f"{detail}\n\n{body[:500]}",
            meta=meta,
        )
    return True


def _tasks_for_move(
    db: Session,
    rule: models.AutomationRule,
    *,
    source_task: Optional[models.Task],
    source_client: Optional[models.Client],
    from_id: int,
) -> list[models.Task]:
    scope = rule.move_scope or models.MoveScope.CLIENT_STAGE
    if isinstance(scope, str):
        try:
            scope = models.MoveScope(scope)
        except ValueError:
            scope = models.MoveScope.CLIENT_STAGE

    client = _resolve_client(source_task, source_client)

    if scope == models.MoveScope.TRIGGER_TASK:
        if source_task is None:
            return []
        if source_task.stage_id != from_id:
            return []
        return [source_task]

    query = db.query(models.Task).filter(models.Task.stage_id == from_id)
    if scope == models.MoveScope.CLIENT_STAGE:
        if client is not None:
            query = query.filter(models.Task.client_id == client.id)
        elif rule.condition_client_id:
            query = query.filter(models.Task.client_id == rule.condition_client_id)
        else:
            # без клиента нечего фильтровать — как all_stage
            pass
    # ALL_STAGE — без доп. фильтра
    return query.all()


def move_tasks_from_rule(
    db: Session,
    rule: models.AutomationRule,
    *,
    source_task: Optional[models.Task] = None,
    source_client: Optional[models.Client] = None,
) -> list[models.Task]:
    """Переместить задачи с move_from_stage на target_stage.

    Не запускает цепочку status_change-правил (чтобы избежать циклов).
    """
    from_id = rule.move_from_stage_id
    to_id = rule.target_stage_id
    if not from_id or not to_id or from_id == to_id:
        return []

    from_stage = get_stage(db, from_id)
    to_stage = get_stage(db, to_id)
    if from_stage is None or to_stage is None:
        return []

    tasks = _tasks_for_move(
        db,
        rule,
        source_task=source_task,
        source_client=source_client,
        from_id=from_id,
    )
    moved = []
    for task in tasks:
        old_key = from_stage.key
        task.stage_id = to_stage.id
        task.status = to_stage.key
        db.add(
            models.Comment(
                task_id=task.id,
                author_id=rule.creator_id,
                text="",
                is_status_change=True,
                from_status=old_key,
                to_status=to_stage.key,
            )
        )
        add_event(
            db,
            task.id,
            models.TimelineEventType.STATUS_CHANGED,
            "Стадия изменена автоматически",
            actor_id=rule.creator_id,
            detail=f"{from_stage.name} → {to_stage.name}",
            meta={
                "via": "automation",
                "rule_id": rule.id,
                "from_stage_id": from_stage.id,
                "to_stage_id": to_stage.id,
                "from_status": old_key,
                "to_status": to_stage.key,
            },
        )
        if task.client_id:
            add_client_event(
                db,
                task.client_id,
                models.ClientEventType.AUTOMATION,
                f"Задача перемещена: {task.title}",
                actor_id=rule.creator_id,
                detail=f"{from_stage.name} → {to_stage.name} · правило «{rule.name}»",
                meta={"rule_id": rule.id, "task_id": task.id},
            )
        moved.append(task)
    return moved


def execute_rule(
    db: Session,
    rule: models.AutomationRule,
    *,
    source_task: Optional[models.Task] = None,
    source_client: Optional[models.Client] = None,
    source_mail: Optional[models.MailMessage] = None,
) -> Optional[models.Task]:
    action = rule.action_type or models.AutomationAction.CREATE_TASK
    if isinstance(action, str):
        action = models.AutomationAction(action)

    if action == models.AutomationAction.SEND_EMAIL:
        send_email_from_rule(
            db,
            rule,
            source_task=source_task,
            source_client=source_client,
            source_mail=source_mail,
        )
        return None
    if action == models.AutomationAction.MOVE_TASKS:
        moved = move_tasks_from_rule(
            db, rule, source_task=source_task, source_client=source_client
        )
        return moved[0] if moved else None
    return create_task_from_rule(
        db,
        rule,
        source_task=source_task,
        source_client=source_client,
        source_mail=source_mail,
    )


def _wants_no_stage_task(rule: models.AutomationRule) -> bool:
    if getattr(rule, "condition_no_stage_task", False):
        return True
    # legacy trigger_type
    return rule.trigger_type == models.AutomationTrigger.CLIENT_NO_STAGE_TASK


def _client_has_task_on_stage(
    db: Session, client_id: int, stage_id: int
) -> bool:
    return (
        db.query(models.Task)
        .filter(
            models.Task.client_id == client_id,
            models.Task.stage_id == stage_id,
        )
        .first()
        is not None
    )


def _client_has_any_task(db: Session, client_id: int) -> bool:
    return (
        db.query(models.Task)
        .filter(models.Task.client_id == client_id)
        .first()
        is not None
    )


def client_passes_conditions(
    db: Session,
    rule: models.AutomationRule,
    client: Optional[models.Client],
) -> bool:
    """Проверить дополнительные условия правила для клиента."""
    if rule.condition_client_id is not None:
        if client is None or client.id != rule.condition_client_id:
            return False

    if getattr(rule, "condition_no_tasks", False):
        if client is None:
            return False
        if _client_has_any_task(db, client.id):
            return False

    if _wants_no_stage_task(rule):
        if not rule.condition_stage_id:
            return False
        if client is None:
            return False
        if _client_has_task_on_stage(db, client.id, rule.condition_stage_id):
            return False
    return True


def _clients_for_rule(db: Session, rule: models.AutomationRule) -> list[models.Client]:
    if rule.condition_client_id:
        return (
            db.query(models.Client)
            .filter(models.Client.id == rule.condition_client_id)
            .all()
        )
    return db.query(models.Client).all()


def _already_fired_since_activity(
    db: Session, rule_id: int, client_id: int, last_activity: datetime
) -> bool:
    fire = (
        db.query(models.AutomationFire)
        .filter(
            models.AutomationFire.rule_id == rule_id,
            models.AutomationFire.client_id == client_id,
            models.AutomationFire.fired_at >= last_activity,
        )
        .first()
    )
    return fire is not None


def _should_skip_client_fire(
    db: Session, rule: models.AutomationRule, client_id: int, now: datetime
) -> bool:
    """Антиспам: не повторять, пока жива связанная задача / чаще раза в сутки."""
    recent_fire = (
        db.query(models.AutomationFire)
        .filter(
            models.AutomationFire.rule_id == rule.id,
            models.AutomationFire.client_id == client_id,
        )
        .order_by(models.AutomationFire.fired_at.desc())
        .first()
    )
    if not recent_fire:
        return False
    if recent_fire.task_id:
        still = (
            db.query(models.Task).filter(models.Task.id == recent_fire.task_id).first()
        )
        if still:
            return True
        return False
    if recent_fire.fired_at and recent_fire.fired_at.date() == now.date():
        return True
    return False


def _fire_for_client(
    db: Session,
    rule: models.AutomationRule,
    client: models.Client,
    now: datetime,
    *,
    source_task: Optional[models.Task] = None,
    source_mail: Optional[models.MailMessage] = None,
) -> Optional[models.Task]:
    task = execute_rule(
        db,
        rule,
        source_task=source_task,
        source_client=client,
        source_mail=source_mail,
    )
    db.add(
        models.AutomationFire(
            rule_id=rule.id,
            client_id=client.id,
            task_id=task.id if task else None,
            fired_at=now,
        )
    )
    return task


def run_client_email_rules(
    db: Session,
    *,
    client: models.Client,
    source_mail: models.MailMessage,
    source_task: Optional[models.Task] = None,
) -> list[models.Task]:
    """Триггер: новое входящее письмо от клиента."""
    rules = (
        db.query(models.AutomationRule)
        .filter(
            models.AutomationRule.enabled.is_(True),
            models.AutomationRule.trigger_type
            == models.AutomationTrigger.CLIENT_EMAIL,
        )
        .all()
    )
    created: list[models.Task] = []
    now = datetime.utcnow()
    for rule in rules:
        if not client_passes_conditions(db, rule, client):
            continue
        task = _fire_for_client(
            db,
            rule,
            client,
            now,
            source_task=source_task,
            source_mail=source_mail,
        )
        if task is not None:
            created.append(task)
    return created


def run_status_change_rules(
    db: Session,
    source_task: models.Task,
    old_stage: Optional[models.Stage],
    new_stage: models.Stage,
) -> list[models.Task]:
    rules = (
        db.query(models.AutomationRule)
        .filter(
            models.AutomationRule.enabled.is_(True),
            models.AutomationRule.trigger_type == models.AutomationTrigger.STATUS_CHANGE,
            models.AutomationRule.watch_to_stage_id == new_stage.id,
        )
        .all()
    )
    created = []
    now = datetime.utcnow()
    for rule in rules:
        if rule.watch_from_stage_id is not None:
            if old_stage is None or rule.watch_from_stage_id != old_stage.id:
                continue
        client = source_task.client
        if not client_passes_conditions(db, rule, client):
            continue
        # Не вызываем _should_skip_client_fire: он блокирует правило, пока
        # существует ранее созданная задача — для смены стадии это ломает
        # повторные переходы (снова в «Готов сотрудничать» и т.п.).
        if client is not None:
            task = _fire_for_client(
                db, rule, client, now, source_task=source_task
            )
        else:
            if (
                _wants_no_stage_task(rule)
                or rule.condition_client_id
                or getattr(rule, "condition_no_tasks", False)
            ):
                continue
            task = execute_rule(db, rule, source_task=source_task)
        if task is not None:
            created.append(task)
    return created


def _should_run_schedule(rule: models.AutomationRule, now: datetime) -> bool:
    try:
        hour, minute = [int(x) for x in (rule.schedule_time or "09:00").split(":")]
    except ValueError:
        hour, minute = 9, 0

    if now.hour != hour or now.minute != minute:
        return False

    if rule.schedule_interval == models.ScheduleInterval.WEEKLY:
        weekday = rule.schedule_weekday if rule.schedule_weekday is not None else 0
        if now.weekday() != weekday:
            return False

    if rule.last_run_at and rule.last_run_at.date() == now.date():
        if (
            rule.last_run_at.hour == now.hour
            and rule.last_run_at.minute == now.minute
        ):
            return False
        if rule.schedule_interval == models.ScheduleInterval.DAILY:
            return False
        if rule.schedule_interval == models.ScheduleInterval.WEEKLY:
            return False

    return True


def run_due_schedule_rules(db: Session, now: Optional[datetime] = None) -> list[models.Task]:
    now = now or datetime.utcnow()
    rules = (
        db.query(models.AutomationRule)
        .filter(
            models.AutomationRule.enabled.is_(True),
            models.AutomationRule.trigger_type == models.AutomationTrigger.SCHEDULE,
        )
        .all()
    )
    created = []
    for rule in rules:
        if not _should_run_schedule(rule, now):
            continue

        # С условиями по клиенту — проверяем каждого клиента
        if (
            _wants_no_stage_task(rule)
            or rule.condition_client_id
            or getattr(rule, "condition_no_tasks", False)
        ):
            for client in _clients_for_rule(db, rule):
                if not client_passes_conditions(db, rule, client):
                    continue
                if _should_skip_client_fire(db, rule, client.id, now):
                    continue
                task = _fire_for_client(db, rule, client, now)
                if task is not None:
                    created.append(task)
        else:
            task = execute_rule(db, rule)
            if task is not None:
                created.append(task)
        rule.last_run_at = now
    return created


def run_client_inactive_rules(
    db: Session, now: Optional[datetime] = None
) -> list[models.Task]:
    now = now or datetime.utcnow()
    rules = (
        db.query(models.AutomationRule)
        .filter(
            models.AutomationRule.enabled.is_(True),
            models.AutomationRule.trigger_type
            == models.AutomationTrigger.CLIENT_INACTIVE,
        )
        .all()
    )
    if not rules:
        return []

    created = []
    for rule in rules:
        days = rule.inactivity_days or 30
        threshold = now - timedelta(days=days)
        for client in _clients_for_rule(db, rule):
            last_activity = client_last_activity_at(db, client)
            if last_activity > threshold:
                continue
            if not client_passes_conditions(db, rule, client):
                continue
            if _already_fired_since_activity(db, rule.id, client.id, last_activity):
                continue
            if _should_skip_client_fire(db, rule, client.id, now):
                continue
            task = _fire_for_client(db, rule, client, now)
            if task is not None:
                created.append(task)
        rule.last_run_at = now
    return created


def run_scheduled_jobs(db: Session, now: Optional[datetime] = None) -> list[models.Task]:
    now = now or datetime.utcnow()
    created = []
    created.extend(run_due_schedule_rules(db, now))
    created.extend(run_client_inactive_rules(db, now))
    db.commit()
    return created


# Как часто фоном забирать входящую почту (секунды)
INBOUND_MAIL_POLL_SECONDS = 30


async def _notify_inbound_mails(db: Session, mails: list) -> None:
    """Пушим в WebSocket, чтобы бейджи непрочитанного обновились без открытия задачи."""
    if not mails:
        return
    from sqlalchemy.orm import joinedload

    from .ws import manager

    notified_tasks: set[int] = set()
    for mail in mails:
        if mail.task_id and mail.task_id not in notified_tasks:
            task = (
                db.query(models.Task)
                .options(
                    joinedload(models.Task.assignees),
                    joinedload(models.Task.observers),
                )
                .filter(models.Task.id == mail.task_id)
                .first()
            )
            if task:
                await manager.notify_task_event(
                    db, task, "email_received", actor_id=None
                )
                notified_tasks.add(mail.task_id)
        elif not mail.task_id and mail.client_id:
            # письмо только к клиенту — уведомим админов
            admin_ids = [
                u.id
                for u in db.query(models.User).filter(models.User.is_admin.is_(True)).all()
            ]
            message = {
                "type": "email_received",
                "task_id": None,
                "client_id": mail.client_id,
            }
            for uid in admin_ids:
                await manager.send_to_user(uid, message)


async def automation_loop(stop_event: asyncio.Event):
    from . import email_service

    while not stop_event.is_set():
        try:
            db = SessionLocal()
            try:
                run_scheduled_jobs(db)
                try:
                    scheduled_cycle(db)
                except Exception:
                    db.rollback()
                try:
                    saved = email_service.fetch_inbound_emails(db)
                    await _notify_inbound_mails(db, saved)
                except Exception:
                    pass
            finally:
                db.close()
        except Exception:
            pass
        try:
            await asyncio.wait_for(
                stop_event.wait(), timeout=INBOUND_MAIL_POLL_SECONDS
            )
        except asyncio.TimeoutError:
            continue


def rule_to_dict(rule: models.AutomationRule) -> dict:
    action = rule.action_type or models.AutomationAction.CREATE_TASK
    if hasattr(action, "value"):
        action = action.value
    trigger = rule.trigger_type.value if rule.trigger_type else "schedule"
    no_stage = bool(getattr(rule, "condition_no_stage_task", False))
    # legacy: client_no_stage_task как триггер → отдаём как schedule + условие
    if trigger == models.AutomationTrigger.CLIENT_NO_STAGE_TASK.value:
        trigger = models.AutomationTrigger.SCHEDULE.value
        no_stage = True
    return {
        "id": rule.id,
        "name": rule.name,
        "enabled": rule.enabled,
        "trigger_type": trigger,
        "action_type": action,
        "schedule_interval": rule.schedule_interval.value if rule.schedule_interval else None,
        "schedule_time": rule.schedule_time,
        "schedule_weekday": rule.schedule_weekday,
        "last_run_at": rule.last_run_at,
        "watch_from_stage_id": rule.watch_from_stage_id,
        "watch_to_stage_id": rule.watch_to_stage_id,
        "watch_from_status": rule.watch_from_status,
        "watch_to_status": rule.watch_to_status,
        "inactivity_days": rule.inactivity_days,
        "condition_no_stage_task": no_stage,
        "condition_stage_id": rule.condition_stage_id,
        "condition_client_id": rule.condition_client_id,
        "condition_no_tasks": bool(getattr(rule, "condition_no_tasks", False)),
        "target_stage_id": rule.target_stage_id,
        "move_from_stage_id": rule.move_from_stage_id,
        "move_scope": (
            rule.move_scope.value
            if getattr(rule, "move_scope", None) and hasattr(rule.move_scope, "value")
            else (rule.move_scope or models.MoveScope.CLIENT_STAGE.value)
        ),
        "email_to_template": rule.email_to_template or "",
        "title_template": rule.title_template,
        "description_template": rule.description_template,
        "creator_id": rule.creator_id,
        "assignee_ids": _parse_ids(rule.assignee_ids_json),
        "observer_ids": _parse_ids(rule.observer_ids_json),
        "due_offset_days": rule.due_offset_days,
        "created_at": rule.created_at,
        "creator": rule.creator,
    }


def load_rules(db: Session) -> list[models.AutomationRule]:
    return (
        db.query(models.AutomationRule)
        .options(joinedload(models.AutomationRule.creator))
        .order_by(models.AutomationRule.id.desc())
        .all()
    )


# ---------------------------------------------------------------------------
# Phase 5: Native Event & Schedule WorkflowRule Engine (automation + agent)
# ---------------------------------------------------------------------------

AUTOMATION_EVENTS: tuple[str, ...] = (
    "order_received",
    "order_analyzed",
    "order_converted",
    "task_created",
    "stage_changed",
    "status_change",
    "task_completed",
    "task_inactive",
    "client_inactive",
    "company_inactive",
    "mail_received",
    "message_received",
    "schedule",
)

ACTION_TYPES: tuple[str, ...] = (
    "convert_order",
    "create_task",
    "move_tasks",
    "send_email",
)

MOVE_SCOPES: tuple[str, ...] = ("trigger_task", "client_stage", "all_stage")
SCHEDULE_INTERVALS: tuple[str, ...] = ("daily", "weekly")

TEMPLATE_KEYS: frozenset[str] = frozenset(
    {
        "task_title",
        "task_id",
        "task_description",
        "amount",
        "task_result",
        "order_title",
        "order_id",
        "order_url",
        "source_title",
        "source_id",
        "source_stage",
        "funnel_name",
        "client_name",
        "client_company",
        "client_id",
        "client_email",
        "client_phone",
        "notes",
        "mail_subject",
        "mail_from",
        "mail_body",
        "message_body",
        "date",
        "rule",
    }
)


def normalize_workflow_event(event: str) -> str:
    ev = (event or "").strip()
    if ev == "status_change":
        return "stage_changed"
    if ev == "company_inactive":
        return "client_inactive"
    return ev


def parse_workflow_data(rule: models.WorkflowRule) -> dict[str, Any]:
    try:
        parsed = json.loads(rule.data_json or "{}")
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}


def serialize_workflow_rule(rule: models.WorkflowRule) -> dict[str, Any]:
    data = {k: v for k, v in parse_workflow_data(rule).items() if not k.startswith("_")}
    return {
        "id": rule.id,
        "kind": rule.kind,
        **data,
        "last_run_at": rule.last_run_at,
        "created_at": rule.created_at,
    }


def _workflow_default_creator(db: Session, creator_id: Optional[int]) -> Optional[models.User]:
    if creator_id is not None:
        user = db.get(models.User, int(creator_id))
        if user is not None and user.active:
            return user
        return None
    return (
        db.query(models.User)
        .filter(models.User.is_admin.is_(True), models.User.active.is_(True))
        .order_by(models.User.id.asc())
        .first()
    )


def _extract_task_result(db: Session, task: Optional[models.Task], payload: dict[str, Any]) -> str:
    explicit = str(payload.get("task_result") or payload.get("result") or "").strip()
    if explicit:
        return explicit
    if task is None:
        return ""
    comment = (
        db.query(models.Comment)
        .filter(
            models.Comment.task_id == task.id,
            models.Comment.is_result.is_(True),
        )
        .order_by(models.Comment.id.desc())
        .first()
    )
    return (comment.text or "").strip() if comment else ""


def _workflow_render(template: str, values: dict[str, Any], *, single_line: bool = False) -> str:
    if not template:
        return ""
    try:
        return email_service.render_safe_template(
            template, values, allowed_fields=TEMPLATE_KEYS, single_line=single_line
        )
    except ValueError:
        return ""


def _workflow_values(
    db: Session,
    rule: models.WorkflowRule,
    data: dict[str, Any],
    payload: dict[str, Any],
) -> dict[str, Any]:
    task = db.get(models.Task, int(payload["task_id"])) if payload.get("task_id") else None
    order = db.get(models.Order, int(payload["order_id"])) if payload.get("order_id") else None
    if order is None and task is not None and task.order_id:
        order = db.get(models.Order, task.order_id)

    client_id = payload.get("client_id") or payload.get("company_id")
    if client_id is None and task is not None:
        client_id = task.client_id
    client = db.get(models.Client, int(client_id)) if client_id else None

    stage = None
    if payload.get("stage_id"):
        stage = db.get(models.Stage, int(payload["stage_id"]))
    elif task is not None and task.stage_id:
        stage = db.get(models.Stage, task.stage_id)

    funnel = db.get(models.Funnel, stage.funnel_id) if stage and stage.funnel_id else None
    task_result = _extract_task_result(db, task, payload)

    source_title = str(
        payload.get("title")
        or (task.title if task else "")
        or (order.title if order else "")
        or (payload.get("subject") or "")
    )
    source_id = (
        payload.get("task_id")
        or payload.get("order_id")
        or payload.get("source_id")
        or ""
    )

    return {
        "task_title": task.title if task else str(payload.get("task_title") or payload.get("title") or ""),
        "task_id": str(task.id) if task else str(payload.get("task_id") or ""),
        "task_description": (task.description or "") if task else "",
        "amount": str(task.amount) if task and task.amount is not None else str(payload.get("amount") or ""),
        "task_result": task_result,
        "order_title": order.title if order else str(payload.get("order_title") or ""),
        "order_id": str(order.id) if order else str(payload.get("order_id") or ""),
        "order_url": (order.url or "") if order else str(payload.get("order_url") or ""),
        "source_title": source_title,
        "source_id": str(source_id),
        "source_stage": stage.name if stage else str(payload.get("stage_name") or ""),
        "funnel_name": funnel.name if funnel else "",
        "client_name": client.name if client else str(payload.get("client_name") or ""),
        "client_company": (client.company or "") if client else "",
        "client_id": str(client.id) if client else "",
        "client_email": (client.email or "") if client else str(payload.get("client_email") or ""),
        "client_phone": (client.phone or "") if client else "",
        "notes": (client.notes or "") if client else "",
        "mail_subject": str(payload.get("subject") or payload.get("mail_subject") or ""),
        "mail_from": str(payload.get("from_addr") or payload.get("from_email") or ""),
        "mail_body": str(payload.get("body") or "")[:2000],
        "message_body": str(payload.get("body") or payload.get("message_body") or "")[:2000],
        "date": date.today().isoformat(),
        "rule": str(data.get("name") or ""),
    }


def _workflow_event_matches(
    data: dict[str, Any], event: str, payload: dict[str, Any]
) -> bool:
    if not data.get("enabled", True):
        return False
    rule_event = normalize_workflow_event(str(data.get("event") or ""))
    if rule_event != event:
        return False

    if event == "stage_changed":
        watch_to = data.get("watch_to_stage_id") or data.get("condition_stage_id")
        watch_from = data.get("watch_from_stage_id")
        if watch_to is not None and int(watch_to) != payload.get("stage_id"):
            return False
        if watch_from is not None and int(watch_from) != payload.get("from_stage_id"):
            return False
    elif not data.get("condition_no_stage_task"):
        stage_ids = [int(x) for x in (data.get("condition_stage_ids") or []) if x is not None]
        if stage_ids:
            if payload.get("stage_id") not in stage_ids:
                return False
        elif data.get("condition_stage_id") is not None:
            if int(data["condition_stage_id"]) != payload.get("stage_id"):
                return False

    cond_client = data.get("condition_client_id")
    if cond_client is None:
        cond_client = data.get("condition_company_id")
    if cond_client is not None:
        payload_client = payload.get("client_id") or payload.get("company_id")
        if payload_client is None or int(cond_client) != int(payload_client):
            return False

    return True


def _workflow_conditions_ok(
    db: Session, data: dict[str, Any], payload: dict[str, Any]
) -> bool:
    task = db.get(models.Task, int(payload["task_id"])) if payload.get("task_id") else None
    order = db.get(models.Order, int(payload["order_id"])) if payload.get("order_id") else None
    if order is None and task is not None and task.order_id:
        order = db.get(models.Order, task.order_id)

    client_id = payload.get("client_id") or payload.get("company_id")
    if client_id is None and task is not None:
        client_id = task.client_id
    cond_client = data.get("condition_client_id")
    if cond_client is None:
        cond_client = data.get("condition_company_id")
    if cond_client is not None:
        if client_id is None or int(client_id) != int(cond_client):
            return False

    if data.get("condition_source_id") is not None:
        source_id = payload.get("source_id")
        if source_id is None and order is not None:
            source_id = order.source_id
        if source_id is None or int(source_id) != int(data["condition_source_id"]):
            return False

    if data.get("minimum_score") is not None:
        score = payload.get("score")
        if score is None and order is not None and order.analysis_json:
            try:
                parsed = json.loads(order.analysis_json)
                if isinstance(parsed, dict):
                    score = parsed.get("score")
            except (TypeError, ValueError, json.JSONDecodeError):
                score = None
        if isinstance(score, bool) or not isinstance(score, (int, float)):
            return False
        if score < int(data["minimum_score"]):
            return False

    stage_id = payload.get("stage_id") or (task.stage_id if task else None)
    stage = db.get(models.Stage, int(stage_id)) if stage_id else None

    if data.get("condition_funnel_id") is not None:
        funnel_id = payload.get("funnel_id") or (stage.funnel_id if stage else None)
        if funnel_id is None or int(funnel_id) != int(data["condition_funnel_id"]):
            return False

    if data.get("active_task_only"):
        if task is None or stage is None or stage.is_final:
            return False

    if data.get("condition_task_rule_id") is not None:
        if task is None or task.automation_rule_id != int(data["condition_task_rule_id"]):
            return False

    if data.get("require_result"):
        if not _extract_task_result(db, task, payload):
            return False

    if data.get("condition_no_tasks"):
        if not client_id:
            return False
        if _client_has_any_task(db, int(client_id)):
            return False

    if data.get("condition_no_stage_task"):
        cond_stage_id = data.get("condition_stage_id")
        if not client_id or not cond_stage_id:
            return False
        if _client_has_task_on_stage(db, int(client_id), int(cond_stage_id)):
            return False

    return True


def _workflow_convert_order_action(
    db: Session,
    rule: models.WorkflowRule,
    data: dict[str, Any],
    payload: dict[str, Any],
    values: dict[str, Any],
) -> Optional[models.Task]:
    order_id = payload.get("order_id")
    if not order_id:
        return None
    order = db.get(models.Order, int(order_id))
    if order is None:
        return None
    actor = _workflow_default_creator(db, data.get("creator_id"))
    if actor is None:
        return None

    due_date = None
    if data.get("due_offset_days") is not None:
        due_date = date.today() + timedelta(days=int(data["due_offset_days"]))

    title_tpl = (data.get("title_template") or "").strip()
    desc_tpl = data.get("description_template") or ""
    title = _workflow_render(title_tpl, values).strip()[:500] if title_tpl else None
    description = _workflow_render(desc_tpl, values)[:50000] if desc_tpl else None

    from .order_ops import convert_order_to_task

    task, created = convert_order_to_task(
        db,
        order,
        actor,
        funnel_id=data.get("target_funnel_id"),
        stage_id=data.get("target_stage_id"),
        client_id=payload.get("client_id") or data.get("condition_client_id"),
        assignee_ids=[int(x) for x in (data.get("assignee_ids") or [])] or None,
        observer_ids=[int(x) for x in (data.get("observer_ids") or [])] or None,
        due_date=due_date,
        title=title,
        description=description,
        automation_rule_id=rule.id,
    )
    if created:
        emit(
            db,
            "task_created",
            {
                "task_id": task.id,
                "order_id": order.id,
                "client_id": task.client_id,
                "stage_id": task.stage_id,
                "funnel_id": task.stage.funnel_id if task.stage else None,
                "title": task.title,
                "event_key": f"task_created:{task.id}",
            },
        )
    return task


def _workflow_create_task_action(
    db: Session,
    rule: models.WorkflowRule,
    data: dict[str, Any],
    payload: dict[str, Any],
    values: dict[str, Any],
) -> Optional[models.Task]:
    stage_id = data.get("target_stage_id")
    if stage_id is not None:
        stage = get_stage(db, int(stage_id))
    else:
        stage = default_stage(db, funnel_id=data.get("target_funnel_id"))
    if stage is None or stage.is_final or stage.requires_result:
        return None

    actor = _workflow_default_creator(db, data.get("creator_id"))
    if actor is None:
        return None

    title_tpl = data.get("title_template") or data.get("name") or ""
    title = _workflow_render(title_tpl, values).strip()[:500] or str(data.get("name") or "Автозадача")
    description = _workflow_render(data.get("description_template") or "", values)[:20000]

    source_task = db.get(models.Task, int(payload["task_id"])) if payload.get("task_id") else None
    if data.get("assign_source_assignees") and source_task is not None:
        assignees = list(source_task.assignees)
    else:
        assignee_ids = [int(x) for x in (data.get("assignee_ids") or [])]
        assignees = (
            db.query(models.User).filter(models.User.id.in_(assignee_ids)).all()
            if assignee_ids
            else []
        )

    observer_ids = [int(x) for x in (data.get("observer_ids") or [])]
    observers = (
        db.query(models.User).filter(models.User.id.in_(observer_ids)).all()
        if observer_ids
        else []
    )

    due_date = None
    if data.get("due_offset_days") is not None:
        due_date = date.today() + timedelta(days=int(data["due_offset_days"]))

    client_id = payload.get("client_id") or payload.get("company_id")
    if client_id is None and source_task is not None:
        client_id = source_task.client_id
    if client_id is None:
        client_id = data.get("condition_client_id") or data.get("condition_company_id")

    task = models.Task(
        title=title,
        description=description,
        due_date=due_date,
        creator_id=actor.id,
        client_id=int(client_id) if client_id is not None else None,
        stage_id=stage.id,
        status=stage.key,
        automation_rule_id=rule.id,
        version=1,
        assignees=assignees,
        observers=observers,
    )
    db.add(task)
    db.flush()

    rule_name = str(data.get("name") or f"WorkflowRule #{rule.id}")
    add_event(
        db,
        task.id,
        models.TimelineEventType.AUTOMATION,
        "Задача создана автоматически",
        actor_id=actor.id,
        detail=f"Правило «{rule_name}»",
        meta={"workflow_rule_id": rule.id, "source_task_id": source_task.id if source_task else None},
        mirror_to_client=False,
    )
    add_event(
        db,
        task.id,
        models.TimelineEventType.CREATED,
        "Задача создана",
        actor_id=actor.id,
        detail=title,
        meta={"via": "workflow", "workflow_rule_id": rule.id},
        mirror_to_client=bool(client_id),
    )
    if client_id is not None:
        add_client_event(
            db,
            int(client_id),
            models.ClientEventType.AUTOMATION,
            f"Автозадача: {title}",
            actor_id=actor.id,
            detail=f"Правило «{rule_name}»",
            meta={"workflow_rule_id": rule.id, "task_id": task.id},
        )

    emit(
        db,
        "task_created",
        {
            "task_id": task.id,
            "client_id": task.client_id,
            "stage_id": task.stage_id,
            "funnel_id": stage.funnel_id,
            "title": task.title,
            "event_key": f"task_created:{task.id}",
        },
    )
    return task


def _workflow_move_tasks_action(
    db: Session,
    rule: models.WorkflowRule,
    data: dict[str, Any],
    payload: dict[str, Any],
) -> list[models.Task]:
    to_id = data.get("target_stage_id")
    if not to_id:
        return []
    to_stage = get_stage(db, int(to_id))
    if to_stage is None:
        return []

    from_ids = [int(x) for x in (data.get("move_from_stage_ids") or []) if x is not None]
    if data.get("move_from_stage_id") is not None and int(data["move_from_stage_id"]) not in from_ids:
        from_ids.append(int(data["move_from_stage_id"]))
    from_ids = [sid for sid in from_ids if sid != to_stage.id]

    actor = _workflow_default_creator(db, data.get("creator_id"))
    if actor is None:
        return []

    scope = str(data.get("move_scope") or "client_stage")
    query = db.query(models.Task)
    if from_ids:
        query = query.filter(models.Task.stage_id.in_(from_ids))
    else:
        query = query.filter(models.Task.stage_id != to_stage.id)

    if scope == "trigger_task":
        task_id = payload.get("task_id")
        if not task_id:
            return []
        query = query.filter(models.Task.id == int(task_id))
    elif scope == "client_stage":
        client_id = payload.get("client_id") or payload.get("company_id")
        if client_id is None and payload.get("task_id"):
            src = db.get(models.Task, int(payload["task_id"]))
            client_id = src.client_id if src else None
        if client_id is None:
            client_id = data.get("condition_client_id") or data.get("condition_company_id")
        if client_id is None:
            return []
        query = query.filter(models.Task.client_id == int(client_id))
    # all_stage -> no extra filter

    moved: list[models.Task] = []
    rule_name = str(data.get("name") or f"WorkflowRule #{rule.id}")
    for task in query.all():
        if task.stage_id == to_stage.id:
            continue
        old_stage = db.get(models.Stage, task.stage_id) if task.stage_id else None
        old_key = old_stage.key if old_stage else (task.status or "")
        old_name = old_stage.name if old_stage else old_key

        task.stage_id = to_stage.id
        task.status = to_stage.key
        task.version = (task.version or 1) + 1
        task.updated_at = utc_now()

        db.add(
            models.Comment(
                task_id=task.id,
                author_id=actor.id,
                text="",
                is_status_change=True,
                from_status=old_key,
                to_status=to_stage.key,
            )
        )
        add_event(
            db,
            task.id,
            models.TimelineEventType.STATUS_CHANGED,
            "Стадия изменена автоматически",
            actor_id=actor.id,
            detail=f"{old_name} → {to_stage.name}",
            meta={
                "via": "workflow",
                "workflow_rule_id": rule.id,
                "from_stage_id": old_stage.id if old_stage else None,
                "to_stage_id": to_stage.id,
                "from_status": old_key,
                "to_status": to_stage.key,
            },
        )
        if task.client_id:
            add_client_event(
                db,
                task.client_id,
                models.ClientEventType.AUTOMATION,
                f"Задача перемещена: {task.title}",
                actor_id=actor.id,
                detail=f"{old_name} → {to_stage.name} · правило «{rule_name}»",
                meta={"workflow_rule_id": rule.id, "task_id": task.id},
            )
        moved.append(task)
        db.flush()

        stage_payload = {
            "task_id": task.id,
            "client_id": task.client_id,
            "stage_id": to_stage.id,
            "from_stage_id": old_stage.id if old_stage else None,
            "funnel_id": to_stage.funnel_id,
            "stage_name": to_stage.name,
            "title": task.title,
            "event_key": f"stage_changed:{task.id}:{task.version}",
        }
        emit(db, "stage_changed", stage_payload)
        if to_stage.is_final:
            emit(
                db,
                "task_completed",
                {
                    **stage_payload,
                    "task_result": _extract_task_result(db, task, {}),
                    "event_key": f"task_completed:{task.id}:{task.version}",
                },
            )
    return moved


def _workflow_send_email_action(
    db: Session,
    rule: models.WorkflowRule,
    data: dict[str, Any],
    payload: dict[str, Any],
    values: dict[str, Any],
) -> bool:
    to_raw = _workflow_render(
        data.get("email_to_template") or "{client_email}", values, single_line=True
    ).strip()
    subject = (
        _workflow_render(data.get("title_template") or data.get("name") or "", values, single_line=True).strip()
        or str(data.get("name") or "Уведомление CRM")
    )
    body = _workflow_render(data.get("description_template") or "", values)
    to_emails = [addr.strip() for addr in to_raw.replace(";", ",").split(",") if addr.strip()]
    if not to_emails:
        return False

    settings = email_service.get_settings(db)
    if settings is None or not email_service.is_configured(settings):
        return False

    try:
        message_id = email_service.send_email(
            settings,
            to_emails=to_emails,
            subject=subject,
            body=body,
        )
    except Exception:
        return False

    task = db.get(models.Task, int(payload["task_id"])) if payload.get("task_id") else None
    client_id = payload.get("client_id") or payload.get("company_id")
    if client_id is None and task is not None:
        client_id = task.client_id
    actor = _workflow_default_creator(db, data.get("creator_id"))
    email_service.store_outbound_mail(
        db,
        to_emails=to_emails,
        cc_emails=[],
        subject=subject,
        body=body,
        message_id=message_id,
        actor_id=actor.id if actor else None,
        task=task,
        client_id=int(client_id) if client_id is not None else None,
    )
    return True


def _execute_workflow_rule(
    db: Session,
    rule: models.WorkflowRule,
    event: str,
    payload: dict[str, Any],
) -> None:
    data = parse_workflow_data(rule)
    if not _workflow_conditions_ok(db, data, payload):
        return

    event_key = payload.get("event_key")
    if event_key:
        full_key = f"{event}:{event_key}"[:255]
        try:
            with db.begin_nested():
                db.add(models.RuleExecution(rule_id=rule.id, event_key=full_key))
                db.flush()
        except IntegrityError:
            return

    if rule.kind == "agent":
        job_payload = {**payload, "prompt": data.get("prompt", "")}
        db.add(
            models.AgentJob(
                rule_id=rule.id,
                event=event,
                payload_json=json.dumps(job_payload, ensure_ascii=False, default=str),
                status="pending",
            )
        )
        rule.last_run_at = utc_now()
        db.flush()
        return

    values = _workflow_values(db, rule, data, payload)
    action = str(data.get("action_type") or "create_task")
    if action == "convert_order":
        _workflow_convert_order_action(db, rule, data, payload, values)
    elif action == "move_tasks":
        _workflow_move_tasks_action(db, rule, data, payload)
    elif action == "send_email":
        _workflow_send_email_action(db, rule, data, payload, values)
    else:
        _workflow_create_task_action(db, rule, data, payload, values)
    rule.last_run_at = utc_now()
    db.flush()


def emit(
    db: Session,
    event: str,
    payload: dict[str, Any],
    *,
    event_key: Optional[str] = None,
) -> None:
    """Emit a CRM workflow event to all matching WorkflowRule rows (automation + agent)."""
    norm_event = normalize_workflow_event(event)
    eff_payload = dict(payload or {})
    if event_key is not None and not eff_payload.get("event_key"):
        eff_payload["event_key"] = event_key

    depth = int(db.info.get("automation_depth", 0))
    if depth >= 10:
        return

    active: set[int] = db.info.setdefault("active_automation_rules", set())
    rules = list(
        db.scalars(select(models.WorkflowRule).order_by(models.WorkflowRule.id.asc()))
    )
    db.info["automation_depth"] = depth + 1
    try:
        for rule in rules:
            if rule.id in active:
                continue
            data = parse_workflow_data(rule)
            if not _workflow_event_matches(data, norm_event, eff_payload):
                continue
            active.add(rule.id)
            try:
                _execute_workflow_rule(db, rule, norm_event, eff_payload)
            finally:
                active.discard(rule.id)
    finally:
        db.info["automation_depth"] = depth


def _workflow_schedule_due(
    rule: models.WorkflowRule, data: dict[str, Any], now: datetime
) -> bool:
    interval = data.get("schedule_interval")
    if rule.kind == "automation" and interval in SCHEDULE_INTERVALS:
        hhmm = str(data.get("schedule_time") or "09:00")
        if f"{now.hour:02d}:{now.minute:02d}" != hhmm:
            return False
        if interval == "weekly" and now.weekday() != int(data.get("schedule_weekday") or 0):
            return False
        marker = now.date().isoformat()
        return data.get("_schedule_marker") != marker

    minutes = max(1, int(data.get("interval_minutes") or 60))
    if rule.last_run_at is None:
        return True
    return now - rule.last_run_at >= timedelta(minutes=minutes)


def scheduled_cycle(db: Session, now: Optional[datetime] = None) -> int:
    """Evaluate schedule, task_inactive, and client_inactive WorkflowRules."""
    now = now or utc_now()
    query = lock_for_update(
        select(models.WorkflowRule).order_by(models.WorkflowRule.id.asc()),
        db,
        skip_locked=True,
    )
    rules = list(db.scalars(query))
    fired = 0

    for rule in rules:
        data = parse_workflow_data(rule)
        if not data.get("enabled", True):
            continue
        ev = normalize_workflow_event(str(data.get("event") or ""))

        if ev == "task_inactive":
            days = max(1, int(data.get("inactivity_days") or 7))
            threshold = now - timedelta(days=days)
            tasks = list(
                db.scalars(
                    select(models.Task)
                    .join(models.Stage, models.Task.stage_id == models.Stage.id)
                    .where(models.Stage.is_final.is_(False))
                )
            )
            for task in tasks:
                last_upd = task.updated_at or task.created_at or now
                if last_upd > threshold:
                    continue
                payload = {
                    "task_id": task.id,
                    "client_id": task.client_id,
                    "stage_id": task.stage_id,
                    "funnel_id": task.stage.funnel_id if task.stage else None,
                    "title": task.title,
                    "event_key": f"task_inactive:{task.id}:{last_upd.isoformat()}",
                }
                if _workflow_event_matches(data, "task_inactive", payload):
                    _execute_workflow_rule(db, rule, "task_inactive", payload)
                    fired += 1
            continue

        if ev == "client_inactive":
            days = max(1, int(data.get("inactivity_days") or 7))
            threshold = now - timedelta(days=days)
            clients = list(db.scalars(select(models.Client)))
            for client in clients:
                last_act = client_last_activity_at(db, client)
                if last_act > threshold:
                    continue
                payload = {
                    "client_id": client.id,
                    "client_name": client.name,
                    "title": client.name,
                    "event_key": f"client_inactive:{client.id}:{last_act.isoformat()}",
                }
                if _workflow_event_matches(data, "client_inactive", payload):
                    _execute_workflow_rule(db, rule, "client_inactive", payload)
                    fired += 1
            continue

        if ev == "schedule":
            if _workflow_schedule_due(rule, data, now):
                _execute_workflow_rule(
                    db,
                    rule,
                    "schedule",
                    {"event_key": f"schedule:{rule.id}:{now.strftime('%Y-%m-%dT%H:%M')}"},
                )
                if rule.kind == "automation" and data.get("schedule_interval") in SCHEDULE_INTERVALS:
                    data["_schedule_marker"] = now.date().isoformat()
                    rule.data_json = json.dumps(data, ensure_ascii=False)
                fired += 1

    db.commit()
    return fired
