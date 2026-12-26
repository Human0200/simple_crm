"""Workflow automations, mail integration, and external agent management router."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from .. import email_service, models
from ..auth import (
    generate_agent_token,
    get_current_admin,
    get_current_user,
    hash_api_token,
    normalize_utc_naive,
    parse_api_token_scopes,
)
from ..automation import (
    ACTION_TYPES,
    AUTOMATION_EVENTS,
    MOVE_SCOPES,
    SCHEDULE_INTERVALS,
    TEMPLATE_KEYS,
    normalize_workflow_event,
    parse_workflow_data,
    serialize_workflow_rule,
)
from ..database import get_db, utc_now
from ..permissions import can_see_client
from .tasks import _can_view, _task_query

router = APIRouter(prefix="/api/integrations", tags=["integrations"])


# ---------------------------------------------------------------------------
# Workflow Automations & Agent Triggers
# ---------------------------------------------------------------------------


class WorkflowRuleIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    event: str = Field(min_length=1, max_length=60)
    workflow_key: Optional[str] = Field(default=None, max_length=100)
    enabled: bool = True

    # Conditions
    condition_source_id: Optional[int] = None
    minimum_score: Optional[int] = Field(default=None, ge=0, le=100)
    condition_funnel_id: Optional[int] = None
    condition_stage_id: Optional[int] = None
    condition_stage_ids: list[int] = Field(default_factory=list, max_length=100)
    watch_from_stage_id: Optional[int] = None
    watch_to_stage_id: Optional[int] = None
    active_task_only: bool = False
    condition_task_rule_id: Optional[int] = Field(default=None, ge=1)
    require_result: bool = False
    condition_client_id: Optional[int] = None
    condition_company_id: Optional[int] = None
    condition_no_tasks: bool = False
    condition_no_stage_task: bool = False

    # Action
    action_type: Literal["convert_order", "create_task", "move_tasks", "send_email"] = "create_task"
    target_funnel_id: Optional[int] = None
    target_stage_id: Optional[int] = None
    move_from_stage_id: Optional[int] = None
    move_from_stage_ids: list[int] = Field(default_factory=list, max_length=100)
    move_scope: Literal["trigger_task", "client_stage", "all_stage"] = "client_stage"
    email_to_template: str = Field(default="", max_length=1000)
    title_template: str = Field(default="", max_length=500)
    description_template: str = Field(default="", max_length=20000)
    assign_source_assignees: bool = False
    creator_id: Optional[int] = None
    assignee_ids: list[int] = Field(default_factory=list, max_length=100)
    observer_ids: list[int] = Field(default_factory=list, max_length=100)
    due_offset_days: Optional[int] = Field(default=None, ge=0, le=3650)

    # Schedule / Inactivity / Agent
    schedule_interval: Optional[Literal["daily", "weekly"]] = None
    schedule_time: str = Field(default="09:00", pattern=r"^\d{2}:\d{2}$")
    schedule_weekday: int = Field(default=0, ge=0, le=6)
    interval_minutes: int = Field(default=60, ge=1, le=525600)
    inactivity_days: int = Field(default=7, ge=1, le=3650)
    prompt: str = Field(default="", max_length=20000)

    @field_validator("name")
    @classmethod
    def _strip_name(cls, v: str) -> str:
        s = (v or "").strip()
        if not s:
            raise ValueError("Укажите название правила")
        return s


def _validate_workflow_templates(*templates: str) -> None:
    for tpl in templates:
        if not tpl:
            continue
        try:
            email_service.validate_safe_template(tpl, allowed_fields=TEMPLATE_KEYS)
        except ValueError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from None


def _find_by_workflow_key(
    db: Session, kind: str, workflow_key: str
) -> Optional[models.WorkflowRule]:
    for row in db.scalars(
        select(models.WorkflowRule).where(models.WorkflowRule.kind == kind)
    ):
        data = parse_workflow_data(row)
        if data.get("workflow_key") == workflow_key:
            return row
    return None


def _save_workflow_rule(
    db: Session,
    kind: Literal["automation", "agent"],
    data: WorkflowRuleIn,
    rule_id: Optional[int] = None,
) -> dict[str, Any]:
    if data.event not in AUTOMATION_EVENTS:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"Неподдерживаемое событие: {data.event}",
        )
    norm_event = normalize_workflow_event(data.event)

    if rule_id is not None:
        row = db.get(models.WorkflowRule, rule_id)
        if row is None or row.kind != kind:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Правило не найдено")
    elif data.workflow_key:
        existing = _find_by_workflow_key(db, kind, data.workflow_key)
        row = existing if existing is not None else models.WorkflowRule(kind=kind)
    else:
        row = models.WorkflowRule(kind=kind)

    action = data.action_type if kind == "automation" else "create_task"
    if action not in ACTION_TYPES:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Неподдерживаемое действие")

    # Normalize aliases
    cond_client_id = (
        data.condition_client_id
        if data.condition_client_id is not None
        else data.condition_company_id
    )
    from_stage_ids = [int(v) for v in (data.move_from_stage_ids or []) if v is not None]
    if data.move_from_stage_id is not None and int(data.move_from_stage_id) not in from_stage_ids:
        from_stage_ids.append(int(data.move_from_stage_id))

    cond_stage_ids = [int(v) for v in (data.condition_stage_ids or []) if v is not None]
    if data.condition_stage_id is not None and int(data.condition_stage_id) not in cond_stage_ids and not data.condition_no_stage_task:
        # keep condition_stage_id separate unless condition_stage_ids was used
        pass

    if kind == "automation":
        if action == "create_task" and not data.title_template.strip():
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                "Укажите название создаваемой задачи (title_template)",
            )
        if action == "send_email" and (
            not data.title_template.strip() or not data.email_to_template.strip()
        ):
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                "Укажите тему и получателя письма",
            )
        if action == "move_tasks" and not data.target_stage_id:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                "Укажите целевую стадию (target_stage_id)",
            )
        if action == "convert_order" and norm_event not in ("order_received", "order_analyzed"):
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                "Конвертация заявки доступна только по событиям order_received / order_analyzed",
            )
        if norm_event == "stage_changed" and not (
            data.watch_to_stage_id or data.condition_stage_id
        ):
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                "Укажите стадию перехода (watch_to_stage_id)",
            )
        if data.condition_no_stage_task and not data.condition_stage_id:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                "Укажите стадию для условия «нет задачи на стадии»",
            )

    # Validate foreign references
    if data.condition_source_id is not None:
        if db.get(models.Source, data.condition_source_id) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Источник не найден")
    if cond_client_id is not None:
        if db.get(models.Client, cond_client_id) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Клиент не найден")
    for fid in (data.condition_funnel_id, data.target_funnel_id):
        if fid is not None and db.get(models.Funnel, fid) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Воронка не найдена")

    stage_ids_to_check = {
        data.condition_stage_id,
        data.target_stage_id,
        data.watch_from_stage_id,
        data.watch_to_stage_id,
        *from_stage_ids,
        *cond_stage_ids,
    }
    for sid in stage_ids_to_check:
        if sid is not None and db.get(models.Stage, sid) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"Стадия #{sid} не найдена")

    if kind == "automation" and action == "create_task" and data.target_stage_id is not None:
        target_stage = db.get(models.Stage, data.target_stage_id)
        if target_stage is not None and (target_stage.is_final or target_stage.requires_result):
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                "Автоматическая задача не может создаваться в финальной стадии или стадии с обязательным результатом",
            )

    if data.condition_task_rule_id is not None:
        ref_rule = db.get(models.WorkflowRule, data.condition_task_rule_id)
        if ref_rule is None or ref_rule.kind != "automation":
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                "Указанное правило-источник задачи не найдено",
            )

    for uid in [data.creator_id, *data.assignee_ids, *data.observer_ids]:
        if uid is not None and db.get(models.User, uid) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"Пользователь #{uid} не найден")

    _validate_workflow_templates(
        data.title_template,
        data.description_template,
        data.email_to_template,
        data.prompt,
    )

    previous = parse_workflow_data(row) if row.id else {}
    payload = data.model_dump()
    payload["event"] = norm_event
    payload["condition_client_id"] = cond_client_id
    payload["condition_company_id"] = cond_client_id
    payload["move_from_stage_ids"] = from_stage_ids
    payload["move_from_stage_id"] = from_stage_ids[0] if len(from_stage_ids) == 1 else data.move_from_stage_id

    if kind == "agent":
        payload["action_type"] = "create_task"
        payload["schedule_interval"] = None
    elif kind == "automation" and norm_event == "schedule" and not payload.get("schedule_interval"):
        payload["schedule_interval"] = "daily"

    if "_schedule_marker" in previous:
        payload["_schedule_marker"] = previous["_schedule_marker"]

    row.data_json = json.dumps(payload, ensure_ascii=False)
    db.add(row)
    db.commit()
    db.refresh(row)
    return serialize_workflow_rule(row)


def _delete_workflow_rule(
    db: Session, kind: Literal["automation", "agent"], rule_id: int
) -> None:
    row = db.get(models.WorkflowRule, rule_id)
    if row is None or row.kind != kind:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Правило не найдено")
    db.query(models.RuleExecution).filter(
        models.RuleExecution.rule_id == row.id
    ).delete(synchronize_session=False)
    db.query(models.AgentJob).filter(
        models.AgentJob.rule_id == row.id
    ).update({models.AgentJob.rule_id: None}, synchronize_session=False)
    db.delete(row)
    db.commit()


@router.get("/automations")
def list_workflow_automations(
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    rows = db.scalars(
        select(models.WorkflowRule)
        .where(models.WorkflowRule.kind == "automation")
        .order_by(models.WorkflowRule.id.desc())
    ).all()
    return [serialize_workflow_rule(r) for r in rows]


@router.post("/automations")
def create_workflow_automation(
    payload: WorkflowRuleIn,
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    return _save_workflow_rule(db, "automation", payload)


@router.patch("/automations/{rule_id}")
def update_workflow_automation(
    rule_id: int,
    payload: WorkflowRuleIn,
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    return _save_workflow_rule(db, "automation", payload, rule_id=rule_id)


@router.delete("/automations/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_workflow_automation(
    rule_id: int,
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    _delete_workflow_rule(db, "automation", rule_id)


# ---------------------------------------------------------------------------
# Mail Integration (shared EmailSettings, MailMessage, MessageTemplate)
# ---------------------------------------------------------------------------


class MailSettingsIn(BaseModel):
    smtp_host: str = ""
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_user: str = ""
    smtp_password: Optional[str] = None
    from_email: str = ""
    from_name: str = "Simple CRM"
    use_tls: bool = True
    use_ssl: bool = False
    imap_host: str = ""
    imap_port: int = Field(default=993, ge=1, le=65535)
    imap_user: str = ""
    imap_password: Optional[str] = None
    imap_use_ssl: bool = True
    imap_folder: str = "INBOX"


class MailSendIn(BaseModel):
    to_email: Optional[str] = Field(default=None, max_length=500)
    to_emails: list[str] = Field(default_factory=list, max_length=50)
    cc_emails: list[str] = Field(default_factory=list, max_length=50)
    subject: str = Field(min_length=1, max_length=1000)
    body: str = Field(min_length=1, max_length=100000)
    task_id: Optional[int] = None
    client_id: Optional[int] = None

    @field_validator("subject")
    @classmethod
    def _single_line_subject(cls, v: str) -> str:
        if "\r" in v or "\n" in v:
            raise ValueError("Тема письма должна занимать одну строку")
        return v.strip()


class MailTemplateIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    subject_template: str = Field(default="", max_length=1000)
    body_template: str = Field(default="", max_length=100000)

    @field_validator("name")
    @classmethod
    def _nonempty_name(cls, v: str) -> str:
        s = (v or "").strip()
        if not s:
            raise ValueError("Укажите название шаблона")
        return s

    @field_validator("subject_template")
    @classmethod
    def _validate_subject(cls, v: str) -> str:
        return email_service.validate_safe_template(v, single_line=True)

    @field_validator("body_template")
    @classmethod
    def _validate_body(cls, v: str) -> str:
        return email_service.validate_safe_template(v, single_line=False)


class MailTemplateRenderIn(BaseModel):
    task_id: Optional[int] = None
    client_id: Optional[int] = None
    order_id: Optional[int] = None
    values: dict[str, str] = Field(default_factory=dict, max_length=30)

    @field_validator("values")
    @classmethod
    def _validate_values(cls, v: dict[str, str]) -> dict[str, str]:
        for key, val in v.items():
            if key not in email_service.MAIL_TEMPLATE_FIELDS:
                raise ValueError(f"Неизвестная переменная: {key}")
            if len(str(val)) > 5000:
                raise ValueError(f"Значение переменной {key} слишком длинное")
        return v


def _mail_settings_out(settings: models.EmailSettings) -> dict[str, Any]:
    return {
        "smtp_host": settings.smtp_host or "",
        "smtp_port": settings.smtp_port or 587,
        "smtp_user": settings.smtp_user or "",
        "smtp_password": "",
        "from_email": settings.from_email or "",
        "from_name": settings.from_name or "Simple CRM",
        "use_tls": bool(settings.use_tls),
        "use_ssl": bool(settings.use_ssl),
        "imap_host": settings.imap_host or "",
        "imap_port": settings.imap_port or 993,
        "imap_user": settings.imap_user or "",
        "imap_password": "",
        "imap_use_ssl": bool(settings.imap_use_ssl),
        "imap_folder": settings.imap_folder or "INBOX",
        "configured": email_service.is_configured(settings),
        "imap_configured": email_service.is_imap_configured(settings),
        "has_password": bool(settings.smtp_password),
        "has_imap_password": bool(settings.imap_password),
        "smtp_password_configured": bool(settings.smtp_password),
        "imap_password_configured": bool(settings.imap_password),
    }


def _template_out(row: models.MessageTemplate) -> dict[str, Any]:
    return {
        "id": row.id,
        "name": row.name,
        "subject_template": row.subject_template or "",
        "body_template": row.body_template or "",
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


@router.get("/mail/settings")
def get_mail_settings(
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    return _mail_settings_out(email_service.get_or_create_settings(db))


@router.put("/mail/settings")
def save_mail_settings(
    payload: MailSettingsIn,
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    settings = email_service.get_or_create_settings(db)
    settings.smtp_host = (payload.smtp_host or "").strip()
    settings.smtp_port = payload.smtp_port
    settings.smtp_user = (payload.smtp_user or "").strip()
    if payload.smtp_password is not None and payload.smtp_password != "":
        settings.smtp_password = payload.smtp_password
    settings.from_email = (payload.from_email or "").strip()
    settings.from_name = (payload.from_name or "").strip() or "Simple CRM"
    settings.use_tls = payload.use_tls
    settings.use_ssl = payload.use_ssl
    settings.imap_host = (payload.imap_host or "").strip()
    settings.imap_port = payload.imap_port
    settings.imap_user = (payload.imap_user or "").strip()
    if payload.imap_password is not None and payload.imap_password != "":
        settings.imap_password = payload.imap_password
    settings.imap_use_ssl = payload.imap_use_ssl
    settings.imap_folder = (payload.imap_folder or "INBOX").strip() or "INBOX"
    db.commit()
    db.refresh(settings)
    return _mail_settings_out(settings)


@router.post("/mail/test")
def test_mail_integration(
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    """Non-sending probe of SMTP (noop) and IMAP (select readonly)."""
    settings = email_service.get_or_create_settings(db)
    result = email_service.test_mail_connection(settings)
    if not result["smtp"]["configured"] and not result["imap"]["configured"]:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Укажите SMTP или IMAP и сохраните подключение",
        )
    return result


@router.post("/mail/sync")
def sync_mail_integration(
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    settings = email_service.get_or_create_settings(db)
    if not email_service.is_imap_configured(settings):
        raise HTTPException(status.HTTP_409_CONFLICT, "Настройте IMAP")
    saved = email_service.fetch_inbound_emails(db)
    return {"imported": len(saved), "ids": [m.id for m in saved]}


def _serialize_mail_message(m: models.MailMessage) -> dict[str, Any]:
    data = email_service.mail_to_dict(m)
    actor = data.pop("actor", None)
    data["actor_name"] = actor.full_name if actor else None
    return data


def list_mail_messages_common(
    db: Session,
    actor: models.User,
    *,
    limit: int = 100,
    client_id: Optional[int] = None,
    task_id: Optional[int] = None,
) -> list[dict[str, Any]]:
    if task_id is not None:
        task = _task_query(db).filter(models.Task.id == task_id).first()
        if task is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Задача не найдена")
        if not _can_view(task, actor):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Нет доступа к задаче")

    if client_id is not None:
        client = db.get(models.Client, client_id)
        if client is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Клиент не найден")
        if not can_see_client(db, actor, client):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Нет доступа к клиенту")

    query = db.query(models.MailMessage).options(joinedload(models.MailMessage.actor))
    if client_id is not None:
        query = query.filter(models.MailMessage.client_id == client_id)
    if task_id is not None:
        query = query.filter(models.MailMessage.task_id == task_id)

    if actor.is_admin:
        rows = query.order_by(models.MailMessage.id.desc()).limit(limit).all()
        return [_serialize_mail_message(m) for m in rows]

    # Non-admin: filter by task/client visibility and exclude unlinked messages
    all_rows = query.order_by(models.MailMessage.id.desc()).all()
    task_cache: dict[int, bool] = {}
    client_cache: dict[int, bool] = {}
    visible: list[dict[str, Any]] = []
    for m in all_rows:
        if m.task_id is not None:
            can_see_t = task_cache.get(m.task_id)
            if can_see_t is None:
                t = _task_query(db).filter(models.Task.id == m.task_id).first()
                can_see_t = t is not None and _can_view(t, actor)
                task_cache[m.task_id] = can_see_t
            if not can_see_t:
                continue
        elif m.client_id is not None:
            can_see_c = client_cache.get(m.client_id)
            if can_see_c is None:
                c = db.get(models.Client, m.client_id)
                can_see_c = c is not None and can_see_client(db, actor, c)
                client_cache[m.client_id] = can_see_c
            if not can_see_c:
                continue
        else:
            continue
        visible.append(_serialize_mail_message(m))
        if len(visible) >= limit:
            break
    return visible


@router.get("/mail/messages")
def list_mail_messages(
    limit: int = Query(default=100, ge=1, le=200),
    client_id: Optional[int] = None,
    task_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    return list_mail_messages_common(
        db, current_user, limit=limit, client_id=client_id, task_id=task_id
    )


def send_mail_common(
    db: Session,
    payload: MailSendIn,
    actor: models.User,
) -> dict[str, Any]:
    recipients = [e.strip() for e in payload.to_emails if e and e.strip()]
    if payload.to_email and payload.to_email.strip():
        if payload.to_email.strip() not in recipients:
            recipients.insert(0, payload.to_email.strip())
    if not recipients:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "Укажите хотя бы одного получателя"
        )

    task = None
    if payload.task_id is not None:
        task = _task_query(db).filter(models.Task.id == payload.task_id).first()
        if task is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Задача не найдена")
        if not _can_view(task, actor):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Нет доступа к задаче")

    client_id = payload.client_id
    if client_id is not None:
        client = db.get(models.Client, client_id)
        if client is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Клиент не найден")
        if not can_see_client(db, actor, client):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Нет доступа к клиенту")

    settings = email_service.get_settings(db)
    if settings is None or not email_service.is_configured(settings):
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Настройте SMTP и адрес отправителя"
        )

    try:
        message_id = email_service.send_email(
            settings,
            to_emails=recipients,
            cc_emails=[e.strip() for e in payload.cc_emails if e and e.strip()],
            subject=payload.subject,
            body=payload.body,
        )
    except Exception as exc:
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY, f"Не удалось отправить письмо: {exc}"
        ) from exc

    mail = email_service.store_outbound_mail(
        db,
        to_emails=recipients,
        cc_emails=[e.strip() for e in payload.cc_emails if e and e.strip()],
        subject=payload.subject,
        body=payload.body,
        message_id=message_id,
        actor_id=actor.id,
        task=task,
        client_id=client_id,
    )
    db.commit()
    return _serialize_mail_message(mail)


@router.post("/mail/send")
def send_mail_integration(
    payload: MailSendIn,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    return send_mail_common(db, payload, current_user)


@router.get("/mail/templates")
def list_mail_templates(
    db: Session = Depends(get_db),
    _user: models.User = Depends(get_current_user),
):
    rows = (
        db.query(models.MessageTemplate)
        .order_by(models.MessageTemplate.name, models.MessageTemplate.id)
        .all()
    )
    return [_template_out(r) for r in rows]


@router.post("/mail/templates", status_code=status.HTTP_201_CREATED)
def create_mail_template(
    payload: MailTemplateIn,
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    row = models.MessageTemplate(
        name=payload.name,
        subject_template=payload.subject_template,
        body_template=payload.body_template,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return _template_out(row)


@router.put("/mail/templates/{template_id}")
def update_mail_template(
    template_id: int,
    payload: MailTemplateIn,
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    row = db.get(models.MessageTemplate, template_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Шаблон не найден")
    row.name = payload.name
    row.subject_template = payload.subject_template
    row.body_template = payload.body_template
    db.commit()
    db.refresh(row)
    return _template_out(row)


@router.delete("/mail/templates/{template_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_mail_template(
    template_id: int,
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    row = db.get(models.MessageTemplate, template_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Шаблон не найден")
    db.delete(row)
    db.commit()


@router.post("/mail/templates/{template_id}/render")
def render_mail_template_endpoint(
    template_id: int,
    payload: MailTemplateRenderIn,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    template = db.get(models.MessageTemplate, template_id)
    if template is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Шаблон не найден")

    values: dict[str, object] = {k: "" for k in email_service.MAIL_TEMPLATE_FIELDS}
    values["date"] = date.today().isoformat()
    values["user_name"] = current_user.full_name or current_user.username

    client: Optional[models.Client] = None
    order: Optional[models.Order] = None

    if payload.task_id is not None:
        task = _task_query(db).filter(models.Task.id == payload.task_id).first()
        if task is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Задача не найдена")
        if not _can_view(task, current_user):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Нет доступа к этой задаче")
        values["task_title"] = task.title
        values["task_id"] = str(task.id)
        values["task_description"] = task.description or ""
        values["source_title"] = task.title
        values["source_id"] = str(task.id)
        values["amount"] = str(task.amount) if task.amount is not None else ""
        if task.stage is not None:
            values["source_stage"] = task.stage.name
            if task.stage.funnel_id:
                funnel = db.get(models.Funnel, task.stage.funnel_id)
                if funnel:
                    values["funnel_name"] = funnel.name
        if task.client_id:
            client = db.get(models.Client, task.client_id)
        if task.order_id:
            order = db.get(models.Order, task.order_id)

    if payload.client_id is not None:
        explicit_client = db.get(models.Client, payload.client_id)
        if explicit_client is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Клиент не найден")
        if not can_see_client(db, current_user, explicit_client):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Нет доступа к этому клиенту")
        client = explicit_client

    if client is not None:
        values["client_name"] = client.name
        values["client_company"] = client.company or ""
        values["company_name"] = client.company or client.name
        values["client_id"] = str(client.id)
        values["client_email"] = client.email or ""
        values["client_phone"] = client.phone or ""
        values["notes"] = client.notes or ""

    if payload.order_id is not None:
        explicit_order = db.get(models.Order, payload.order_id)
        if explicit_order is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Заявка не найдена")
        order = explicit_order

    if order is not None:
        values["order_title"] = order.title
        values["order_id"] = str(order.id)
        values["order_url"] = order.url or ""
        if not values["source_title"]:
            values["source_title"] = order.title

    values.update(payload.values)

    try:
        return email_service.render_mail_template(template, values=values)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from None


# ---------------------------------------------------------------------------
# External Agent Management (Tokens, Triggers, Jobs)
# ---------------------------------------------------------------------------


class AgentTokenCreateIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    scopes: list[Literal["read", "write"]] = Field(default_factory=lambda: ["read"])
    expires_days: int = Field(default=90, ge=1, le=3650)
    expires_at: Optional[datetime] = None
    actor_user_id: Optional[int] = None
    actor_id: Optional[int] = None

    @field_validator("name")
    @classmethod
    def _strip_name(cls, v: str) -> str:
        s = (v or "").strip()
        if not s:
            raise ValueError("Укажите название токена")
        return s


def _agent_token_out(tok: models.ApiToken) -> dict[str, Any]:
    return {
        "id": tok.id,
        "name": tok.name,
        "token_prefix": tok.token_prefix,
        "enabled": bool(tok.enabled),
        "scopes": parse_api_token_scopes(tok),
        "actor_user_id": tok.actor_user_id,
        "created_by_id": tok.created_by_id,
        "expires_at": tok.expires_at,
        "created_at": tok.created_at,
        "last_used_at": tok.last_used_at,
        "revoked_at": tok.revoked_at,
    }


@router.get("/agent/tokens")
def list_agent_tokens(
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    rows = (
        db.query(models.ApiToken)
        .filter(models.ApiToken.revoked_at.is_(None))
        .order_by(models.ApiToken.id.desc())
        .all()
    )
    return [_agent_token_out(t) for t in rows]


@router.post("/agent/tokens", status_code=status.HTTP_201_CREATED)
def create_agent_token(
    payload: AgentTokenCreateIn,
    db: Session = Depends(get_db),
    admin: models.User = Depends(get_current_admin),
):
    actor_id = (
        payload.actor_user_id
        if payload.actor_user_id is not None
        else (payload.actor_id if payload.actor_id is not None else admin.id)
    )
    actor = db.get(models.User, actor_id)
    if actor is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Пользователь-актор не найден")
    if not actor.active:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "Нельзя выдать токен отключённому пользователю",
        )

    raw = generate_agent_token()
    expires_at = (
        normalize_utc_naive(payload.expires_at)
        if payload.expires_at is not None
        else utc_now() + timedelta(days=payload.expires_days)
    )
    scopes = list(dict.fromkeys(payload.scopes)) or ["read"]
    token = models.ApiToken(
        name=payload.name,
        token_prefix=raw[:12],
        token_hash=hash_api_token(raw),
        created_by_id=admin.id,
        actor_user_id=actor.id,
        enabled=True,
        scopes_json=json.dumps(scopes, ensure_ascii=False),
        expires_at=expires_at,
    )
    db.add(token)
    db.commit()
    db.refresh(token)
    return {**_agent_token_out(token), "token": raw}


@router.delete("/agent/tokens/{token_id}", status_code=status.HTTP_204_NO_CONTENT)
def revoke_agent_token(
    token_id: int,
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    token = db.get(models.ApiToken, token_id)
    if token is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Токен не найден")
    token.enabled = False
    token.revoked_at = utc_now()
    db.query(models.AgentJob).filter(
        models.AgentJob.leased_by == token.id,
        models.AgentJob.status == "leased",
    ).update(
        {
            models.AgentJob.status: "pending",
            models.AgentJob.leased_by: None,
            models.AgentJob.lease_token: None,
            models.AgentJob.lease_until: None,
        },
        synchronize_session=False,
    )
    db.commit()


@router.get("/agent/triggers")
def list_agent_triggers(
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    rows = db.scalars(
        select(models.WorkflowRule)
        .where(models.WorkflowRule.kind == "agent")
        .order_by(models.WorkflowRule.id.desc())
    ).all()
    return [serialize_workflow_rule(r) for r in rows]


@router.post("/agent/triggers")
def create_agent_trigger(
    payload: WorkflowRuleIn,
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    return _save_workflow_rule(db, "agent", payload)


@router.patch("/agent/triggers/{rule_id}")
def update_agent_trigger(
    rule_id: int,
    payload: WorkflowRuleIn,
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    return _save_workflow_rule(db, "agent", payload, rule_id=rule_id)


@router.delete("/agent/triggers/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_agent_trigger(
    rule_id: int,
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    _delete_workflow_rule(db, "agent", rule_id)


def serialize_agent_job(
    job: models.AgentJob, *, include_lease_token: bool = False
) -> dict[str, Any]:
    try:
        payload = json.loads(job.payload_json or "{}")
    except (TypeError, ValueError, json.JSONDecodeError):
        payload = {}
    try:
        result = json.loads(job.result_json) if job.result_json else None
    except (TypeError, ValueError, json.JSONDecodeError):
        result = None
    data: dict[str, Any] = {
        "id": job.id,
        "rule_id": job.rule_id,
        "event": job.event,
        "payload": payload,
        "status": job.status,
        "leased_by": job.leased_by,
        "lease_until": job.lease_until,
        "result": result,
        "created_at": job.created_at,
    }
    if include_lease_token:
        data["lease_token"] = job.lease_token
    return data


@router.get("/agent/jobs")
def list_agent_jobs(
    limit: int = Query(default=100, ge=1, le=200),
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    rows = db.scalars(
        select(models.AgentJob).order_by(models.AgentJob.id.desc()).limit(limit)
    ).all()
    return [serialize_agent_job(j, include_lease_token=False) for j in rows]
