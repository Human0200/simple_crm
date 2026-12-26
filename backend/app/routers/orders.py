"""Incoming orders inbox, AI analysis, direct Order -> Task conversion, and AI subtask suggestions."""
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from typing import Optional
from urllib.parse import urlsplit

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session, joinedload

from .. import models, schemas
from ..ai_service import chat_completion, load_ai_config, require_ai
from ..auth import get_current_admin, get_current_user
from ..crypto import CryptoDecryptError, decrypt_secret
from ..database import get_db, utc_now
from ..offer_jobs import (
    create_offer_job,
    job_payload,
    kwork_connection,
    kwork_offer_text,
    kwork_project_id,
    kwork_suggested_price,
    load_kwork_settings,
    order_source_kind,
    save_kwork_settings,
)
from ..order_ops import (
    OrderCreateData,
    analyze_order,
    convert_order_to_task,
    insert_order,
    parse_analysis,
    serialize_order,
)
from ..permissions import can_create_task
from .tasks import _can_view, _task_query, _to_out, _unread_for

router = APIRouter(tags=["orders"])


class OrderCreateIn(BaseModel):
    model_config = {"str_strip_whitespace": True}

    title: str = Field(min_length=1, max_length=500)
    description: str = Field(min_length=1, max_length=50000)
    url: str = Field(default="", max_length=2000)
    source_id: Optional[int] = None


class OrderConvertIn(BaseModel):
    funnel_id: Optional[int] = None
    stage_id: Optional[int] = None
    client_id: Optional[int] = None
    assignee_ids: list[int] = Field(default_factory=list)
    observer_ids: list[int] = Field(default_factory=list)
    due_date: Optional[date] = None
    amount: Optional[Decimal] = Field(default=None, ge=0)
    title: Optional[str] = Field(default=None, max_length=500)
    description: Optional[str] = Field(default=None, max_length=50000)


class OrderRejectIn(BaseModel):
    rejected: bool = True


class KworkSettingsIn(BaseModel):
    auto_offer: bool = False


class OfferSubmitIn(BaseModel):
    text: str = Field(min_length=150, max_length=8000)
    price: int = Field(ge=500, le=1_000_000)
    days: int = Field(ge=1, le=60, default=3)
    use_max_price: bool = False


class OfferSentMarkIn(BaseModel):
    sent: bool = True
    text: str = Field(default="", max_length=8000)
    price: Optional[int] = Field(default=None, ge=500, le=1_000_000)
    days: Optional[int] = Field(default=None, ge=1, le=60)


def _require_order_manager(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> models.User:
    if not (current_user.is_admin or can_create_task(db, current_user)):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "Недостаточно прав для работы с заявками",
        )
    return current_user


def _order_query(db: Session):
    return db.query(models.Order).options(
        joinedload(models.Order.source),
        joinedload(models.Order.task),
    )


def _get_order(db: Session, order_id: int) -> models.Order:
    order = _order_query(db).filter(models.Order.id == order_id).first()
    if order is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Заявка не найдена")
    return order


