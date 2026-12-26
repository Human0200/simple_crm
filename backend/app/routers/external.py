"""Внешнее API для интеграций и внешних ИИ-агентов.

Auth: Authorization: Bearer <token> или X-API-Key: <token> (поддерживает scrm_... и crm_...).
"""
from __future__ import annotations

import json
import secrets
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Literal, Optional
from urllib.parse import urlsplit

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session, joinedload

from .. import email_service, models, schemas
from ..auth import (
    normalize_utc_naive,
    require_api_admin_write,
    require_api_scope,
)
from ..automation import emit as emit_workflow_event
from ..database import get_db, is_sqlite, lock_for_update, utc_now
from ..order_ops import (
    OrderCreateData,
    convert_order_to_task,
    insert_order,
    serialize_order,
)
from ..stages import default_stage, get_stage, list_funnels
from ..task_ops import purge_client, purge_task, resolve_order_for_task
from ..timeline import add_client_event, add_event
from . import channels as channels_router
from .funnels import _funnel_out
from .integrations import (
    MailSendIn,
    list_mail_messages_common,
    send_mail_common,
    serialize_agent_job,
)

router = APIRouter(prefix="/api/v1", tags=["external-api"])

_CLIENT_EXTRA_STR_FIELDS = (
    "website",
    "telegram",
    "max_id",
    "vk_id",
    "whatsapp",
    "kwork",
    "industry",
    "specialization",
    "vk",
    "telegram_url",
    "max_url",
)


def _normalize_inn(value: str | None) -> str | None:
    cleaned = (value or "").strip()
    return cleaned or None


def _normalize_host(raw: str | None) -> str:
    text = (raw or "").strip().lower()
    if not text:
        return ""
    if "://" not in text:
        text = "https://" + text
    parsed = urlsplit(text)
    host = (parsed.hostname or "").lower().strip(".")
    if host.startswith("www."):
        host = host[4:]
    return host


def _task_query(db: Session):
    return db.query(models.Task).options(
        joinedload(models.Task.assignees),
        joinedload(models.Task.observers),
        joinedload(models.Task.client),
        joinedload(models.Task.stage),
    )


def _client_query(db: Session):
    return db.query(models.Client).options(joinedload(models.Client.tasks))


def _task_out(task: models.Task) -> schemas.ExtTaskOut:
    return schemas.ExtTaskOut(
        id=task.id,
        title=task.title,
        description=task.description or "",
        status=task.status,
        stage_id=task.stage_id,
        due_date=task.due_date,
        creator_id=task.creator_id,
        client_id=task.client_id,
        order_id=task.order_id,
        automation_rule_id=task.automation_rule_id,
        amount=task.amount,
        version=task.version or 1,
        assignee_ids=[u.id for u in task.assignees],
        observer_ids=[u.id for u in task.observers],
        created_at=task.created_at,
        updated_at=task.updated_at,
    )


def _client_out(client: models.Client) -> schemas.ExtClientOut:
    return schemas.ExtClientOut(
        id=client.id,
        name=client.name,
        company=client.company or "",
        email=client.email or "",
        phone=client.phone or "",
        notes=client.notes or "",
        inn=client.inn,
        website=client.website or "",
        telegram=client.telegram or "",
        max_id=client.max_id or "",
        vk_id=client.vk_id or "",
        whatsapp=client.whatsapp or "",
        kwork=client.kwork or "",
        industry=client.industry or "",
        specialization=client.specialization or "",
        vk=client.vk or "",
        telegram_url=client.telegram_url or "",
        max_url=client.max_url or "",
        created_at=client.created_at,
        updated_at=client.updated_at,
        tasks_count=len(client.tasks) if client.tasks is not None else 0,
    )


def _resolve_client(db: Session, client_id: int | None) -> models.Client | None:
    if client_id is None:
        return None
    client = db.query(models.Client).filter(models.Client.id == client_id).first()
    if client is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Клиент не найден")
    return client


def _users_by_ids(db: Session, ids: list[int]) -> list[models.User]:
    if not ids:
        return []
    users = db.query(models.User).filter(models.User.id.in_(ids)).all()
    found = {u.id for u in users}
    missing = [i for i in ids if i not in found]
    if missing:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"Пользователи не найдены: {missing}",
        )
    return users


