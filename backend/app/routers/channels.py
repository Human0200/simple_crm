"""Account connections and omnichannel conversations linked natively to Client and Task."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import secrets
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Literal, Optional
from urllib.parse import urlsplit

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from channel_transport import (
    ChannelError,
    _kwork_client,
    _kwork_ensure_state,
    capabilities,
    execute,
    max_login_qr_poll,
    max_login_qr_start,
    max_login_send_code,
    max_login_sign_in,
    max_login_with_token,
    telegram_login_qr_poll,
    telegram_login_qr_start,
    telegram_login_send_code,
    telegram_login_sign_in,
    validate_credentials,
    vk_ensure_fresh_credentials,
    vk_login_qr_poll,
    vk_login_qr_start,
    vk_login_with_token,
)

from .. import models, ws
from ..auth import get_current_admin, get_current_user
from ..conversation_links import (
    _enrich_max_ids_from_phones,
    _enrich_vk_ids_from_crm,
    _max_crm_allowlist,
    _merge_telegram_client_dialogs,
    _prune_ghost_client_dialogs,
    _relink_telegram_conversation,
    _vk_crm_allowlist,
    ensure_chat_customer,
    reconcile,
)
from ..crypto import CryptoDecryptError, decrypt_secret, encrypt_secret
from ..database import get_db, lock_for_update, utc_now
from ..offer_jobs import load_kwork_settings, maybe_enqueue_kwork_auto_offer
from ..order_ops import (
    OrderCreateData,
    convert_order_to_task,
    emit_workflow_event,
    insert_order,
)
from ..permissions import can_create_task
from ..timeline import add_client_event, add_event
from .sources import matches_source
from .tasks import _can_view, _task_query, _to_out, _unread_for

logger = logging.getLogger("crm.channels")

router = APIRouter(prefix="/api/channels", tags=["channels"])

TELEGRAM_LOGIN_TTL_SECONDS = 15 * 60


def _require_order_manager(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
) -> models.User:
    if not (current_user.is_admin or can_create_task(db, current_user)):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "Недостаточно прав для создания задачи из диалога",
        )
    return current_user


def _get_or_404(db: Session, model_cls, obj_id: int, detail: str = "Объект не найден"):
    row = db.get(model_cls, obj_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail)
    return row


def _naive_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def credentials(item: models.ChannelConnection) -> dict[str, Any]:
    if not item.credentials:
        raise ChannelError("Сессия не подключена.")
    try:
        return decrypt_secret(item.credentials, as_http=True)
    except CryptoDecryptError as exc:
        raise ChannelError(str(exc)) from None


def save_credentials(item: models.ChannelConnection, value: dict[str, Any]) -> None:
    item.credentials = encrypt_secret(value, as_http=True)


def connection_data(item: models.ChannelConnection) -> dict[str, Any]:
    """Serialize ChannelConnection without ever exposing credentials or cursor."""
    return {
        "id": item.id,
        "provider": item.provider,
        "label": item.label,
        "enabled": item.enabled,
        "status": item.status,
        "identity": item.identity,
        "source_id": item.source_id,
        "last_sync_at": item.last_sync_at,
        "last_error": item.last_error,
        "created_at": item.created_at,
        "configured": bool(item.credentials),
        "capabilities": capabilities(item.provider),
    }


def _parse_presence(raw: str | None) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else None
    except (ValueError, TypeError):
        return None


def conversation_data(chat: models.ChannelConversation) -> dict[str, Any]:
    return {
        "id": chat.id,
        "connection_id": chat.connection_id,
        "external_id": chat.external_id,
        "title": chat.title,
        "client_id": chat.client_id,
        "task_id": chat.task_id,
        "presence": _parse_presence(chat.presence_json),
        "updated_at": chat.updated_at,
        "last_read_at": chat.last_read_at,
    }


def message_data(msg: models.ChannelMessage) -> dict[str, Any]:
    return {
        "id": msg.id,
        "conversation_id": msg.conversation_id,
        "external_id": msg.external_id,
        "client_key": msg.client_key,
        "body": msg.body,
        "direction": msg.direction,
        "status": msg.status,
        "sent_at": msg.sent_at,
        "error": msg.error,
    }


def _client_summary(client: models.Client) -> dict[str, Any]:
    return {
        "id": client.id,
        "name": client.name,
        "company": client.company or "",
        "email": client.email or "",
        "phone": client.phone or "",
        "telegram": client.telegram or "",
        "max_id": client.max_id or "",
        "vk_id": client.vk_id or "",
        "kwork": client.kwork or "",
    }


class ConnectionInput(BaseModel):
    provider: Literal["kwork", "telegram", "max", "vk", "fl", "workspace"]
    label: str = Field(min_length=1, max_length=200)


class ConnectionPatch(BaseModel):
    enabled: bool


class CredentialInput(BaseModel):
    data: dict[str, Any] = Field(max_length=10)


class TelegramSendCodeInput(BaseModel):
    api_id: str = Field(min_length=1, max_length=20)
    api_hash: str = Field(min_length=8, max_length=100)
    phone: str = Field(min_length=8, max_length=32)


class TelegramSignInInput(BaseModel):
    code: Optional[str] = Field(default=None, max_length=20)
    password: Optional[str] = Field(default=None, max_length=200)


class TelegramQrStartInput(BaseModel):
    api_id: str = Field(min_length=1, max_length=20)
    api_hash: str = Field(min_length=8, max_length=100)


class TelegramQrPollInput(BaseModel):
    password: Optional[str] = Field(default=None, max_length=200)


class MaxSendCodeInput(BaseModel):
    phone: Optional[str] = Field(default=None, max_length=32)
    resend: bool = False


class MaxSignInInput(BaseModel):
    code: str = Field(min_length=1, max_length=20)


class MaxTokenLoginInput(BaseModel):
    token: str = Field(min_length=20, max_length=20000)
    phone: Optional[str] = Field(default=None, max_length=32)


class MaxQrPollInput(BaseModel):
    password: Optional[str] = Field(default=None, max_length=200)


class VkTokenLoginInput(BaseModel):
    token: str = Field(min_length=20, max_length=20000)


class VkQrPollInput(BaseModel):
    code: Optional[str] = Field(default=None, max_length=12)


class ChatInput(BaseModel):
    connection_id: int
    external_id: str = Field(min_length=1, max_length=255)
    title: str = Field(min_length=1, max_length=500)


class ChatLinks(BaseModel):
    client_id: Optional[int] = None
    task_id: Optional[int] = None


class WriteFirstInput(BaseModel):
    """Start (or reopen) a dialog with a CRM Client and optionally send the first message."""

    model_config = {"str_strip_whitespace": True}

    connection_id: int
    client_id: Optional[int] = None
    task_id: Optional[int] = None
    peer: Optional[str] = Field(default=None, max_length=200)
    body: str = Field(default="", max_length=4000)
    client_key: Optional[str] = Field(
        default=None, min_length=16, max_length=120, pattern=r"^[a-zA-Z0-9_-]+$"
    )


class CreateTaskFromConversationIn(BaseModel):
    funnel_id: Optional[int] = None
    stage_id: Optional[int] = None
    assignee_ids: list[int] = Field(default_factory=list)
    observer_ids: list[int] = Field(default_factory=list)
    amount: Optional[Decimal] = Field(default=None, ge=0)
    title: Optional[str] = Field(default=None, max_length=500)


class Outgoing(BaseModel):
    body: str = Field(min_length=1, max_length=4000)
    client_key: str = Field(
        min_length=16, max_length=120, pattern=r"^[a-zA-Z0-9_-]+$"
    )


def _save_pending_login(item: models.ChannelConnection, payload: dict[str, Any]) -> None:
    kind = payload.get("kind") or "telegram_login"
    ttl = (
        TELEGRAM_LOGIN_TTL_SECONDS
        if kind not in ("telegram_qr", "max_qr", "vk_qr")
        else max(TELEGRAM_LOGIN_TTL_SECONDS, 10 * 60)
    )
    now_utc = datetime.now(timezone.utc)
    wrapped = {
        **payload,
        "kind": kind,
        "expires_at": payload.get("expires_at")
        or (now_utc + timedelta(seconds=ttl)).isoformat(),
        "session_expires_at": (now_utc + timedelta(seconds=ttl)).isoformat(),
    }
    item.cursor = encrypt_secret(wrapped, as_http=True)


def _load_pending_login(
    item: models.ChannelConnection,
    kinds: tuple[str, ...] = ("telegram_login",),
) -> dict[str, Any]:
    if not item.cursor:
        raise HTTPException(409, "Сначала начните вход в аккаунт.")
    try:
        payload = decrypt_secret(item.cursor, as_http=True)
    except CryptoDecryptError:
        raise HTTPException(409, "Сессия входа повреждена. Начните вход заново.") from None
    if payload.get("kind") not in kinds:
        raise HTTPException(409, "Сначала начните вход в аккаунт.")
    expires = payload.get("session_expires_at") or payload.get("expires_at")
    if expires:
        try:
            deadline = datetime.fromisoformat(expires)
            if deadline.tzinfo is None:
                deadline = deadline.replace(tzinfo=timezone.utc)
            if deadline < datetime.now(timezone.utc):
                item.cursor = None
                raise HTTPException(409, "Сессия входа истекла. Начните заново.")
        except ValueError:
            raise HTTPException(
                409, "Сессия входа повреждена. Начните вход заново."
            ) from None
    return payload


def _clear_pending_login(item: models.ChannelConnection) -> None:
    item.cursor = None


def _first_nonempty(*values: str | None) -> str:
    for value in values:
        text = (value or "").strip()
        if text:
            return text
    return ""


def _normalize_write_first_peer(provider: str, peer: str) -> str:
    value = (peer or "").strip()
    if not value:
        raise HTTPException(422, "Укажите аккаунт для сообщения")
    if provider == "telegram":
        return value
    if provider == "max":
        if not value.lstrip("-").isdigit():
            raise HTTPException(422, "Для MAX нужен числовой chat_id / user id")
        return value
    if provider == "vk":
        from vk_user_adapter import parse_vk_id

        parsed = parse_vk_id(value)
        if not parsed:
            raise HTTPException(422, "Для VK укажите числовой id или ссылку vk.com/id…")
        return parsed
    raise HTTPException(
        422, "Написать первым можно через подключение Telegram, MAX или VK"
    )


def resolve_write_first_peer(
    provider: str,
    client: models.Client | None,
    peer: str | None = None,
) -> str:
    explicit = (peer or "").strip()
    if explicit:
        return _normalize_write_first_peer(provider, explicit)
    if provider == "telegram":
        resolved = _first_nonempty(
            client.telegram if client else "",
            client.phone if client else "",
        )
        if not resolved:
            raise HTTPException(
                422,
                "Укажите Telegram (@username / id) или телефон — вручную или в карточке клиента",
            )
        return resolved
    if provider == "max":
        resolved = _first_nonempty(client.max_id if client else "")
        if not resolved:
            raise HTTPException(
                422, "Укажите MAX id вручную или в карточке клиента"
            )
        return _normalize_write_first_peer(provider, resolved)
    if provider == "vk":
        resolved = _first_nonempty(
            client.vk_id if client else "",
            client.vk if client else "",
        )
        if not resolved:
            raise HTTPException(
                422, "Укажите VK id / ссылку вручную или в карточке клиента"
            )
        return _normalize_write_first_peer(provider, resolved)
    raise HTTPException(
        422, "Написать первым можно через подключение Telegram, MAX или VK"
    )


def _broadcast_channel_message(
    db: Session,
    chat: models.ChannelConversation,
    msg: models.ChannelMessage,
) -> None:
    """Broadcast realtime channel_message_received over WebSocket safely from sync code."""
    try:
        if not ws.manager.active:
            return
        recipient_ids: set[int] = {
            int(r[0])
            for r in db.query(models.User.id)
            .filter(models.User.active.is_(True), models.User.is_admin.is_(True))
            .all()
        }
        if chat.task_id:
            task = (
                db.query(models.Task)
                .filter(models.Task.id == chat.task_id)
                .first()
            )
            if task is not None:
                recipient_ids.add(task.creator_id)
                recipient_ids |= {u.id for u in task.assignees}
                recipient_ids |= {u.id for u in task.observers}
        else:
            recipient_ids |= set(ws.manager.active.keys())

        payload = {
            "type": "channel_message_received",
            "conversation_id": chat.id,
            "connection_id": chat.connection_id,
            "message_id": msg.id,
            "client_id": chat.client_id,
            "task_id": chat.task_id,
            "title": chat.title,
            "body": (msg.body or "")[:500],
        }

        async def _send() -> None:
            for uid in recipient_ids:
                if uid in ws.manager.active:
                    await ws.manager.send_to_user(uid, payload)

        try:
            loop = asyncio.get_running_loop()
            loop.create_task(_send())
        except RuntimeError:
            asyncio.run(_send())
    except Exception as exc:
        logger.debug("channel_message_received broadcast skipped: %s", type(exc).__name__)


def _handle_inbound_messages(
    db: Session,
    chat: models.ChannelConversation,
    rows: list[models.ChannelMessage],
) -> None:
    """Write ClientTimelineEvent / TimelineEvent, broadcast WS, and emit workflow event."""
    client = db.get(models.Client, chat.client_id) if chat.client_id else None
    for row in rows:
        preview = (row.body or "").strip()[:500]
        meta = {
            "conversation_id": chat.id,
            "connection_id": chat.connection_id,
            "message_id": row.id,
            "task_id": chat.task_id,
            "client_id": chat.client_id,
        }
        if chat.client_id:
            add_client_event(
                db,
                chat.client_id,
                models.ClientEventType.MESSAGE_RECEIVED,
                f"Входящее сообщение: {chat.title or chat.external_id}"[:250],
                detail=preview,
                meta=meta,
            )
        if chat.task_id:
            add_event(
                db,
                chat.task_id,
                models.TimelineEventType.MESSAGE_RECEIVED,
                f"Входящее сообщение: {chat.title or chat.external_id}"[:250],
                detail=preview,
                meta=meta,
                mirror_to_client=False,
            )
        _broadcast_channel_message(db, chat, row)
        emit_workflow_event(
            db,
            "message_received",
            {
                "conversation_id": chat.id,
                "connection_id": chat.connection_id,
                "message_id": row.id,
                "client_id": chat.client_id,
                "client_name": client.name if client else "",
                "task_id": chat.task_id,
                "title": (row.body or "")[:200],
                "body": (row.body or "")[:2000],
                "event_key": f"channel_msg:{row.id}",
            },
        )


def upsert_chat(
    db: Session,
    connection_id: int,
    data: dict[str, Any],
) -> models.ChannelConversation:
    ext_id = str(data["external_id"])
    item = db.scalar(
        select(models.ChannelConversation).where(
            models.ChannelConversation.connection_id == connection_id,
            models.ChannelConversation.external_id == ext_id,
        )
    )
    if item is None:
        item = models.ChannelConversation(
            connection_id=connection_id,
            external_id=ext_id[:255],
            title=str(data.get("title") or ext_id)[:500],
        )
        try:
            with db.begin_nested():
                db.add(item)
                db.flush()
        except IntegrityError:
            item = db.scalar(
                select(models.ChannelConversation).where(
                    models.ChannelConversation.connection_id == connection_id,
                    models.ChannelConversation.external_id == ext_id,
                )
            )
            if item is None:
                raise
    if data.get("presence"):
        item.presence_json = json.dumps(data["presence"], ensure_ascii=False)
    if data.get("client_id") and not item.client_id:
        item.client_id = int(data["client_id"])

    inbound_rows: list[models.ChannelMessage] = []
    for message in data.get("messages", []):
        mid = str(message["external_id"])
        existing = db.scalar(
            select(models.ChannelMessage).where(
                models.ChannelMessage.conversation_id == item.id,
                models.ChannelMessage.external_id == mid,
            )
        )
        if existing is not None:
            continue
        sent_at = utc_now()
        if message.get("sent_at"):
            try:
                parsed_dt = datetime.fromisoformat(str(message["sent_at"]))
                sent_at = _naive_utc(parsed_dt) or utc_now()
            except (ValueError, TypeError):
                pass
        direction = message.get("direction", "in")
        row = models.ChannelMessage(
            conversation_id=item.id,
            external_id=mid[:255],
            body=str(message.get("body") or "")[:50000],
            direction=direction,
            status="sent" if direction == "out" else "received",
            sent_at=sent_at,
        )
        try:
            with db.begin_nested():
                db.add(row)
                db.flush()
        except IntegrityError:
            continue
        item.updated_at = utc_now()
        if item.task_id:
            task = db.get(models.Task, item.task_id)
            if task is not None:
                task.updated_at = utc_now()
        if direction == "in":
            inbound_rows.append(row)

    reconcile(db, [item])
    if inbound_rows:
        _handle_inbound_messages(db, item, inbound_rows)
    return item


def reconcile_kwork_orders(
    db: Session,
    source_id: int,
    keep_external_ids: set[str],
) -> int:
    """Drop stale Kwork orders that vanished from the exchange.

    Preserves orders linked to a Task, offered/rejected orders, and orders with any OfferJob.
    """
    keep_fps = {
        hashlib.sha256(f"{source_id}:{external_id}".encode("utf-8")).hexdigest()
        for external_id in keep_external_ids
    }
    converted = select(models.Task.order_id).where(models.Task.order_id.is_not(None))
    with_jobs = select(models.OfferJob.order_id).where(
        models.OfferJob.order_id.is_not(None)
    )
    rows = list(
        db.scalars(
            select(models.Order).where(
                models.Order.source_id == source_id,
                models.Order.id.not_in(converted),
                models.Order.offer_sent_at.is_(None),
                models.Order.rejected_at.is_(None),
                models.Order.id.not_in(with_jobs),
            )
        )
    )
    removed = 0
    for order in rows:
        if order.fingerprint in keep_fps:
            continue
        db.execute(
            delete(models.OfferJob).where(models.OfferJob.order_id == order.id)
        )
        db.delete(order)
        removed += 1
    return removed


def sync_connection(connection_id: int, db: Session, check: bool = False) -> dict[str, Any]:
    item = db.scalar(
        lock_for_update(
            select(models.ChannelConnection).where(
                models.ChannelConnection.id == connection_id
            ),
            db,
        )
    )
    if not item:
        raise HTTPException(404, "Подключение не найдено")
    if not item.enabled:
        raise HTTPException(409, "Подключение приостановлено")
    if item.source_id and not check:
        src = _get_or_404(db, models.Source, item.source_id, "Источник не найден")
        if not src.enabled:
            raise HTTPException(409, "Источник приостановлен")

    try:
        secret = credentials(item)
        if item.provider == "vk":
            fresh = vk_ensure_fresh_credentials(secret)
            secret = fresh["credentials"]
            if fresh.get("refreshed"):
                save_credentials(item, validate_credentials("vk", secret))
                if fresh.get("identity"):
                    item.identity = fresh["identity"]
                db.commit()
                item = (
                    db.scalar(
                        lock_for_update(
                            select(models.ChannelConnection).where(
                                models.ChannelConnection.id == connection_id
                            ),
                            db,
                        )
                    )
                    or item
                )
                secret = credentials(item)

        source = (
            _get_or_404(db, models.Source, item.source_id, "Источник не найден")
            if item.source_id
            else None
        )
        max_allow = None
        vk_allow = None
        enriched = None
        if item.provider == "max" and not check:
            try:
                enriched = _enrich_max_ids_from_phones(db, secret)
            except ChannelError:
                enriched = {"clients": 0, "checked": 0, "error": True}
            pruned = _prune_ghost_client_dialogs(db, item.id, provider="max")
            if isinstance(enriched, dict):
                enriched["pruned_dialogs"] = pruned
            max_allow = _max_crm_allowlist(db, item.id)
        if item.provider == "vk" and not check:
            try:
                enriched = _enrich_vk_ids_from_crm(db, secret)
            except ChannelError:
                enriched = {"clients": 0, "checked": 0, "error": True}
            pruned = _prune_ghost_client_dialogs(db, item.id, provider="vk")
            if isinstance(enriched, dict):
                enriched["pruned_dialogs"] = pruned
            vk_allow = _vk_crm_allowlist(db, item.id)
        if item.provider == "telegram" and not check:
            pruned = _prune_ghost_client_dialogs(db, item.id, provider="telegram")
            if pruned:
                enriched = {"pruned_dialogs": pruned}

        result = execute(
            item.provider,
            secret,
            "check" if check else "sync",
            cursor=item.cursor,
            exchange_url=source.url if item.provider == "kwork" and source else None,
            max_offers=(
                source.max_offers if item.provider == "kwork" and source else None
            ),
            known_external_ids=(max_allow or vk_allow or {}).get("known_external_ids"),
            allowed_phones=(max_allow or vk_allow or {}).get("allowed_phones"),
            allowed_max_ids=(max_allow or {}).get("allowed_max_ids"),
            allowed_vk_ids=(vk_allow or {}).get("allowed_vk_ids"),
            phone_links=(max_allow or vk_allow or {}).get("phone_links"),
            max_id_links=(max_allow or {}).get("max_id_links"),
            vk_id_links=(vk_allow or {}).get("vk_id_links"),
        )

        imported = 0
        removed = 0
        rejected = 0
        added_orders: list[models.Order] = []
        if not check:
            for dialog in result.get("dialogs", []):
                chat = upsert_chat(db, item.id, dialog)
                if item.provider in ("max", "vk") and dialog.get("client_id") and not chat.client_id:
                    chat.client_id = int(dialog["client_id"])
            source = (
                db.get(models.Source, item.source_id) if item.source_id else None
            )
            keep_external_ids: set[str] = set()
            for order in result.get("orders", []):
                if source and not matches_source(
                    source, order["title"], order["description"]
                ):
                    rejected += 1
                    continue
                if order.get("external_id"):
                    keep_external_ids.add(str(order["external_id"]))
                created_order, added = insert_order(
                    db,
                    OrderCreateData(
                        title=order["title"],
                        description=order["description"],
                        url=order.get("url") or "",
                        source_id=item.source_id,
                    ),
                    external_id=str(order["external_id"]),
                )
                imported += int(added)
                if added and item.provider == "kwork":
                    added_orders.append(created_order)
            if (
                item.provider == "kwork"
                and item.source_id
                and result.get("orders_snapshot_complete")
            ):
                removed = reconcile_kwork_orders(
                    db, item.source_id, keep_external_ids
                )

        item.identity = result.get("identity", item.identity)
        item.status = "ready"
        item.last_sync_at = utc_now()
        item.last_error = None
        if result.get("cursor") is not None:
            item.cursor = str(result["cursor"])
        if result.get("storage_state") is not None:
            secret = {**secret, "storage_state": result["storage_state"]}
            save_credentials(item, secret)
        if item.source_id:
            source = db.get(models.Source, item.source_id)
            if source is not None:
                source.last_synced_at = utc_now()
                source.last_error = None
        db.commit()

        auto_offers_queued = 0
        if added_orders and item.provider == "kwork" and not check:
            if load_kwork_settings(db).get("auto_offer"):
                for added_order in added_orders:
                    try:
                        res = maybe_enqueue_kwork_auto_offer(db, added_order)
                        if res.get("queued"):
                            auto_offers_queued += 1
                    except Exception:
                        logger.warning(
                            "kwork auto_offer failed order_id=%s",
                            added_order.id,
                            exc_info=True,
                        )

        payload: dict[str, Any] = {
            "connection": connection_data(item),
            "imported": imported,
            "removed": removed,
            "rejected": rejected,
            "dialogs": len(result.get("dialogs", [])),
            "auto_offers_queued": auto_offers_queued,
        }
        if enriched is not None:
            payload["enriched"] = enriched
        return payload
    except ChannelError as exc:
        db.rollback()
        item = _get_or_404(
            db, models.ChannelConnection, connection_id, "Подключение не найдено"
        )
        item.status = "error"
        item.last_error = str(exc)
        if item.source_id:
            src = db.get(models.Source, item.source_id)
            if src is not None:
                src.last_error = str(exc)
        db.commit()
        raise HTTPException(502, str(exc)) from None


# --- Connection endpoints ---


@router.get("/connections")
def list_connections(
    db: Session = Depends(get_db),
    _user: models.User = Depends(get_current_user),
):
    rows = db.scalars(
        select(models.ChannelConnection).order_by(models.ChannelConnection.id)
    ).all()
    return [connection_data(c) for c in rows]


@router.post("/connections", status_code=status.HTTP_201_CREATED)
def create_connection(
    data: ConnectionInput,
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    item = models.ChannelConnection(**data.model_dump())
    if data.provider == "kwork":
        source = models.Source(
            name=data.label,
            kind="kwork",
            url="https://kwork.ru/seller/projects",
            enabled=True,
            include_keywords="",
            exclude_keywords="",
            max_offers=8,
            sync_interval_seconds=90,
        )
        db.add(source)
        db.flush()
        item.source_id = source.id
    if data.provider in ("fl", "workspace"):
        item.status = "external_only"
    db.add(item)
    db.commit()
    db.refresh(item)
    return connection_data(item)


@router.patch("/connections/{connection_id}")
def toggle_connection(
    connection_id: int,
    data: ConnectionPatch,
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    item = _get_or_404(
        db, models.ChannelConnection, connection_id, "Подключение не найдено"
    )
    item.enabled = data.enabled
    if item.source_id:
        src = db.get(models.Source, item.source_id)
        if src is not None:
            src.enabled = data.enabled
    db.commit()
    return connection_data(item)


@router.delete("/connections/{connection_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_connection(
    connection_id: int,
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    item = _get_or_404(
        db, models.ChannelConnection, connection_id, "Подключение не найдено"
    )
    chat_ids = list(
        db.scalars(
            select(models.ChannelConversation.id).where(
                models.ChannelConversation.connection_id == connection_id
            )
        )
    )
    if chat_ids:
        db.execute(
            delete(models.ChannelConversationRead).where(
                models.ChannelConversationRead.conversation_id.in_(chat_ids)
            )
        )
        db.execute(
            delete(models.ChannelMessage).where(
                models.ChannelMessage.conversation_id.in_(chat_ids)
            )
        )
        db.execute(
            delete(models.ChannelConversation).where(
                models.ChannelConversation.id.in_(chat_ids)
            )
        )
        db.flush()
    source_id = item.source_id
    db.delete(item)
    db.flush()
    if source_id:
        db.query(models.Order).filter(models.Order.source_id == source_id).update(
            {models.Order.source_id: None}, synchronize_session=False
        )
        source = db.get(models.Source, source_id)
        if source is not None:
            db.delete(source)
    db.commit()
    return None


@router.put("/connections/{connection_id}/credentials")
def store_credentials(
    connection_id: int,
    data: CredentialInput,
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    item = _get_or_404(
        db, models.ChannelConnection, connection_id, "Подключение не найдено"
    )
    if len(json.dumps(data.data, ensure_ascii=False)) > 500_000:
        raise HTTPException(422, "Сессия превышает 500 КБ.")
    try:
        value = validate_credentials(item.provider, data.data)
    except ChannelError as exc:
        raise HTTPException(422, str(exc)) from None
    save_credentials(item, value)
    item.status = "unverified"
    item.identity = ""
    item.last_error = None
    db.commit()
    return connection_data(item)


@router.delete(
    "/connections/{connection_id}/credentials",
    status_code=status.HTTP_204_NO_CONTENT,
)
def revoke_credentials(
    connection_id: int,
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    item = _get_or_404(
        db, models.ChannelConnection, connection_id, "Подключение не найдено"
    )
    item.credentials = None
    item.status = "needs_login"
    item.identity = ""
    _clear_pending_login(item)
    db.commit()
    return None


@router.post("/connections/{connection_id}/check")
def check_connection(
    connection_id: int,
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    return sync_connection(connection_id, db, check=True)


@router.post("/connections/{connection_id}/sync")
def sync_connection_endpoint(
    connection_id: int,
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    return sync_connection(connection_id, db, check=False)


@router.get("/connections/{connection_id}/files")
def connection_file(
    connection_id: int,
    url: str = Query(..., min_length=20, max_length=2000),
    db: Session = Depends(get_db),
    _user: models.User = Depends(get_current_user),
):
    item = _get_or_404(
        db, models.ChannelConnection, connection_id, "Подключение не найдено"
    )
    if item.provider != "kwork":
        raise HTTPException(422, "Прокси файлов доступен только для Kwork.")
    parsed = urlsplit(url)
    if (
        not url.startswith("https://kwork.ru/files/")
        or parsed.scheme != "https"
        or (parsed.hostname or "").lower() != "kwork.ru"
        or parsed.username
        or parsed.password
        or not parsed.path.startswith("/files/")
        or ".." in parsed.path
    ):
        raise HTTPException(422, "Разрешены только файлы Kwork (https://kwork.ru/files/...).")
    if not item.enabled or not item.credentials:
        raise HTTPException(409, "Подключение недоступно.")
    try:
        secret = credentials(item)
        state, refreshed = _kwork_ensure_state(secret)
        with _kwork_client(state) as client:
            response = client.get(
                url,
                headers={"Accept": "*/*", "Referer": "https://kwork.ru/inbox"},
            )
        if refreshed:
            save_credentials(item, {**secret, "storage_state": state})
            db.commit()
    except ChannelError as exc:
        raise HTTPException(502, str(exc)) from None
    if response.status_code >= 400 or not response.content:
        raise HTTPException(502, "Не удалось получить файл с Kwork.")
    media = (
        (response.headers.get("content-type") or "application/octet-stream")
        .split(";", 1)[0]
        .strip()
        or "application/octet-stream"
    )
    return Response(
        content=response.content,
        media_type=media,
        headers={"Cache-Control": "private, max-age=300"},
    )


# --- Telegram auth endpoints ---


@router.post("/connections/{connection_id}/telegram/send-code")
def telegram_send_code_endpoint(
    connection_id: int,
    data: TelegramSendCodeInput,
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    item = _get_or_404(
        db, models.ChannelConnection, connection_id, "Подключение не найдено"
    )
    if item.provider != "telegram":
        raise HTTPException(422, "Эндпоинт только для Telegram.")
    if not str(data.api_id).isdigit():
        raise HTTPException(422, "API ID должен быть числом.")
    try:
        pending = telegram_login_send_code(
            data.api_id, data.api_hash.strip(), data.phone.strip()
        )
    except ChannelError as exc:
        raise HTTPException(422, str(exc)) from None
    _save_pending_login(item, {**pending, "kind": "telegram_login"})
    item.status = "needs_login"
    item.last_error = None
    db.commit()
    return {
        "connection": connection_data(item),
        "phone": pending["phone"],
        "code_type": pending.get("code_type") or "",
        "needs_password": False,
    }


@router.post("/connections/{connection_id}/telegram/sign-in")
def telegram_sign_in_endpoint(
    connection_id: int,
    data: TelegramSignInInput,
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    item = _get_or_404(
        db, models.ChannelConnection, connection_id, "Подключение не найдено"
    )
    if item.provider != "telegram":
        raise HTTPException(422, "Эндпоинт только для Telegram.")
    code = (data.code or "").strip() or None
    password = data.password or None
    if not code and not password:
        raise HTTPException(422, "Введите код из Telegram или пароль 2FA.")
    pending = _load_pending_login(item, kinds=("telegram_login",))
    try:
        result = telegram_login_sign_in(
            api_id=pending["api_id"],
            api_hash=pending["api_hash"],
            session=pending["session"],
            phone=pending["phone"],
            phone_code_hash=pending["phone_code_hash"],
            code=code,
            password=password,
        )
    except ChannelError as exc:
        raise HTTPException(422, str(exc)) from None
    if result.get("needs_password"):
        _save_pending_login(
            item,
            {
                "kind": "telegram_login",
                "api_id": result["api_id"],
                "api_hash": result["api_hash"],
                "phone": result["phone"],
                "phone_code_hash": result["phone_code_hash"],
                "session": result["session"],
                "code_type": pending.get("code_type") or "",
            },
        )
        item.status = "needs_login"
        db.commit()
        return {
            "connection": connection_data(item),
            "needs_password": True,
            "phone": result["phone"],
        }
    save_credentials(item, validate_credentials("telegram", result["credentials"]))
    _clear_pending_login(item)
    item.status = "unverified"
    item.identity = result.get("identity") or ""
    item.last_error = None
    db.commit()
    return {
        "connection": connection_data(item),
        "needs_password": False,
        "identity": item.identity,
    }


@router.post("/connections/{connection_id}/telegram/qr/start")
def telegram_qr_start_endpoint(
    connection_id: int,
    data: TelegramQrStartInput,
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    item = _get_or_404(
        db, models.ChannelConnection, connection_id, "Подключение не найдено"
    )
    if item.provider != "telegram":
        raise HTTPException(422, "Эндпоинт только для Telegram.")
    if not str(data.api_id).isdigit():
        raise HTTPException(422, "API ID должен быть числом.")
    try:
        pending = telegram_login_qr_start(data.api_id, data.api_hash.strip())
    except ChannelError as exc:
        raise HTTPException(422, str(exc)) from None
    _save_pending_login(
        item,
        {
            "kind": "telegram_qr",
            "api_id": pending["api_id"],
            "api_hash": pending["api_hash"],
            "session": pending["session"],
            "url": pending["url"],
            "expires_at": pending["expires_at"],
        },
    )
    item.status = "needs_login"
    item.last_error = None
    db.commit()
    return {
        "connection": connection_data(item),
        "status": "pending",
        "url": pending["url"],
        "expires_at": pending["expires_at"],
        "qr_svg": pending["qr_svg"],
        "needs_password": False,
    }


@router.post("/connections/{connection_id}/telegram/qr/poll")
def telegram_qr_poll_endpoint(
    connection_id: int,
    data: TelegramQrPollInput,
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    item = _get_or_404(
        db, models.ChannelConnection, connection_id, "Подключение не найдено"
    )
    if item.provider != "telegram":
        raise HTTPException(422, "Эндпоинт только для Telegram.")
    pending = _load_pending_login(item, kinds=("telegram_qr",))
    try:
        result = telegram_login_qr_poll(
            api_id=pending["api_id"],
            api_hash=pending["api_hash"],
            session=pending["session"],
            password=data.password,
        )
    except ChannelError as exc:
        raise HTTPException(422, str(exc)) from None
    if result.get("status") == "pending":
        _save_pending_login(
            item,
            {
                "kind": "telegram_qr",
                "api_id": result["api_id"],
                "api_hash": result["api_hash"],
                "session": result["session"],
                "url": result["url"],
                "expires_at": result["expires_at"],
            },
        )
        db.commit()
        return {
            "connection": connection_data(item),
            "status": "pending",
            "url": result["url"],
            "expires_at": result["expires_at"],
            "qr_svg": result["qr_svg"],
            "needs_password": False,
        }
    if result.get("status") == "needs_password" or result.get("needs_password"):
        _save_pending_login(
            item,
            {
                "kind": "telegram_qr",
                "api_id": result["api_id"],
                "api_hash": result["api_hash"],
                "session": result["session"],
            },
        )
        item.status = "needs_login"
        db.commit()
        return {
            "connection": connection_data(item),
            "status": "needs_password",
            "needs_password": True,
        }
    save_credentials(item, validate_credentials("telegram", result["credentials"]))
    _clear_pending_login(item)
    item.status = "unverified"
    item.identity = result.get("identity") or ""
    item.last_error = None
    db.commit()
    return {
        "connection": connection_data(item),
        "status": "ready",
        "needs_password": False,
        "identity": item.identity,
    }


# --- MAX auth endpoints ---


@router.post("/connections/{connection_id}/max/send-code")
def max_send_code_endpoint(
    connection_id: int,
    data: MaxSendCodeInput,
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    item = _get_or_404(
        db, models.ChannelConnection, connection_id, "Подключение не найдено"
    )
    if item.provider != "max":
        raise HTTPException(422, "Эндпоинт только для MAX.")
    prior = None
    if data.resend:
        prior = _load_pending_login(item, kinds=("max_login",))
        phone = prior.get("phone") or (data.phone or "").strip()
    else:
        phone = (data.phone or "").strip()
    if not phone:
        raise HTTPException(422, "Укажите телефон MAX.")
    try:
        pending = max_login_send_code(
            phone,
            resend=bool(data.resend),
            session_data=(prior or {}).get("session"),
        )
    except ChannelError as exc:
        raise HTTPException(422, str(exc)) from None
    _save_pending_login(
        item,
        {
            "kind": "max_login",
            "phone": pending["phone"],
            "pending_token": pending["pending_token"],
            "session": pending["session"],
            "channel": pending.get("channel"),
            "code_length": pending.get("code_length"),
            "retry_after_ms": pending.get("retry_after_ms"),
        },
    )
    item.status = "needs_login"
    item.last_error = None
    db.commit()
    return {
        "connection": connection_data(item),
        "phone": pending["phone"],
        "channel": pending.get("channel") or "sms_or_push",
        "code_length": pending.get("code_length") or 6,
        "retry_after_ms": pending.get("retry_after_ms") or 60000,
        "requests_left": pending.get("requests_left"),
    }


@router.post("/connections/{connection_id}/max/sign-in")
def max_sign_in_endpoint(
    connection_id: int,
    data: MaxSignInInput,
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    item = _get_or_404(
        db, models.ChannelConnection, connection_id, "Подключение не найдено"
    )
    if item.provider != "max":
        raise HTTPException(422, "Эндпоинт только для MAX.")
    pending = _load_pending_login(item, kinds=("max_login",))
    try:
        result = max_login_sign_in(
            session_data=pending.get("session") or {},
            pending_token=pending.get("pending_token") or "",
            phone=pending.get("phone") or "",
            code=data.code.strip(),
        )
    except ChannelError as exc:
        raise HTTPException(422, str(exc)) from None
    save_credentials(item, validate_credentials("max", result["credentials"]))
    _clear_pending_login(item)
    item.status = "unverified"
    item.identity = result.get("identity") or ""
    item.last_error = None
    db.commit()
    return {"connection": connection_data(item), "identity": item.identity}


@router.post("/connections/{connection_id}/max/token-login")
def max_token_login_endpoint(
    connection_id: int,
    data: MaxTokenLoginInput,
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    item = _get_or_404(
        db, models.ChannelConnection, connection_id, "Подключение не найдено"
    )
    if item.provider != "max":
        raise HTTPException(422, "Эндпоинт только для MAX.")
    try:
        result = max_login_with_token(
            data.token.strip(), phone=(data.phone or "").strip() or None
        )
    except ChannelError as exc:
        raise HTTPException(422, str(exc)) from None
    save_credentials(item, validate_credentials("max", result["credentials"]))
    _clear_pending_login(item)
    item.status = "unverified"
    item.identity = result.get("identity") or ""
    item.last_error = None
    db.commit()
    return {"connection": connection_data(item), "identity": item.identity}


@router.post("/connections/{connection_id}/max/qr/start")
def max_qr_start_endpoint(
    connection_id: int,
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    item = _get_or_404(
        db, models.ChannelConnection, connection_id, "Подключение не найдено"
    )
    if item.provider != "max":
        raise HTTPException(422, "Эндпоинт только для MAX.")
    try:
        pending = max_login_qr_start()
    except ChannelError as exc:
        raise HTTPException(422, str(exc)) from None
    _save_pending_login(
        item,
        {
            "kind": "max_qr",
            "job_id": pending["job_id"],
            "url": pending.get("url"),
        },
    )
    item.status = "needs_login"
    item.last_error = None
    db.commit()
    return {
        "connection": connection_data(item),
        "status": "pending",
        "url": pending.get("url") or "",
        "qr_svg": pending.get("qr_svg") or "",
        "needs_password": False,
        "hint": "Отсканируйте QR в приложении MAX: Настройки → Устройства / вход с другого устройства.",
    }


@router.post("/connections/{connection_id}/max/qr/poll")
def max_qr_poll_endpoint(
    connection_id: int,
    data: MaxQrPollInput,
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    item = _get_or_404(
        db, models.ChannelConnection, connection_id, "Подключение не найдено"
    )
    if item.provider != "max":
        raise HTTPException(422, "Эндпоинт только для MAX.")
    pending = _load_pending_login(item, kinds=("max_qr",))
    try:
        result = max_login_qr_poll(
            pending.get("job_id") or "", password=data.password
        )
    except ChannelError as exc:
        raise HTTPException(422, str(exc)) from None
    if result.get("status") == "pending":
        _save_pending_login(
            item,
            {
                "kind": "max_qr",
                "job_id": result.get("job_id") or pending.get("job_id"),
                "url": result.get("url") or pending.get("url"),
            },
        )
        db.commit()
        return {
            "connection": connection_data(item),
            "status": "pending",
            "url": result.get("url") or pending.get("url") or "",
            "qr_svg": result.get("qr_svg") or "",
            "needs_password": False,
        }
    if result.get("status") == "needs_password" or result.get("needs_password"):
        _save_pending_login(
            item,
            {
                "kind": "max_qr",
                "job_id": result.get("job_id") or pending.get("job_id"),
            },
        )
        item.status = "needs_login"
        db.commit()
        return {
            "connection": connection_data(item),
            "status": "needs_password",
            "needs_password": True,
        }
    save_credentials(item, validate_credentials("max", result["credentials"]))
    _clear_pending_login(item)
    item.status = "unverified"
    item.identity = result.get("identity") or ""
    item.last_error = None
    db.commit()
    return {
        "connection": connection_data(item),
        "status": "ready",
        "identity": item.identity,
        "needs_password": False,
    }


# --- VK auth endpoints ---


@router.post("/connections/{connection_id}/vk/token-login")
def vk_token_login_endpoint(
    connection_id: int,
    data: VkTokenLoginInput,
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    item = _get_or_404(
        db, models.ChannelConnection, connection_id, "Подключение не найдено"
    )
    if item.provider != "vk":
        raise HTTPException(422, "Эндпоинт только для VK.")
    try:
        result = vk_login_with_token(data.token.strip())
    except ChannelError as exc:
        raise HTTPException(422, str(exc)) from None
    save_credentials(item, validate_credentials("vk", result["credentials"]))
    _clear_pending_login(item)
    item.status = "unverified"
    item.identity = result.get("identity") or ""
    item.last_error = None
    db.commit()
    return {"connection": connection_data(item), "identity": item.identity}


@router.post("/connections/{connection_id}/vk/qr/start")
def vk_qr_start_endpoint(
    connection_id: int,
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    item = _get_or_404(
        db, models.ChannelConnection, connection_id, "Подключение не найдено"
    )
    if item.provider != "vk":
        raise HTTPException(422, "Эндпоинт только для VK.")
    try:
        pending = vk_login_qr_start()
    except ChannelError as exc:
        raise HTTPException(422, str(exc)) from None
    _save_pending_login(
        item,
        {
            "kind": "vk_qr",
            "job_id": pending["job_id"],
            "url": pending.get("url"),
        },
    )
    item.status = "needs_login"
    item.last_error = None
    db.commit()
    return {
        "connection": connection_data(item),
        "status": pending.get("status") or "pending",
        "url": pending.get("url") or "",
        "qr_svg": pending.get("qr_svg") or "",
        "qr_png": pending.get("qr_png") or "",
        "needs_code": bool(pending.get("needs_code")),
        "kate_oauth_url": pending.get("kate_oauth_url") or "",
        "hint": "Отсканируйте QR в приложении VK на телефоне (камера / «входы»).",
    }


@router.post("/connections/{connection_id}/vk/qr/poll")
def vk_qr_poll_endpoint(
    connection_id: int,
    data: VkQrPollInput,
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    item = _get_or_404(
        db, models.ChannelConnection, connection_id, "Подключение не найдено"
    )
    if item.provider != "vk":
        raise HTTPException(422, "Эндпоинт только для VK.")
    pending = _load_pending_login(item, kinds=("vk_qr",))
    try:
        result = vk_login_qr_poll(pending.get("job_id") or "", code=data.code)
    except ChannelError as exc:
        raise HTTPException(422, str(exc)) from None
    if (
        result.get("status") in ("pending", "awaiting_confirm", "needs_code")
        or result.get("needs_code")
        or result.get("awaiting_confirm")
    ):
        _save_pending_login(
            item,
            {
                "kind": "vk_qr",
                "job_id": result.get("job_id") or pending.get("job_id"),
                "url": result.get("url") or pending.get("url"),
            },
        )
        item.status = "needs_login"
        db.commit()
        state = result.get("status") or "pending"
        if result.get("needs_code"):
            state = "needs_code"
        elif result.get("awaiting_confirm") and state == "pending":
            state = "awaiting_confirm"
        return {
            "connection": connection_data(item),
            "status": state,
            "url": result.get("url") or pending.get("url") or "",
            "qr_svg": result.get("qr_svg") or "",
            "qr_png": result.get("qr_png") or "",
            "needs_code": bool(result.get("needs_code")),
            "awaiting_confirm": bool(
                result.get("awaiting_confirm") or result.get("needs_code")
            ),
            "kate_oauth_url": result.get("kate_oauth_url") or "",
            "hint": result.get("hint") or "",
        }
    save_credentials(item, validate_credentials("vk", result["credentials"]))
    _clear_pending_login(item)
    item.status = "unverified"
    item.identity = result.get("identity") or ""
    item.last_error = None
    db.commit()
    return {
        "connection": connection_data(item),
        "status": "ready",
        "identity": item.identity,
        "needs_code": False,
    }


# --- Conversation endpoints ---


@router.get("/conversations")
def list_conversations(
    q: str = Query("", max_length=200),
    before_id: Optional[int] = Query(None, ge=1),
    limit: int = Query(200, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    rows = select(models.ChannelConversation)
    if q.strip():
        rows = rows.where(
            models.ChannelConversation.title.icontains(q.strip(), autoescape=True)
        )
    if before_id:
        cursor = _get_or_404(
            db, models.ChannelConversation, before_id, "Диалог не найден"
        )
        rows = rows.where(
            or_(
                models.ChannelConversation.updated_at < cursor.updated_at,
                and_(
                    models.ChannelConversation.updated_at == cursor.updated_at,
                    models.ChannelConversation.id < cursor.id,
                ),
            )
        )
    result = []
    for c in db.scalars(
        rows.order_by(
            models.ChannelConversation.updated_at.desc(),
            models.ChannelConversation.id.desc(),
        ).limit(limit)
    ):
        receipt = db.get(models.ChannelConversationRead, (c.id, current_user.id))
        unread_q = select(func.count(models.ChannelMessage.id)).where(
            models.ChannelMessage.conversation_id == c.id,
            models.ChannelMessage.direction == "in",
            models.ChannelMessage.id > (receipt.last_message_id if receipt else 0),
        )
        result.append(
            {
                **conversation_data(c),
                "last_read_at": receipt.read_at if receipt else None,
                "last_read_message_id": receipt.last_message_id if receipt else 0,
                "unread": db.scalar(unread_q) or 0,
            }
        )
    return result


@router.post("/conversations", status_code=status.HTTP_201_CREATED)
def create_conversation(
    data: ChatInput,
    db: Session = Depends(get_db),
    _user: models.User = Depends(get_current_user),
):
    item = db.scalar(
        lock_for_update(
            select(models.ChannelConnection).where(
                models.ChannelConnection.id == data.connection_id
            ),
            db,
        )
    )
    if not item:
        raise HTTPException(404, "Подключение не найдено")
    if item.provider == "max" and not data.external_id.lstrip("-").isdigit():
        raise HTTPException(422, "MAX требует числовой ID диалога.")
    chat = upsert_chat(db, item.id, data.model_dump())
    db.commit()
    return conversation_data(chat)


@router.patch("/conversations/{conversation_id}")
def link_conversation(
    conversation_id: int,
    data: ChatLinks,
    db: Session = Depends(get_db),
    _user: models.User = Depends(get_current_user),
):
    chat = _get_or_404(
        db, models.ChannelConversation, conversation_id, "Диалог не найден"
    )
    changes = data.model_dump(exclude_unset=True)
    if "client_id" in changes:
        if changes["client_id"] is not None:
            _get_or_404(db, models.Client, changes["client_id"], "Клиент не найден")
        chat.client_id = changes["client_id"]
    if "task_id" in changes:
        if changes["task_id"] is not None:
            task = _get_or_404(
                db, models.Task, changes["task_id"], "Задача не найдена"
            )
            if chat.client_id and task.client_id and task.client_id != chat.client_id:
                raise HTTPException(422, "Задача относится к другому клиенту.")
        chat.task_id = changes["task_id"]
    db.commit()
    return conversation_data(chat)


@router.post("/conversations/write-first")
def write_first(
    data: WriteFirstInput,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """Create/link a dialog from a CRM Client and optionally send the first message."""
    if data.client_id is None and not (data.peer or "").strip():
        raise HTTPException(422, "Укажите клиента или аккаунт получателя")
    connection = db.scalar(
        lock_for_update(
            select(models.ChannelConnection).where(
                models.ChannelConnection.id == data.connection_id
            ),
            db,
        )
    )
    if not connection:
        raise HTTPException(404, "Подключение не найдено")
    if not connection.enabled:
        raise HTTPException(409, "Подключение приостановлено")
    if not capabilities(connection.provider)["send"]:
        raise HTTPException(
            422, "Отправка сообщений этой площадке ещё не поддерживается"
        )
    client = (
        _get_or_404(db, models.Client, data.client_id, "Клиент не найден")
        if data.client_id is not None
        else None
    )
    if data.task_id is not None:
        task = _get_or_404(db, models.Task, data.task_id, "Задача не найдена")
        if client and task.client_id and task.client_id != client.id:
            raise HTTPException(422, "Задача относится к другому клиенту")
    peer = resolve_write_first_peer(connection.provider, client, data.peer)
    title = _first_nonempty(client.name if client else "", peer)[:300]
    if connection.provider == "telegram":
        try:
            secret = credentials(connection)
            resolved = execute("telegram", secret, "resolve", peer)
            if not resolved.get("is_person"):
                raise HTTPException(
                    422,
                    "Написать первым можно только личному аккаунту Telegram, не боту или каналу",
                )
            if peer.lstrip("-").isdigit():
                peer = str(resolved.get("peer_id") or peer)
            title = str(resolved.get("title") or title)[:300]
        except ChannelError:
            pass
    chat = upsert_chat(db, connection.id, {"external_id": peer, "title": title})
    if client is not None:
        chat.client_id = client.id
    if data.task_id is not None:
        chat.task_id = data.task_id
    db.commit()

    message = None
    body = (data.body or "").strip()
    if body:
        key = data.client_key or secrets.token_urlsafe(18)
        message = send_message(
            chat.id, Outgoing(body=body, client_key=key), db, current_user
        )
        chat = _get_or_404(db, models.ChannelConversation, chat.id, "Диалог не найден")
    return {"conversation": conversation_data(chat), "message": message, "peer": peer}


def _create_task_from_conversation_impl(
    conversation_id: int,
    payload: CreateTaskFromConversationIn | None,
    db: Session,
    current_user: models.User,
) -> dict[str, Any]:
    chat = _get_or_404(
        db, models.ChannelConversation, conversation_id, "Диалог не найден"
    )
    connection = _get_or_404(
        db, models.ChannelConnection, chat.connection_id, "Подключение не найдено"
    )
    client = ensure_chat_customer(db, chat, connection)

    if chat.task_id:
        existing_task = (
            _task_query(db).filter(models.Task.id == chat.task_id).first()
        )
        if existing_task is not None:
            if not _can_view(existing_task, current_user):
                raise HTTPException(
                    status.HTTP_403_FORBIDDEN, "Нет доступа к связанной задаче"
                )
            if existing_task.client_id is None:
                existing_task.client_id = client.id
            db.commit()
            task_out = _to_out(
                existing_task, _unread_for(db, existing_task, current_user.id)
            ).model_dump(mode="json")
            return {
                "task": task_out,
                "client": _client_summary(client),
                "conversation": conversation_data(chat),
                "created": False,
            }

    recent = list(
        db.scalars(
            select(models.ChannelMessage)
            .where(models.ChannelMessage.conversation_id == conversation_id)
            .order_by(models.ChannelMessage.id.desc())
            .limit(40)
        )
    )
    recent.reverse()
    lines = []
    for msg in recent:
        who = "Клиент" if msg.direction == "in" else "Мы"
        body = (msg.body or "").strip()
        if body:
            lines.append(f"{who}: {body}")

    opts = payload or CreateTaskFromConversationIn()
    title = (
        (opts.title or "").strip()
        or (chat.title or f"Диалог #{chat.id}").strip()
        or f"Диалог #{chat.id}"
    )[:500]
    description = (
        "\n\n".join(lines)[:50000]
        if lines
        else f"Входящий диалог {connection.provider}: {title}"
    )

    order, _ = insert_order(
        db,
        OrderCreateData(
            title=title,
            description=description,
            url="",
            source_id=connection.source_id,
        ),
        external_id=f"conversation:{chat.id}",
    )
    task, created = convert_order_to_task(
        db,
        order,
        current_user,
        funnel_id=opts.funnel_id,
        stage_id=opts.stage_id,
        client_id=client.id,
        assignee_ids=opts.assignee_ids,
        observer_ids=opts.observer_ids,
        amount=opts.amount,
        title=opts.title,
    )
    if not created and not _can_view(task, current_user):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "Нет доступа к связанной задаче"
        )
    chat.task_id = task.id
    chat.client_id = client.id
    db.commit()

    loaded_task = _task_query(db).filter(models.Task.id == task.id).one()
    task_out = _to_out(
        loaded_task, _unread_for(db, loaded_task, current_user.id)
    ).model_dump(mode="json")
    return {
        "task": task_out,
        "client": _client_summary(client),
        "conversation": conversation_data(chat),
        "created": created,
    }


@router.post("/conversations/{conversation_id}/create-task")
def create_task_from_conversation(
    conversation_id: int,
    payload: Optional[CreateTaskFromConversationIn] = Body(default=None),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(_require_order_manager),
):
    return _create_task_from_conversation_impl(
        conversation_id, payload, db, current_user
    )


@router.post("/conversations/{conversation_id}/create-lead")
def create_lead_from_conversation_alias(
    conversation_id: int,
    payload: Optional[CreateTaskFromConversationIn] = Body(default=None),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(_require_order_manager),
):
    """Compatibility alias for create-task."""
    return _create_task_from_conversation_impl(
        conversation_id, payload, db, current_user
    )


def _mark_conversation_read(
    db: Session,
    chat_id: int,
    user_id: int,
    through_id: int | None = None,
) -> None:
    chat = db.scalar(
        lock_for_update(
            select(models.ChannelConversation).where(
                models.ChannelConversation.id == chat_id
            ),
            db,
        )
    )
    if chat is None:
        raise HTTPException(404, "Диалог не найден")
    if through_id is not None:
        message = _get_or_404(
            db, models.ChannelMessage, through_id, "Сообщение не найдено"
        )
        if message.conversation_id != chat_id:
            raise HTTPException(422, "Сообщение относится к другому диалогу")
        watermark = message.id
    else:
        watermark = (
            db.scalar(
                select(func.max(models.ChannelMessage.id)).where(
                    models.ChannelMessage.conversation_id == chat_id
                )
            )
            or 0
        )
    receipt = db.get(models.ChannelConversationRead, (chat_id, user_id))
    if receipt is None:
        db.add(
            models.ChannelConversationRead(
                conversation_id=chat_id,
                user_id=user_id,
                last_message_id=watermark,
                read_at=utc_now(),
            )
        )
    else:
        receipt.last_message_id = max(receipt.last_message_id, watermark)
        receipt.read_at = utc_now()


@router.post(
    "/conversations/{conversation_id}/read",
    status_code=status.HTTP_204_NO_CONTENT,
)
def read_conversation(
    conversation_id: int,
    through_id: Optional[int] = Query(None, ge=1),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    _mark_conversation_read(db, conversation_id, current_user.id, through_id)
    db.commit()
    return None


@router.post("/conversations/read-all", status_code=status.HTTP_200_OK)
def read_all_conversations(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    count = 0
    for chat_id in db.scalars(select(models.ChannelConversation.id)):
        _mark_conversation_read(db, chat_id, current_user.id)
        count += 1
    db.commit()
    return {"read": count}


@router.post("/conversations/{conversation_id}/presence")
def refresh_presence(
    conversation_id: int,
    db: Session = Depends(get_db),
    _user: models.User = Depends(get_current_user),
):
    chat = _get_or_404(
        db, models.ChannelConversation, conversation_id, "Диалог не найден"
    )
    connection = _get_or_404(
        db, models.ChannelConnection, chat.connection_id, "Подключение не найдено"
    )
    if connection.provider != "telegram":
        return {"state": "unavailable"}
    if not connection.enabled:
        raise HTTPException(409, "Подключение приостановлено")
    try:
        presence = execute(
            "telegram", credentials(connection), "presence", chat.external_id
        )["presence"]
        chat.presence_json = json.dumps(presence, ensure_ascii=False)
    except ChannelError as exc:
        raise HTTPException(502, str(exc)) from None
    db.commit()
    return presence


@router.get("/conversations/{conversation_id}/messages")
def list_messages(
    conversation_id: int,
    before_id: Optional[int] = Query(None, ge=1),
    limit: int = Query(100, ge=1, le=200),
    q: str = Query("", max_length=200),
    db: Session = Depends(get_db),
    _user: models.User = Depends(get_current_user),
):
    _get_or_404(
        db, models.ChannelConversation, conversation_id, "Диалог не найден"
    )
    query = select(models.ChannelMessage).where(
        models.ChannelMessage.conversation_id == conversation_id
    )
    if before_id:
        query = query.where(models.ChannelMessage.id < before_id)
    if q.strip():
        query = query.where(
            models.ChannelMessage.body.icontains(q.strip(), autoescape=True)
        )
    rows = list(
        db.scalars(
            query.order_by(models.ChannelMessage.id.desc()).limit(limit)
        )
    )
    rows.reverse()
    return [message_data(m) for m in rows]


@router.post("/conversations/{conversation_id}/messages")
def send_message(
    conversation_id: int,
    data: Outgoing,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    chat = _get_or_404(
        db, models.ChannelConversation, conversation_id, "Диалог не найден"
    )
    connection = _get_or_404(
        db, models.ChannelConnection, chat.connection_id, "Подключение не найдено"
    )
    existing = db.scalar(
        select(models.ChannelMessage).where(
            models.ChannelMessage.conversation_id == conversation_id,
            models.ChannelMessage.client_key == data.client_key,
        )
    )
    if existing is not None:
        return message_data(existing)
    if not connection.enabled:
        raise HTTPException(409, "Подключение приостановлено")
    if not capabilities(connection.provider)["send"]:
        raise HTTPException(
            422, "Отправка сообщений этой площадке ещё не поддерживается."
        )
    try:
        secret = credentials(connection)
    except ChannelError as exc:
        raise HTTPException(409, str(exc)) from None

    item = models.ChannelMessage(
        conversation_id=conversation_id,
        body=data.body,
        direction="out",
        status="pending",
        client_key=data.client_key,
        sent_at=utc_now(),
    )
    db.add(item)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.scalar(
            select(models.ChannelMessage).where(
                models.ChannelMessage.conversation_id == conversation_id,
                models.ChannelMessage.client_key == data.client_key,
            )
        )
        if existing is not None:
            return message_data(existing)
        raise

    try:
        result = execute(
            connection.provider,
            secret,
            "send",
            chat.external_id,
            {"text": data.body, "key": f"{connection.id}:{data.client_key}"},
        )
        item.external_id = str(result["external_id"])[:255]
        item.status = "sent"
        chat.updated_at = utc_now()
        if connection.provider == "telegram" and result.get("peer_id"):
            chat = _relink_telegram_conversation(
                db, chat, str(result["peer_id"]), result.get("title")
            )
            item.conversation_id = chat.id
            if chat.client_id:
                _merge_telegram_client_dialogs(db, connection.id)
        if chat.task_id:
            task = db.get(models.Task, chat.task_id)
            if task is not None:
                task.updated_at = utc_now()
        if result.get("storage_state") is not None:
            save_credentials(
                connection, {**secret, "storage_state": result["storage_state"]}
            )
        if chat.client_id:
            add_client_event(
                db,
                chat.client_id,
                models.ClientEventType.MESSAGE_SENT,
                f"Исходящее сообщение: {chat.title or chat.external_id}"[:250],
                actor_id=current_user.id,
                detail=data.body[:500],
                meta={"conversation_id": chat.id, "message_id": item.id},
            )
        if chat.task_id:
            add_event(
                db,
                chat.task_id,
                models.TimelineEventType.MESSAGE_SENT,
                f"Исходящее сообщение: {chat.title or chat.external_id}"[:250],
                actor_id=current_user.id,
                detail=data.body[:500],
                meta={"conversation_id": chat.id, "message_id": item.id},
                mirror_to_client=False,
            )
    except ChannelError as exc:
        item.status = "unknown"
        item.error = str(exc)

    delivered_external_id = item.external_id
    target_conversation_id = item.conversation_id
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        imported = (
            db.scalar(
                select(models.ChannelMessage).where(
                    models.ChannelMessage.conversation_id == target_conversation_id,
                    models.ChannelMessage.external_id == delivered_external_id,
                )
            )
            if delivered_external_id
            else None
        )
        pending = db.scalar(
            select(models.ChannelMessage).where(
                models.ChannelMessage.conversation_id == target_conversation_id,
                models.ChannelMessage.client_key == data.client_key,
            )
        )
        if imported is None or pending is None:
            raise HTTPException(
                409, "История изменилась. Обновите диалог перед повтором."
            ) from None
        db.delete(pending)
        db.flush()
        imported.client_key = data.client_key
        db.commit()
        item = imported
    return message_data(item)