@router.get("/api/orders")
def list_orders(
    min_score: Optional[int] = Query(default=None, ge=0, le=100),
    has_analysis: Optional[bool] = Query(default=None),
    include_rejected: bool = Query(default=False),
    converted: Optional[bool] = Query(default=None),
    source_id: Optional[int] = Query(default=None),
    limit: int = Query(default=200, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    _user: models.User = Depends(get_current_user),
):
    query = _order_query(db)

    if not include_rejected:
        query = query.filter(models.Order.rejected_at.is_(None))
    if source_id is not None:
        query = query.filter(models.Order.source_id == source_id)
    if has_analysis is True:
        query = query.filter(
            models.Order.analysis_json.is_not(None),
            models.Order.analysis_json != "",
            models.Order.analysis_json != "null",
        )
    elif has_analysis is False:
        query = query.filter(
            or_(
                models.Order.analysis_json.is_(None),
                models.Order.analysis_json == "",
                models.Order.analysis_json == "null",
            )
        )
    if converted is True:
        query = query.filter(models.Order.task.has())
    elif converted is False:
        query = query.filter(~models.Order.task.has())

    query = query.order_by(models.Order.id.desc())

    if min_score is not None:
        query = query.filter(
            models.Order.analysis_json.is_not(None),
            models.Order.analysis_json != "",
            models.Order.analysis_json != "null",
        )
        rows = query.all()
        filtered: list[dict] = []
        for order in rows:
            analysis = parse_analysis(order)
            score = analysis.get("score") if isinstance(analysis, dict) else None
            if (
                not isinstance(score, bool)
                and isinstance(score, (int, float))
                and score >= min_score
            ):
                filtered.append(serialize_order(order))
        return filtered[offset : offset + limit]

    rows = query.offset(offset).limit(limit).all()
    return [serialize_order(order) for order in rows]


@router.get("/api/orders/{order_id}")
def get_order_detail(
    order_id: int,
    db: Session = Depends(get_db),
    _user: models.User = Depends(get_current_user),
):
    return serialize_order(_get_order(db, order_id))


@router.post("/api/orders", status_code=status.HTTP_201_CREATED)
def create_order(
    data: OrderCreateIn,
    db: Session = Depends(get_db),
    _actor: models.User = Depends(_require_order_manager),
):
    if data.source_id is not None:
        if db.get(models.Source, data.source_id) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Источник не найден")
    if data.url and urlsplit(data.url).scheme not in ("http", "https"):
        raise HTTPException(422, "Ссылка должна использовать HTTP(S)")

    order, _ = insert_order(
        db,
        OrderCreateData(
            title=data.title,
            description=data.description,
            url=data.url,
            source_id=data.source_id,
        ),
    )
    db.commit()
    return serialize_order(_get_order(db, order.id))


@router.post("/api/orders/{order_id}/analyze")
def analyze_order_endpoint(
    order_id: int,
    db: Session = Depends(get_db),
    _actor: models.User = Depends(_require_order_manager),
):
    order = _get_order(db, order_id)
    analyze_order(db, order)
    return serialize_order(_get_order(db, order_id))


@router.post("/api/orders/{order_id}/convert", response_model=schemas.TaskOut)
def convert_order_endpoint(
    order_id: int,
    data: OrderConvertIn = Body(default_factory=OrderConvertIn),
    db: Session = Depends(get_db),
    actor: models.User = Depends(_require_order_manager),
):
    order = _get_order(db, order_id)
    task, _created = convert_order_to_task(
        db,
        order,
        actor,
        funnel_id=data.funnel_id,
        stage_id=data.stage_id,
        client_id=data.client_id,
        assignee_ids=data.assignee_ids or None,
        observer_ids=data.observer_ids or None,
        due_date=data.due_date,
        amount=data.amount,
        title=data.title,
        description=data.description,
    )
    db.commit()
    reloaded = _task_query(db).filter(models.Task.id == task.id).first()
    if not _can_view(reloaded, actor):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "Нет доступа к связанной задаче"
        )
    return _to_out(reloaded, _unread_for(db, reloaded, actor.id))


@router.post("/api/orders/{order_id}/reject")
def reject_order_endpoint(
    order_id: int,
    data: OrderRejectIn = Body(default_factory=OrderRejectIn),
    db: Session = Depends(get_db),
    _actor: models.User = Depends(_require_order_manager),
):
    order = _get_order(db, order_id)
    if (
        db.query(models.Task.id)
        .filter(models.Task.order_id == order.id)
        .first()
        is not None
    ):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "По заявке уже создана задача — отклоните или удалите задачу, а не заявку.",
        )
    order.rejected_at = utc_now() if data.rejected else None
    db.commit()
    return serialize_order(_get_order(db, order_id))


@router.delete("/api/orders/{order_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_order_endpoint(
    order_id: int,
    db: Session = Depends(get_db),
    _actor: models.User = Depends(_require_order_manager),
):
    order = _get_order(db, order_id)
    if (
        db.query(models.Task.id)
        .filter(models.Task.order_id == order.id)
        .first()
        is not None
    ):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "По заявке есть задача. Сначала удалите задачу, затем заявку.",
        )
    db.query(models.OfferJob).filter(
        models.OfferJob.order_id == order.id
    ).delete(synchronize_session=False)
    db.delete(order)
    db.commit()
    return None