# ---------------------------------------------------------------------------
# Tasks
# ---------------------------------------------------------------------------


@router.get("/tasks", response_model=list[schemas.ExtTaskOut])
def search_tasks(
    q: str | None = Query(None, description="Поиск по названию и описанию"),
    client_id: int | None = None,
    stage_id: int | None = None,
    status_key: str | None = Query(None, alias="status"),
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    _actor: models.User = Depends(require_api_scope("read")),
):
    query = _task_query(db)
    if q and q.strip():
        like = f"%{q.strip()}%"
        query = query.filter(
            or_(models.Task.title.ilike(like), models.Task.description.ilike(like))
        )
    if client_id is not None:
        query = query.filter(models.Task.client_id == client_id)
    if stage_id is not None:
        query = query.filter(models.Task.stage_id == stage_id)
    if status_key:
        query = query.filter(models.Task.status == status_key)
    tasks = query.order_by(models.Task.id.desc()).limit(limit).all()
    return [_task_out(t) for t in tasks]


@router.get("/tasks/{task_id}", response_model=schemas.ExtTaskOut)
def get_task(
    task_id: int,
    db: Session = Depends(get_db),
    _actor: models.User = Depends(require_api_scope("read")),
):
    task = _task_query(db).filter(models.Task.id == task_id).first()
    if task is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Задача не найдена")
    return _task_out(task)


@router.post("/tasks", response_model=schemas.ExtTaskOut, status_code=status.HTTP_201_CREATED)
def create_task(
    payload: schemas.ExtTaskIn,
    db: Session = Depends(get_db),
    actor: models.User = Depends(require_api_scope("write")),
):
    title = (payload.title or "").strip()
    if not title:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Название обязательно")

    creator_id = actor.id
    if payload.creator_id is not None:
        creator = db.query(models.User).filter(models.User.id == payload.creator_id).first()
        if creator is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Постановщик не найден")
        creator_id = creator.id

    client = _resolve_client(db, payload.client_id)
    order = resolve_order_for_task(db, payload.order_id)
    if payload.stage_id is not None:
        stage = get_stage(db, payload.stage_id)
        if stage is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Стадия не найдена")
    else:
        stage = default_stage(db)

    assignees = _users_by_ids(db, payload.assignee_ids)
    observers = _users_by_ids(db, payload.observer_ids)

    task = models.Task(
        title=title,
        description=payload.description or "",
        due_date=payload.due_date,
        creator_id=creator_id,
        client_id=client.id if client else None,
        order_id=order.id if order else None,
        automation_rule_id=payload.automation_rule_id,
        amount=payload.amount,
        version=1,
        stage_id=stage.id,
        status=stage.key,
        assignees=assignees,
        observers=observers,
    )
    db.add(task)
    db.flush()
    add_event(
        db,
        task.id,
        models.TimelineEventType.CREATED,
        "Задача создана через API",
        actor_id=actor.id,
        detail=task.title,
        meta={"via": "external_api"},
        mirror_to_client=False,
    )
    if client:
        add_client_event(
            db,
            client.id,
            models.ClientEventType.TASK_LINKED,
            f"Задача: {task.title}",
            actor_id=actor.id,
            detail=task.title,
            meta={"task_id": task.id, "via": "external_api"},
        )
    emit_workflow_event(
        db,
        "task_created",
        {
            "task_id": task.id,
            "order_id": task.order_id,
            "client_id": task.client_id,
            "stage_id": stage.id,
            "funnel_id": stage.funnel_id,
            "stage_name": stage.name,
            "title": task.title,
            "event_key": f"task_created:{task.id}",
        },
    )
    db.commit()
    return _task_out(_task_query(db).filter(models.Task.id == task.id).one())


