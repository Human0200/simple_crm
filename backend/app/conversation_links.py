"""Native Client + Task dialog linking, allowlist enrichment, and duplicate dialog cleanup."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from urllib.parse import urlparse

from fastapi import HTTPException
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, joinedload

from . import models


def _naive_utc(dt: datetime | None) -> datetime:
    if dt is None:
        return datetime.min
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def identity(value: str | None) -> str:
    return (
        str(value or "")
        .strip()
        .lower()
        .removeprefix("https://t.me/")
        .removeprefix("http://t.me/")
        .removeprefix("t.me/")
        .lstrip("@")
        .rstrip("/")
    )


def kwork_inbox_url(username: str | None) -> str:
    login = str(username or "").strip().lstrip("@")
    if not login:
        return ""
    if login.startswith(("https://kwork.ru/inbox/", "http://kwork.ru/inbox/")):
        login = login.split("/inbox/", 1)[1].strip("/").split("?", 1)[0]
    if not login:
        return ""
    return f"https://kwork.ru/inbox/{login}"


def kwork_login_from_url(value: str | None) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    if "://" in raw:
        try:
            path = urlparse(raw).path.strip("/")
        except Exception:
            path = ""
        if path.startswith("inbox/"):
            return path.split("/", 1)[1].split("/", 1)[0].strip()
        return ""
    return raw.lstrip("@").strip("/")


def _client_vk_id(client: models.Client) -> str:
    from vk_user_adapter import parse_vk_id

    raw = (client.vk_id or "").strip()
    if raw:
        return parse_vk_id(raw) or raw
    return parse_vk_id(client.vk or "")


def ensure_chat_customer(
    db: Session,
    chat: models.ChannelConversation,
    connection: models.ChannelConnection,
) -> models.Client:
    """Find or create a CRM Client for a dialog peer and link chat.client_id."""
    existing = db.get(models.Client, chat.client_id) if chat.client_id else None
    if existing is not None:
        return existing

    title = (chat.title or "").strip() or f"Клиент {chat.external_id}"
    peer = (chat.external_id or "").strip()
    provider = getattr(connection, "provider", "") or ""
    client: models.Client | None = None

    if provider == "kwork":
        inbox = kwork_inbox_url(title if title and not title.isdigit() else peer)
        if inbox:
            client = db.scalar(
                select(models.Client).where(models.Client.kwork == inbox[:300])
            )
            if client is None:
                norm_inbox = inbox.rstrip("/").lower()
                for row in db.scalars(select(models.Client)):
                    if (row.kwork or "").strip().rstrip("/").lower() == norm_inbox:
                        client = row
                        break
        if client is None and title:
            norm_title = title.strip().lower()
            for row in db.scalars(select(models.Client)):
                if (row.name or "").strip().lower() == norm_title or (
                    row.company or ""
                ).strip().lower() == norm_title:
                    client = row
                    break
        if client is None:
            client = models.Client(name=title[:300], kwork=inbox[:300])
            db.add(client)
            db.flush()
        elif inbox and not (client.kwork or "").strip():
            client.kwork = inbox[:300]
        chat.client_id = client.id
        return client

    if provider in ("telegram", "max", "vk") and peer:
        field = {"telegram": "telegram", "max": "max_id", "vk": "vk_id"}[provider]
        client = db.scalar(
            select(models.Client).where(getattr(models.Client, field) == peer)
        )
        if client is None:
            norm_peer = identity(peer)
            for row in db.scalars(select(models.Client)):
                val = getattr(row, field) or ""
                if norm_peer and identity(val) == norm_peer:
                    client = row
                    break
                if provider == "vk" and _client_vk_id(row) == peer:
                    client = row
                    break
        if client is None:
            client = models.Client(name=title[:300], **{field: peer[:300]})
            db.add(client)
            db.flush()
        elif provider == "vk" and not (client.vk_id or "").strip():
            client.vk_id = peer[:300]
        chat.client_id = client.id
        return client

    client = db.scalar(select(models.Client).where(models.Client.name == title[:300]))
    if client is None:
        client = models.Client(name=title[:300])
        db.add(client)
        db.flush()
    chat.client_id = client.id
    return client


def reconcile(
    db: Session,
    chats: list[models.ChannelConversation] | None = None,
) -> None:
    """Link unlinked conversations to matching Client and single active Task."""
    clients = list(db.scalars(select(models.Client)))
    connections = {
        c.id: c.provider for c in db.scalars(select(models.ChannelConnection))
    }
    active_tasks_by_client: dict[int, list[models.Task]] = {}
    all_tasks = (
        db.query(models.Task)
        .options(joinedload(models.Task.stage))
        .filter(models.Task.client_id.is_not(None))
        .all()
    )
    for task in all_tasks:
        if task.stage is not None and not task.stage.is_final:
            active_tasks_by_client.setdefault(int(task.client_id), []).append(task)

    target_chats = (
        chats
        if chats is not None
        else list(db.scalars(select(models.ChannelConversation)))
    )
    for chat in target_chats:
        provider = connections.get(chat.connection_id)
        if not chat.client_id:
            if provider in ("telegram", "max", "vk"):
                field = {"telegram": "telegram", "max": "max_id", "vk": "vk_id"}[
                    provider
                ]
                peer = identity(chat.external_id)
                matched_clients = []
                for c in clients:
                    val = identity(getattr(c, field))
                    if peer and val == peer:
                        matched_clients.append(c)
                        continue
                    if provider == "vk" and peer and _client_vk_id(c) == peer:
                        matched_clients.append(c)
                if len(matched_clients) == 1:
                    chat.client_id = matched_clients[0].id
            elif provider == "kwork":
                title = (chat.title or "").strip()
                inbox = kwork_inbox_url(title).rstrip("/").lower()
                matched_clients = [
                    c
                    for c in clients
                    if inbox
                    and (c.kwork or "").strip().rstrip("/").lower() == inbox
                ]
                if not matched_clients and title:
                    norm_title = title.lower()
                    matched_clients = [
                        c
                        for c in clients
                        if (c.name or "").strip().lower() == norm_title
                        or (c.company or "").strip().lower() == norm_title
                    ]
                if len(matched_clients) == 1:
                    chat.client_id = matched_clients[0].id

        if chat.client_id and not chat.task_id:
            active_tasks = active_tasks_by_client.get(int(chat.client_id)) or []
            if len(active_tasks) == 1:
                chat.task_id = active_tasks[0].id


def ensure_customer_dialogs(db: Session) -> None:
    """Prepare local dialogs for Client records on enabled single-account channels."""
    from .routers.channels import resolve_write_first_peer

    connections = list(
        db.scalars(
            select(models.ChannelConnection).where(
                models.ChannelConnection.enabled.is_(True)
            )
        )
    )
    clients = list(db.scalars(select(models.Client)))

    for provider in ("telegram", "max", "vk"):
        accounts = [c for c in connections if c.provider == provider and c.credentials]
        if len(accounts) != 1:
            continue
        account = accounts[0]
        field = {"telegram": "telegram", "max": "max_id", "vk": "vk_id"}[provider]
        for client in clients:
            raw_val = str(getattr(client, field, "") or "").strip()
            if not raw_val and provider == "vk":
                raw_val = str(client.vk or "").strip()
            if not raw_val:
                continue
            try:
                peer = resolve_write_first_peer(provider, client)
            except HTTPException:
                continue
            existing = db.scalar(
                select(models.ChannelConversation).where(
                    models.ChannelConversation.connection_id == account.id,
                    models.ChannelConversation.external_id == peer,
                )
            )
            if existing is None:
                db.add(
                    models.ChannelConversation(
                        connection_id=account.id,
                        external_id=peer,
                        title=(client.name or peer)[:300],
                        client_id=client.id,
                    )
                )
                db.flush()

    kwork_accounts = [
        c for c in connections if c.provider == "kwork" and c.credentials
    ]
    if len(kwork_accounts) == 1:
        account = kwork_accounts[0]
        for client in clients:
            login = kwork_login_from_url(client.kwork)
            if not login:
                continue
            existing = db.scalar(
                select(models.ChannelConversation).where(
                    models.ChannelConversation.connection_id == account.id,
                    (
                        (models.ChannelConversation.external_id == login)
                        | (models.ChannelConversation.client_id == client.id)
                    ),
                )
            )
            if existing is None:
                db.add(
                    models.ChannelConversation(
                        connection_id=account.id,
                        external_id=login[:255],
                        title=login[:300],
                        client_id=client.id,
                    )
                )
                db.flush()

    reconcile(db)


def _enrich_vk_ids_from_crm(db: Session, secret: dict) -> dict:
    """Fill empty Client.vk_id from phone lookup and public vk URL."""
    from channel_transport import ChannelError, vk_lookup_phones
    from vk_user_adapter import parse_vk_id, phone_digits, resolve_screen_names

    clients_updated = 0
    pending_phones: list[str] = []
    phone_targets: list[tuple[models.Client, str]] = []
    url_targets: list[tuple[models.Client, str]] = []

    for client in db.scalars(select(models.Client)):
        if not (client.vk_id or "").strip():
            parsed = parse_vk_id(client.vk or "")
            if parsed:
                client.vk_id = parsed
                clients_updated += 1
            elif (client.vk or "").strip():
                url_targets.append((client, client.vk.strip()))
        digits = phone_digits(client.phone or "")
        if len(digits) >= 11 and not (client.vk_id or "").strip():
            pending_phones.append(digits)
            phone_targets.append((client, digits))

    if url_targets:
        try:
            resolved = asyncio.run(
                asyncio.wait_for(
                    resolve_screen_names(secret, [u for _, u in url_targets]),
                    timeout=60,
                )
            )
        except Exception:
            resolved = {}
        for client, url in url_targets:
            vid = resolved.get(url) or parse_vk_id(url)
            if not vid:
                continue
            client.vk_id = vid
            clients_updated += 1

    found = {}
    if pending_phones:
        try:
            found = vk_lookup_phones(secret, pending_phones)
        except ChannelError:
            found = {}
    for client, digits in phone_targets:
        hit = found.get(digits)
        if not hit or (client.vk_id or "").strip():
            continue
        client.vk_id = hit["user_id"]
        if hit.get("link") and not (client.vk or "").strip():
            client.vk = hit["link"]
        clients_updated += 1

    return {
        "clients": clients_updated,
        "checked": len(set(pending_phones)),
        "found": len(found),
    }


def _vk_crm_allowlist(db: Session, connection_id: int | None = None) -> dict:
    from vk_user_adapter import parse_vk_id, phone_digits

    known_query = select(models.ChannelConversation.external_id)
    if connection_id is not None:
        known_query = known_query.where(
            models.ChannelConversation.connection_id == connection_id
        )
    known = list(db.scalars(known_query))

    phones: set[str] = set()
    vk_ids: set[str] = set()
    phone_links: dict[str, dict] = {}
    vk_id_links: dict[str, dict] = {}

    for client in db.scalars(select(models.Client)):
        digits = phone_digits(client.phone or "")
        if len(digits) >= 10:
            phones.add(digits)
            phone_links.setdefault(digits, {"client_id": client.id})
        for raw_vk in (client.vk_id or "", client.vk or ""):
            val = parse_vk_id(raw_vk) or str(raw_vk or "").strip()
            if val and val.lstrip("-").isdigit():
                vk_ids.add(val)
                vk_id_links.setdefault(val, {"client_id": client.id})

    return {
        "known_external_ids": known,
        "allowed_phones": list(phones),
        "allowed_vk_ids": list(vk_ids),
        "phone_links": phone_links,
        "vk_id_links": vk_id_links,
    }


def _enrich_max_ids_from_phones(db: Session, secret: dict) -> dict:
    """Fill empty Client.max_id (and max_url) via MAX search_by_phone."""
    from channel_transport import max_lookup_phones
    from max_user_adapter import phone_digits

    pending_phones: list[str] = []
    targets: list[tuple[models.Client, str, bool, bool]] = []
    clients_updated = 0

    for client in db.scalars(select(models.Client)):
        needs_id = not (client.max_id or "").strip()
        needs_url = not (client.max_url or "").strip()
        if not needs_id and not needs_url:
            continue
        digits = phone_digits(client.phone or "")
        if len(digits) < 11:
            continue
        pending_phones.append(digits)
        targets.append((client, digits, needs_id, needs_url))

    if not pending_phones:
        return {"clients": 0, "checked": 0, "found": 0}

    found = max_lookup_phones(secret, pending_phones)
    for client, digits, needs_id, needs_url in targets:
        hit = found.get(digits)
        if not hit:
            continue
        changed = False
        user_id = str(hit.get("user_id") or "").strip()
        if needs_id and user_id:
            client.max_id = user_id
            changed = True
        if needs_url and hit.get("link"):
            client.max_url = hit["link"]
            changed = True
        if changed:
            clients_updated += 1

    return {
        "clients": clients_updated,
        "checked": len(set(pending_phones)),
        "found": len(found),
    }


def _max_crm_allowlist(db: Session, connection_id: int | None = None) -> dict:
    """Dialogs to sync: existing chats + peers whose phone/max_id is on a Client."""
    from max_user_adapter import phone_digits

    known_query = select(models.ChannelConversation.external_id)
    if connection_id is not None:
        known_query = known_query.where(
            models.ChannelConversation.connection_id == connection_id
        )
    known = list(db.scalars(known_query))

    phones: set[str] = set()
    max_ids: set[str] = set()
    phone_links: dict[str, dict] = {}
    max_id_links: dict[str, dict] = {}

    for client in db.scalars(select(models.Client)):
        digits = phone_digits(client.phone or "")
        if len(digits) >= 10:
            phones.add(digits)
            phone_links.setdefault(digits, {"client_id": client.id})
        mid = str(client.max_id or "").strip()
        if mid and mid.lstrip("-").isdigit():
            max_ids.add(mid)
            max_id_links.setdefault(mid, {"client_id": client.id})

    return {
        "known_external_ids": known,
        "allowed_phones": list(phones),
        "allowed_max_ids": list(max_ids),
        "phone_links": phone_links,
        "max_id_links": max_id_links,
    }


def _message_count(db: Session, conversation_id: int) -> int:
    return (
        db.scalar(
            select(func.count())
            .select_from(models.ChannelMessage)
            .where(models.ChannelMessage.conversation_id == conversation_id)
        )
        or 0
    )


def _merge_conversation_into(
    db: Session,
    keep: models.ChannelConversation,
    ghost: models.ChannelConversation,
) -> None:
    """Move messages and links from ghost into keep without violating unique constraints, then delete ghost."""
    if keep.id == ghost.id:
        return
    ghost_messages = list(
        db.scalars(
            select(models.ChannelMessage).where(
                models.ChannelMessage.conversation_id == ghost.id
            )
        )
    )
    for message in ghost_messages:
        clash = None
        if message.external_id:
            clash = db.scalar(
                select(models.ChannelMessage).where(
                    models.ChannelMessage.conversation_id == keep.id,
                    models.ChannelMessage.external_id == message.external_id,
                )
            )
        if clash is None and message.client_key:
            clash = db.scalar(
                select(models.ChannelMessage).where(
                    models.ChannelMessage.conversation_id == keep.id,
                    models.ChannelMessage.client_key == message.client_key,
                )
            )
        if clash is not None:
            db.delete(message)
            continue
        message.conversation_id = keep.id
    db.flush()

    if not keep.client_id and ghost.client_id:
        keep.client_id = ghost.client_id
    if not keep.task_id and ghost.task_id:
        keep.task_id = ghost.task_id
    if _naive_utc(ghost.updated_at) > _naive_utc(keep.updated_at):
        keep.updated_at = ghost.updated_at

    db.execute(
        delete(models.ChannelConversationRead).where(
            models.ChannelConversationRead.conversation_id == ghost.id
        )
    )
    db.delete(ghost)
    db.flush()


def _relink_telegram_conversation(
    db: Session,
    chat: models.ChannelConversation,
    peer_id: str,
    title: str | None = None,
) -> models.ChannelConversation:
    """Point a Telegram dialog at the numeric peer_id; merge if that dialog already exists."""
    peer_id = str(peer_id).strip()
    if not peer_id or peer_id == str(chat.external_id):
        if title and not (chat.title or "").strip():
            chat.title = title[:300]
        return chat
    existing = db.scalar(
        select(models.ChannelConversation).where(
            models.ChannelConversation.connection_id == chat.connection_id,
            models.ChannelConversation.external_id == peer_id,
        )
    )
    if existing and existing.id != chat.id:
        _merge_conversation_into(db, existing, chat)
        if title:
            existing.title = title[:300]
        return existing
    chat.external_id = peer_id
    if title:
        chat.title = title[:300]
    db.flush()
    return chat


def _merge_telegram_client_dialogs(db: Session, connection_id: int) -> int:
    """Merge duplicate @username and numeric peer_id dialogs belonging to the same Client."""
    chats = list(
        db.scalars(
            select(models.ChannelConversation).where(
                models.ChannelConversation.connection_id == connection_id
            )
        )
    )
    by_client: dict[int, list[models.ChannelConversation]] = {}
    for chat in chats:
        if chat.client_id:
            by_client.setdefault(int(chat.client_id), []).append(chat)

    merged = 0
    for group in by_client.values():
        if len(group) < 2:
            continue
        counts = {chat.id: _message_count(db, chat.id) for chat in group}
        keep = max(
            group,
            key=lambda c: (
                1 if str(c.external_id or "").lstrip("-").isdigit() else 0,
                counts[c.id],
                1 if c.task_id else 0,
                _naive_utc(c.updated_at),
            ),
        )
        for chat in list(group):
            if chat.id == keep.id:
                continue
            _merge_conversation_into(db, keep, chat)
            merged += 1
        keep = db.get(models.ChannelConversation, keep.id) or keep
        peer = str(keep.external_id or "").strip()
        if keep.client_id and peer and peer.lstrip("-").isdigit():
            client = db.get(models.Client, keep.client_id)
            if client and not (client.telegram or "").strip():
                client.telegram = peer
    return merged


def _prune_ghost_client_dialogs(
    db: Session,
    connection_id: int,
    *,
    provider: str = "max",
) -> int:
    """Drop empty ghost dialogs when a real dialog exists for the same Client on one connection."""
    if provider == "telegram":
        return _merge_telegram_client_dialogs(db, connection_id)

    chats = list(
        db.scalars(
            select(models.ChannelConversation).where(
                models.ChannelConversation.connection_id == connection_id
            )
        )
    )
    by_client: dict[int, list[models.ChannelConversation]] = {}
    for chat in chats:
        if chat.client_id:
            by_client.setdefault(int(chat.client_id), []).append(chat)

    removed = 0
    for group in by_client.values():
        if len(group) < 2:
            continue
        counts = {chat.id: _message_count(db, chat.id) for chat in group}
        keep = max(
            group,
            key=lambda c: (
                counts[c.id],
                1 if c.task_id else 0,
                _naive_utc(c.updated_at),
            ),
        )
        for chat in group:
            if chat.id == keep.id or counts[chat.id] > 0:
                continue
            db.execute(
                delete(models.ChannelConversationRead).where(
                    models.ChannelConversationRead.conversation_id == chat.id
                )
            )
            db.delete(chat)
            removed += 1
        client = db.get(models.Client, keep.client_id) if keep.client_id else None
        peer = str(keep.external_id or "").strip()
        if client and peer:
            if provider == "vk":
                if (client.vk_id or "").strip() != peer:
                    client.vk_id = peer
                    if not (client.vk or "").strip():
                        client.vk = f"https://vk.com/id{peer}"
            else:
                if (client.max_id or "").strip() != peer:
                    client.max_id = peer
                    client.max_url = f"https://max.ru/id{peer}"
    return removed