@router.post("/api/tasks/{task_id}/suggest-tasks")
def suggest_tasks_for_task(
    task_id: int,
    db: Session = Depends(get_db),
    actor: models.User = Depends(_require_order_manager),
):
    """Suggest 3-5 concrete next subtasks/steps for a Task via configured AI."""
    require_ai(db)
    task = (
        db.query(models.Task)
        .options(
            joinedload(models.Task.client),
            joinedload(models.Task.order),
            joinedload(models.Task.stage),
            joinedload(models.Task.assignees),
            joinedload(models.Task.observers),
        )
        .filter(models.Task.id == task_id)
        .first()
    )
    if task is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Задача не найдена")
    if not _can_view(task, actor):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Нет доступа к этой задаче")

    client = task.client
    order = task.order
    system = (
        "Ты руководитель проектов IT-команды. "
        "По задаче предложи 3–5 конкретных следующих шагов/подзадач для команды. "
        "Язык: русский. Не выдумывай неизвестные договорённости. "
        'Верни только JSON: {"tasks":[{"title":"...","description":"...","due_days":3}]} '
        "title до 120 символов, description до 500, due_days целое 1..14."
    )
    user_payload = json.dumps(
        {
            "task": {
                "title": task.title,
                "description": (task.description or "")[:3000],
                "stage": task.stage.name if task.stage else task.status,
                "amount": str(task.amount) if task.amount is not None else None,
                "due_date": task.due_date.isoformat() if task.due_date else None,
            },
            "client": (
                {
                    "name": client.name,
                    "company": client.company,
                    "industry": client.industry,
                    "notes": (client.notes or "")[:1000],
                }
                if client
                else None
            ),
            "order": (
                {
                    "title": order.title,
                    "description": (order.description or "")[:2500],
                    "analysis": parse_analysis(order),
                }
                if order
                else None
            ),
        },
        ensure_ascii=False,
    )

    raw = chat_completion(
        db, system=system, user=user_payload, temperature=0.3, json_object=True
    )
    try:
        payload = json.loads(raw)
        rows = payload.get("tasks") if isinstance(payload, dict) else None
        if not isinstance(rows, list) or not rows:
            raise ValueError("empty")
    except (ValueError, TypeError, json.JSONDecodeError):
        raise HTTPException(
            502, "ИИ вернул задачи в неожиданном формате"
        ) from None

    suggested = []
    for row in rows[:5]:
        if not isinstance(row, dict):
            continue
        title = str(row.get("title") or "").strip()[:200]
        if not title:
            continue
        description = str(row.get("description") or "").strip()[:2000]
        try:
            due_days = int(row.get("due_days") or 3)
        except (TypeError, ValueError):
            due_days = 3
        due_days = max(1, min(14, due_days))
        suggested.append(
            {"title": title, "description": description, "due_days": due_days}
        )
    if not suggested:
        raise HTTPException(502, "ИИ не предложил ни одной задачи")
    return {"tasks": suggested}


# --- Kwork auto-offer settings & offer submission endpoints ---