@router.put("/tasks/{task_id}", response_model=schemas.ExtTaskOut)
@router.patch("/tasks/{task_id}", response_model=schemas.ExtTaskOut)
def update_task(
    task_id: int,
    payload: schemas.ExtTaskUpdate,
    db: Session = Depends(get_db),
    actor: models.User = Depends(require_api_scope("write")),
):
    task = _task_query(db).filter(models.Task.id == task_id).first()
    if task is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Задача не найдена")
    if payload.version is not None and payload.version != (task.version or 1):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Задача была изменена другим пользователем (конфликт версий)",
        )

    old_stage = task.stage
    stage_changed_to: Optional[models.Stage] = None
    changes = []
    if payload.title is not None:
        title = payload.title.strip()
        if not title:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Название обязательно")
        if title != task.title:
            changes.append(f"название → {title}")
        task.title = title
    if payload.description is not None:
        task.description = payload.description
        changes.append("описание")
    if payload.due_date is not None or (
        payload.model_fields_set and "due_date" in payload.model_fields_set
    ):
        if "due_date" in payload.model_fields_set:
            task.due_date = payload.due_date
            changes.append("срок")
    if payload.assignee_ids is not None:
        task.assignees = _users_by_ids(db, payload.assignee_ids)
        changes.append("исполнители")
    if payload.observer_ids is not None:
        task.observers = _users_by_ids(db, payload.observer_ids)
        changes.append("наблюдатели")
    if "client_id" in payload.model_fields_set:
        client = _resolve_client(db, payload.client_id)
        task.client_id = client.id if client else None
        changes.append("клиент")
    if payload.stage_id is not None:
        stage = get_stage(db, payload.stage_id)
        if stage is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Стадия не найдена")
        if task.stage_id != stage.id:
            changes.append(f"стадия → {stage.name}")
            stage_changed_to = stage
        task.stage_id = stage.id
        task.status = stage.key
    if "order_id" in payload.model_fields_set:
        order = resolve_order_for_task(
            db, payload.order_id, exclude_task_id=task.id
        )
        task.order_id = order.id if order else None
        changes.append("заявка")
    if "automation_rule_id" in payload.model_fields_set:
        task.automation_rule_id = payload.automation_rule_id
        changes.append("правило автоматизации")
    if "amount" in payload.model_fields_set:
        task.amount = payload.amount
        changes.append("сумма")

    task.version = (task.version or 1) + 1
    if changes:
        add_event(
            db,
            task.id,
            models.TimelineEventType.UPDATED,
            "Задача обновлена через API",
            actor_id=actor.id,
            detail=", ".join(changes),
            meta={"via": "external_api"},
        )
    if stage_changed_to is not None:
        stage_payload = {
            "task_id": task.id,
            "order_id": task.order_id,
            "client_id": task.client_id,
            "stage_id": stage_changed_to.id,
            "from_stage_id": old_stage.id if old_stage else None,
            "funnel_id": stage_changed_to.funnel_id,
            "stage_name": stage_changed_to.name,
            "title": task.title,
            "event_key": f"stage_changed:{task.id}:{task.version}",
        }
        emit_workflow_event(db, "stage_changed", stage_payload)
        if stage_changed_to.is_final:
            emit_workflow_event(
                db,
                "task_completed",
                {
                    **stage_payload,
                    "event_key": f"task_completed:{task.id}:{task.version}",
                },
            )
    db.commit()
    return _task_out(_task_query(db).filter(models.Task.id == task_id).one())


@router.delete("/tasks/{task_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_task(
    task_id: int,
    db: Session = Depends(get_db),
    _actor: models.User = Depends(require_api_scope("write")),
):
    task = db.query(models.Task).filter(models.Task.id == task_id).first()
    if task is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Задача не найдена")
    purge_task(db, task)
    db.commit()


@router.get("/tasks/{task_id}/comments", response_model=list[schemas.CommentOut])
def get_task_comments(
    task_id: int,
    db: Session = Depends(get_db),
    _actor: models.User = Depends(require_api_scope("read")),
):
    task = db.get(models.Task, task_id)
    if task is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Задача не найдена")
    rows = (
        db.query(models.Comment)
        .options(joinedload(models.Comment.author))
        .filter(models.Comment.task_id == task_id)
        .order_by(models.Comment.created_at.asc(), models.Comment.id.asc())
        .all()
    )
    return [schemas.CommentOut.model_validate(c) for c in rows]