@router.get("/api/integrations/kwork")
def get_kwork_settings(
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    return load_kwork_settings(db)


@router.put("/api/integrations/kwork")
def update_kwork_settings(
    data: KworkSettingsIn,
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    return save_kwork_settings(db, data.auto_offer)


def _ai_offer_text(
    db: Session,
    order: models.Order,
    *,
    price: int | None = None,
    days: int | None = None,
) -> str | None:
    from kwork_offer_ai import generate_offer_description

    result = generate_offer_description(
        db,
        order.title or "Проект",
        order.description or "",
        price=price or kwork_suggested_price(order),
        days=days or 3,
    )
    if result.get("ok") and result.get("text"):
        return str(result["text"])
    return None


@router.post("/api/orders/{order_id}/compose-offer")
def compose_offer_endpoint(
    order_id: int,
    use_ai: bool = Query(default=True),
    db: Session = Depends(get_db),
    _actor: models.User = Depends(_require_order_manager),
):
    """Build a source-specific offer draft; prefer AI when configured."""
    order = _get_order(db, order_id)
    kind = order_source_kind(db, order)
    if kind == "kwork":
        project_id = kwork_project_id(order.url)
        connection = kwork_connection(db)
        can_submit = bool(connection and connection.credentials)
        ai_ready = bool(load_ai_config(db).get("configured"))
        suggested_price = kwork_suggested_price(order)
        ai_text = (
            _ai_offer_text(db, order, price=suggested_price, days=3)
            if use_ai and ai_ready
            else None
        )
        text = ai_text or kwork_offer_text(order)
        return {
            "kind": "kwork",
            "title": "Отправить отклик на Kwork",
            "text": text,
            "project_id": project_id,
            "project_url": order.url or None,
            "offer_url": (
                f"https://kwork.ru/new_offer?project={project_id}"
                if project_id
                else None
            ),
            "price": suggested_price,
            "days": 3,
            "can_submit": can_submit,
            "ai_used": bool(ai_text),
            "hint": (
                "Проверьте текст, цену и срок — затем нажмите «Отправить на Kwork». "
                + ("Текст собран с помощью ИИ. " if ai_text else "")
                + (
                    "Отправка через подключённый аккаунт Kwork."
                    if can_submit
                    else "Подключите Kwork в Интеграциях для автоотправки."
                )
            ),
        }
    raise HTTPException(
        422, f"Для источника «{kind}» кнопка отклика пока не настроена"
    )


@router.post("/api/orders/{order_id}/submit-offer")
def submit_offer_endpoint(
    order_id: int,
    data: OfferSubmitIn,
    db: Session = Depends(get_db),
    _actor: models.User = Depends(_require_order_manager),
):
    """Queue a Kwork offer submit job (dual-mode Redis/SQL worker)."""
    order = _get_order(db, order_id)
    if order_source_kind(db, order) != "kwork":
        raise HTTPException(422, "Отправка отклика доступна только для заказов Kwork")
    project_id = kwork_project_id(order.url)
    if not project_id:
        raise HTTPException(422, "В заказе нет ссылки вида kwork.ru/projects/…")
    if order.offer_sent_at is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Отклик по этой заявке уже отправлен"
        )
    connection = kwork_connection(db)
    if not connection or not connection.credentials:
        raise HTTPException(422, "Подключите аккаунт Kwork в Интеграциях")
    try:
        secret = decrypt_secret(connection.credentials, as_http=True)
    except CryptoDecryptError as exc:
        raise HTTPException(422, str(exc)) from exc
    if not secret:
        raise HTTPException(422, "Нет сохранённых учётных данных Kwork")

    try:
        job = create_offer_job(
            db,
            order,
            text=data.text,
            price=data.price,
            days=data.days,
            use_max_price=data.use_max_price,
        )
    except ValueError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            f"Очередь отправки недоступна: {exc}",
        ) from exc
    return {
        **job_payload(job, order),
        "queued": True,
        "message": "Отправка поставлена в очередь",
    }


@router.get("/api/orders/{order_id}/offer-jobs/latest")
def latest_offer_job_endpoint(
    order_id: int,
    db: Session = Depends(get_db),
    _user: models.User = Depends(get_current_user),
):
    order = _get_order(db, order_id)
    job = db.scalar(
        select(models.OfferJob)
        .where(models.OfferJob.order_id == order.id)
        .order_by(models.OfferJob.id.desc())
        .limit(1)
    )
    if job is None:
        return {"id": None, "status": None, "order": serialize_order(order)}
    return job_payload(job, order)


@router.get("/api/orders/{order_id}/offer-jobs/{job_id}")
def get_offer_job_endpoint(
    order_id: int,
    job_id: int,
    db: Session = Depends(get_db),
    _user: models.User = Depends(get_current_user),
):
    order = _get_order(db, order_id)
    job = db.get(models.OfferJob, job_id)
    if job is None or job.order_id != order.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Задача отправки не найдена")
    return job_payload(job, order)


@router.post("/api/orders/{order_id}/mark-offer-sent")
def mark_offer_sent_endpoint(
    order_id: int,
    data: OfferSentMarkIn = Body(default_factory=OfferSentMarkIn),
    db: Session = Depends(get_db),
    _actor: models.User = Depends(_require_order_manager),
):
    """Mark or clear offer-sent status (manual send via Kwork form or external channel)."""
    order = _get_order(db, order_id)
    if data.sent:
        order.offer_sent_at = utc_now()
        order.rejected_at = None
        if data.price is not None:
            order.offer_price = data.price
        if data.days is not None:
            order.offer_days = data.days
        text = (data.text or "").strip()
        if text:
            analysis = parse_analysis(order)
            if isinstance(analysis, dict):
                order.analysis_json = json.dumps(
                    {**analysis, "response_draft": text}, ensure_ascii=False
                )
    else:
        order.offer_sent_at = None
    db.commit()
    return serialize_order(_get_order(db, order_id))