@router.post(
    "/tasks/{task_id}/comments",
    response_model=schemas.CommentOut,
    status_code=status.HTTP_201_CREATED,
)
def add_task_comment(
    task_id: int,
    payload: schemas.CommentIn,
    db: Session = Depends(get_db),
    actor: models.User = Depends(require_api_scope("write")),
):
    task = db.get(models.Task, task_id)
    if task is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Задача не найдена")
    text = (payload.text or "").strip()
    if not text:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Комментарий не может быть пустым")
    comment = models.Comment(
        task_id=task.id,
        author_id=actor.id,
        text=text,
        is_result=bool(payload.is_result),
    )
    db.add(comment)
    db.flush()
    add_event(
        db,
        task.id,
        models.TimelineEventType.COMMENTED,
        "Добавлен комментарий через API",
        actor_id=actor.id,
        detail=text[:200],
        meta={"is_result": bool(payload.is_result), "via": "external_api"},
    )
    db.commit()
    loaded = (
        db.query(models.Comment)
        .options(joinedload(models.Comment.author))
        .filter(models.Comment.id == comment.id)
        .one()
    )
    return schemas.CommentOut.model_validate(loaded)


@router.get("/tasks/{task_id}/timeline", response_model=list[schemas.TimelineEventOut])
def get_task_timeline(
    task_id: int,
    db: Session = Depends(get_db),
    _actor: models.User = Depends(require_api_scope("read")),
):
    task = db.get(models.Task, task_id)
    if task is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Задача не найдена")
    rows = (
        db.query(models.TimelineEvent)
        .options(joinedload(models.TimelineEvent.actor))
        .filter(models.TimelineEvent.task_id == task_id)
        .order_by(models.TimelineEvent.created_at.asc(), models.TimelineEvent.id.asc())
        .all()
    )
    return [schemas.TimelineEventOut.model_validate(e) for e in rows]


# ---------------------------------------------------------------------------
# Clients
# ---------------------------------------------------------------------------


@router.get("/clients", response_model=list[schemas.ExtClientOut])
def search_clients(
    q: str | None = Query(None, description="Поиск по имени, компании, email, телефону"),
    domain: str | None = Query(None, description="Фильтр по домену Client.website"),
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    _actor: models.User = Depends(require_api_scope("read")),
):
    query = _client_query(db)
    if q and q.strip():
        like = f"%{q.strip()}%"
        query = query.filter(
            or_(
                models.Client.name.ilike(like),
                models.Client.company.ilike(like),
                models.Client.email.ilike(like),
                models.Client.phone.ilike(like),
                models.Client.inn.ilike(like),
                models.Client.website.ilike(like),
                models.Client.telegram.ilike(like),
                models.Client.max_id.ilike(like),
                models.Client.vk_id.ilike(like),
                models.Client.whatsapp.ilike(like),
                models.Client.kwork.ilike(like),
            )
        )
    if domain is not None and domain.strip():
        target_host = _normalize_host(domain)
        if not target_host:
            return []
        like_host = f"%{target_host}%"
        candidates = (
            query.filter(models.Client.website.ilike(like_host))
            .order_by(models.Client.name)
            .all()
        )
        matched = [
            c
            for c in candidates
            if _normalize_host(c.website) == target_host
            or _normalize_host(c.website).endswith("." + target_host)
        ]
        return [_client_out(c) for c in matched[:limit]]

    clients = query.order_by(models.Client.name).limit(limit).all()
    return [_client_out(c) for c in clients]


@router.get("/clients/{client_id}", response_model=schemas.ExtClientOut)
def get_client(
    client_id: int,
    db: Session = Depends(get_db),
    _actor: models.User = Depends(require_api_scope("read")),
):
    client = _client_query(db).filter(models.Client.id == client_id).first()
    if client is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Клиент не найден")
    return _client_out(client)


def _create_client_record(
    db: Session, payload: schemas.ExtClientIn, actor: models.User
) -> models.Client:
    name = (payload.name or "").strip()
    if not name:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Название клиента обязательно")
    client = models.Client(
        name=name,
        company=(payload.company or "").strip(),
        email=(payload.email or "").strip(),
        phone=(payload.phone or "").strip(),
        notes=(payload.notes or "").strip(),
        inn=_normalize_inn(payload.inn),
        **{
            field: (getattr(payload, field) or "").strip()
            for field in _CLIENT_EXTRA_STR_FIELDS
        },
    )
    db.add(client)
    db.flush()
    add_client_event(
        db,
        client.id,
        models.ClientEventType.CREATED,
        "Клиент создан через API",
        actor_id=actor.id,
        detail=name,
        meta={"via": "external_api"},
    )
    return client


@router.post(
    "/clients", response_model=schemas.ExtClientOut, status_code=status.HTTP_201_CREATED
)
def create_client(
    payload: schemas.ExtClientIn,
    db: Session = Depends(get_db),
    actor: models.User = Depends(require_api_scope("write")),
):
    client = _create_client_record(db, payload, actor)
    db.commit()
    return _client_out(_client_query(db).filter(models.Client.id == client.id).one())


@router.put("/clients/{client_id}", response_model=schemas.ExtClientOut)
@router.patch("/clients/{client_id}", response_model=schemas.ExtClientOut)
def update_client(
    client_id: int,
    payload: schemas.ExtClientUpdate,
    db: Session = Depends(get_db),
    actor: models.User = Depends(require_api_scope("write")),
):
    client = _client_query(db).filter(models.Client.id == client_id).first()
    if client is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Клиент не найден")

    if payload.name is not None:
        name = payload.name.strip()
        if not name:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Название клиента обязательно")
        client.name = name
    if payload.company is not None:
        client.company = payload.company.strip()
    if payload.email is not None:
        client.email = payload.email.strip()
    if payload.phone is not None:
        client.phone = payload.phone.strip()
    if payload.notes is not None:
        client.notes = payload.notes.strip()
    if "inn" in payload.model_fields_set:
        client.inn = _normalize_inn(payload.inn)
    for field in _CLIENT_EXTRA_STR_FIELDS:
        if field in payload.model_fields_set:
            setattr(client, field, (getattr(payload, field) or "").strip())

    add_client_event(
        db,
        client.id,
        models.ClientEventType.UPDATED,
        "Клиент обновлён через API",
        actor_id=actor.id,
        detail=client.name,
        meta={"via": "external_api"},
    )
    db.commit()
    return _client_out(_client_query(db).filter(models.Client.id == client_id).one())


@router.delete("/clients/{client_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_client(
    client_id: int,
    db: Session = Depends(get_db),
    _actor: models.User = Depends(require_api_scope("write")),
):
    client = db.query(models.Client).filter(models.Client.id == client_id).first()
    if client is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Клиент не найден")
    purge_client(db, client)
    db.commit()


# ---------------------------------------------------------------------------
# Funnels
# ---------------------------------------------------------------------------


@router.get("/funnels", response_model=list[schemas.FunnelOut])
def get_external_funnels(
    db: Session = Depends(get_db),
    _actor: models.User = Depends(require_api_scope("read")),
):
    return [_funnel_out(f) for f in list_funnels(db)]


# ---------------------------------------------------------------------------
# Orders & Atomic Intake
# ---------------------------------------------------------------------------


class ExtOrderIn(BaseModel):
    model_config = {"str_strip_whitespace": True}

    title: str = Field(min_length=1, max_length=500)
    description: str = Field(default="", max_length=50000)
    url: str = Field(default="", max_length=2000)
    source_id: Optional[int] = None


class ExtOrderConvertIn(BaseModel):
    funnel_id: Optional[int] = None
    stage_id: Optional[int] = None
    client_id: Optional[int] = None
    assignee_ids: list[int] = Field(default_factory=list)
    observer_ids: list[int] = Field(default_factory=list)
    due_date: Optional[date] = None
    amount: Optional[Decimal] = Field(default=None, ge=0)
    title: Optional[str] = Field(default=None, max_length=500)
    description: Optional[str] = Field(default=None, max_length=50000)


class ExtIntakeIn(BaseModel):
    model_config = {"str_strip_whitespace": True}

    title: str = Field(min_length=1, max_length=500)
    description: str = Field(default="", max_length=50000)
    url: str = Field(default="", max_length=2000)
    source_id: Optional[int] = None
    funnel_id: Optional[int] = None
    stage_id: Optional[int] = None
    due_date: Optional[date] = None
    amount: Optional[Decimal] = Field(default=None, ge=0)
    assignee_ids: list[int] = Field(default_factory=list)
    observer_ids: list[int] = Field(default_factory=list)
    client_id: Optional[int] = Field(default=None, ge=1)
    client: Optional[schemas.ExtClientIn] = None


def _order_query(db: Session):
    return db.query(models.Order).options(
        joinedload(models.Order.source),
        joinedload(models.Order.task),
    )


@router.get("/orders")
def list_external_orders(
    source_id: Optional[int] = None,
    limit: int = Query(100, ge=1, le=200),
    db: Session = Depends(get_db),
    _actor: models.User = Depends(require_api_scope("read")),
):
    query = _order_query(db)
    if source_id is not None:
        query = query.filter(models.Order.source_id == source_id)
    rows = query.order_by(models.Order.id.desc()).limit(limit).all()
    return [serialize_order(o) for o in rows]


@router.get("/orders/{order_id}")
def get_external_order(
    order_id: int,
    db: Session = Depends(get_db),
    _actor: models.User = Depends(require_api_scope("read")),
):
    order = _order_query(db).filter(models.Order.id == order_id).first()
    if order is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Заявка не найдена")
    return serialize_order(order)


@router.post("/orders", status_code=status.HTTP_201_CREATED)
def create_external_order(
    payload: ExtOrderIn,
    db: Session = Depends(get_db),
    _actor: models.User = Depends(require_api_scope("write")),
):
    if payload.source_id is not None and db.get(models.Source, payload.source_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Источник не найден")
    if payload.url and urlsplit(payload.url).scheme not in ("http", "https"):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Ссылка должна использовать HTTP(S)")
    order, _ = insert_order(
        db,
        OrderCreateData(
            title=payload.title,
            description=payload.description,
            url=payload.url,
            source_id=payload.source_id,
        ),
    )
    db.commit()
    return serialize_order(_order_query(db).filter(models.Order.id == order.id).one())


@router.post("/orders/{order_id}/convert", response_model=schemas.ExtTaskOut)
def convert_external_order(
    order_id: int,
    payload: ExtOrderConvertIn = Body(default_factory=ExtOrderConvertIn),
    db: Session = Depends(get_db),
    actor: models.User = Depends(require_api_scope("write")),
):
    order = _order_query(db).filter(models.Order.id == order_id).first()
    if order is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Заявка не найдена")
    task, _ = convert_order_to_task(
        db,
        order,
        actor,
        funnel_id=payload.funnel_id,
        stage_id=payload.stage_id,
        client_id=payload.client_id,
        assignee_ids=payload.assignee_ids or None,
        observer_ids=payload.observer_ids or None,
        due_date=payload.due_date,
        amount=payload.amount,
        title=payload.title,
        description=payload.description,
    )
    db.commit()
    return _task_out(_task_query(db).filter(models.Task.id == task.id).one())


@router.post("/intake", status_code=status.HTTP_201_CREATED)
def atomic_intake(
    payload: ExtIntakeIn,
    db: Session = Depends(get_db),
    actor: models.User = Depends(require_api_scope("write")),
):
    """Atomic creation/lookup of Client + Order + Task in a single transaction."""
    if payload.client_id is not None and payload.client is not None:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "Укажите либо client_id, либо client, но не оба одновременно",
        )
    if payload.source_id is not None and db.get(models.Source, payload.source_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Источник не найден")
    if payload.url and urlsplit(payload.url).scheme not in ("http", "https"):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "Ссылка должна использовать HTTP(S)"
        )

    client: Optional[models.Client] = None
    if payload.client_id is not None:
        client = _resolve_client(db, payload.client_id)
    elif payload.client is not None:
        client = _create_client_record(db, payload.client, actor)

    order, _ = insert_order(
        db,
        OrderCreateData(
            title=payload.title,
            description=payload.description,
            url=payload.url,
            source_id=payload.source_id,
        ),
    )
    task, created = convert_order_to_task(
        db,
        order,
        actor,
        funnel_id=payload.funnel_id,
        stage_id=payload.stage_id,
        client_id=client.id if client else None,
        assignee_ids=payload.assignee_ids or None,
        observer_ids=payload.observer_ids or None,
        due_date=payload.due_date,
        amount=payload.amount,
        title=payload.title,
        description=payload.description,
    )
    if created:
        emit_workflow_event(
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
    db.commit()

    loaded_task = _task_query(db).filter(models.Task.id == task.id).one()
    loaded_order = _order_query(db).filter(models.Order.id == order.id).one()
    loaded_client = (
        _client_query(db).filter(models.Client.id == client.id).one()
        if client is not None
        else None
    )
    return {
        "task": _task_out(loaded_task).model_dump(),
        "order": serialize_order(loaded_order),
        "client": _client_out(loaded_client).model_dump() if loaded_client else None,
    }


# ---------------------------------------------------------------------------
# Agent Job Queue (/api/v1/jobs/*)
# ---------------------------------------------------------------------------


class JobCompleteIn(BaseModel):
    lease_token: str = Field(min_length=1, max_length=128)
    result: dict[str, Any] = Field(default_factory=dict)
    success: bool = True
    status: Optional[Literal["done", "failed"]] = None


@router.post("/jobs/claim")
def claim_agent_job(
    db: Session = Depends(get_db),
    auth_ctx: tuple[models.ApiToken, models.User] = Depends(require_api_admin_write),
):
    token, _actor = auth_ctx
    now = utc_now()
    lease_token = secrets.token_urlsafe(32)
    lease_until = now + timedelta(minutes=10)

    claimable_cond = or_(
        models.AgentJob.status == "pending",
        (models.AgentJob.status == "leased") & (models.AgentJob.lease_until < now),
    )

    if is_sqlite(db):
        candidate_ids = list(
            db.scalars(
                select(models.AgentJob.id)
                .where(claimable_cond)
                .order_by(models.AgentJob.id.asc())
                .limit(20)
            )
        )
        for job_id in candidate_ids:
            res = db.execute(
                update(models.AgentJob)
                .where(models.AgentJob.id == job_id, claimable_cond)
                .values(
                    status="leased",
                    lease_token=lease_token,
                    leased_by=token.id,
                    lease_until=lease_until,
                )
            )
            if res.rowcount == 1:
                db.commit()
                job = db.get(models.AgentJob, job_id)
                return {"job": serialize_agent_job(job, include_lease_token=True)}
        db.commit()
        return {"job": None}

    query = lock_for_update(
        select(models.AgentJob)
        .where(claimable_cond)
        .order_by(models.AgentJob.id.asc())
        .limit(1),
        db,
        skip_locked=True,
    )
    job = db.scalar(query)
    if job is None:
        return {"job": None}
    job.status = "leased"
    job.lease_token = lease_token
    job.leased_by = token.id
    job.lease_until = lease_until
    db.commit()
    db.refresh(job)
    return {"job": serialize_agent_job(job, include_lease_token=True)}


@router.post("/jobs/{job_id}/complete")
def complete_agent_job(
    job_id: int,
    payload: JobCompleteIn,
    db: Session = Depends(get_db),
    auth_ctx: tuple[models.ApiToken, models.User] = Depends(require_api_admin_write),
):
    token, actor = auth_ctx
    # Re-verify active admin state from DB
    fresh_actor = db.get(models.User, actor.id)
    if fresh_actor is None or not fresh_actor.active or not fresh_actor.is_admin:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "Доступно только активному администратору",
        )

    query = lock_for_update(
        select(models.AgentJob).where(models.AgentJob.id == job_id),
        db,
    )
    job = db.scalar(query)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Задание не найдено")

    if job.status != "leased":
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Задание не находится в статусе аренды (leased)"
        )
    if job.leased_by != token.id or not job.lease_token or not secrets.compare_digest(
        job.lease_token, payload.lease_token
    ):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "Недействительный lease_token или чужая аренда"
        )
    lease_until = normalize_utc_naive(job.lease_until)
    if lease_until is None or lease_until < utc_now():
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Срок аренды задания истёк"
        )

    final_status = (
        payload.status
        if payload.status in ("done", "failed")
        else ("done" if payload.success else "failed")
    )
    job.status = final_status
    job.result_json = json.dumps(payload.result, ensure_ascii=False)
    job.lease_token = None
    db.commit()
    return {"id": job.id, "status": job.status}


# ---------------------------------------------------------------------------
# Channels (/api/v1/channels/*)
# ---------------------------------------------------------------------------


class ExtIncomingMessage(BaseModel):
    external_id: str = Field(min_length=1, max_length=255)
    body: str = Field(default="", max_length=20000)
    direction: Literal["in", "out"] = "in"
    sent_at: Optional[str] = None


class ExtIncomingChatEvent(BaseModel):
    external_id: Optional[str] = Field(default=None, max_length=255)
    title: str = Field(default="", max_length=500)
    client_id: Optional[int] = None
    messages: list[ExtIncomingMessage] = Field(default_factory=list, max_length=200)
    orders: list[ExtOrderIn] = Field(default_factory=list, max_length=100)


@router.get("/channels/connections")
def agent_list_channel_connections(
    db: Session = Depends(get_db),
    _actor: models.User = Depends(require_api_scope("read")),
):
    rows = db.scalars(
        select(models.ChannelConnection).order_by(models.ChannelConnection.id.desc())
    ).all()
    return [channels_router.connection_data(item) for item in rows]


@router.post("/channels/connections/{connection_id}/check")
def agent_check_channel_connection(
    connection_id: int,
    db: Session = Depends(get_db),
    _auth_ctx: tuple[models.ApiToken, models.User] = Depends(require_api_admin_write),
):
    return channels_router.sync_connection(connection_id, db, check=True)


@router.post("/channels/connections/{connection_id}/events")
def agent_ingest_channel_events(
    connection_id: int,
    payload: ExtIncomingChatEvent,
    db: Session = Depends(get_db),
    _auth_ctx: tuple[models.ApiToken, models.User] = Depends(require_api_admin_write),
):
    conn = db.get(models.ChannelConnection, connection_id)
    if conn is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Подключение не найдено")

    conversation_out = None
    if payload.external_id:
        chat = channels_router.upsert_chat(
            db,
            connection_id,
            {
                "external_id": payload.external_id,
                "title": payload.title or payload.external_id,
                "client_id": payload.client_id,
                "messages": [m.model_dump() for m in payload.messages],
            },
        )
        conversation_out = channels_router.conversation_data(chat)

    imported_orders = 0
    for item in payload.orders:
        _, created = insert_order(
            db,
            OrderCreateData(
                title=item.title,
                description=item.description,
                url=item.url,
                source_id=item.source_id or conn.source_id,
            ),
        )
        if created:
            imported_orders += 1

    db.commit()
    return {
        "ok": True,
        "conversation": conversation_out,
        "imported_orders": imported_orders,
    }


@router.post("/channels/conversations/write-first")
def agent_write_first(
    payload: channels_router.WriteFirstInput,
    db: Session = Depends(get_db),
    actor: models.User = Depends(require_api_scope("write")),
):
    return channels_router.write_first(payload, db, actor)


@router.get("/channels/conversations/{conversation_id}/messages")
def agent_list_conversation_messages(
    conversation_id: int,
    before_id: Optional[int] = Query(default=None, ge=1),
    limit: int = Query(default=100, ge=1, le=200),
    q: str = Query(default="", max_length=200),
    db: Session = Depends(get_db),
    actor: models.User = Depends(require_api_scope("read")),
):
    return channels_router.list_messages(
        conversation_id, before_id=before_id, limit=limit, q=q, db=db, current_user=actor
    )


@router.post("/channels/conversations/{conversation_id}/messages")
def agent_send_conversation_message(
    conversation_id: int,
    payload: channels_router.Outgoing,
    db: Session = Depends(get_db),
    actor: models.User = Depends(require_api_scope("write")),
):
    return channels_router.send_message(conversation_id, payload, db=db, current_user=actor)


# ---------------------------------------------------------------------------
# Mail (/api/v1/mail/*)
# ---------------------------------------------------------------------------


@router.get("/mail/messages")
def agent_list_mail_messages(
    limit: int = Query(default=100, ge=1, le=200),
    client_id: Optional[int] = None,
    task_id: Optional[int] = None,
    db: Session = Depends(get_db),
    actor: models.User = Depends(require_api_scope("read")),
):
    return list_mail_messages_common(
        db, actor, limit=limit, client_id=client_id, task_id=task_id
    )


@router.post("/mail/send")
def agent_send_mail(
    payload: MailSendIn,
    db: Session = Depends(get_db),
    actor: models.User = Depends(require_api_scope("write")),
):
    return send_mail_common(db, payload, actor)


@router.post("/mail/sync")
def agent_sync_mail(
    db: Session = Depends(get_db),
    _auth_ctx: tuple[models.ApiToken, models.User] = Depends(require_api_admin_write),
):
    settings = email_service.get_or_create_settings(db)
    if not email_service.is_imap_configured(settings):
        raise HTTPException(status.HTTP_409_CONFLICT, "Настройте IMAP")
    saved = email_service.fetch_inbound_emails(db)
    return {"imported": len(saved), "ids": [m.id for m in saved]}
