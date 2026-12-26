"""Sources CRUD, SSRF-safe RSS/Telegram/MAX sync, and AI integration settings routes."""
from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from html import unescape
from typing import Literal, Optional
from urllib.parse import parse_qsl, urlencode, urlparse, urlsplit, urlunparse, urlunsplit

import feedparser
import httpx
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models
from ..ai_service import (
    AISettingsIn,
    public_ai_settings,
    save_ai_config,
    test_ai_provider,
)
from ..auth import get_current_admin, get_current_user
from ..database import get_db, utc_now
from ..order_ops import OrderCreateData, insert_order

router = APIRouter(tags=["sources", "ai"])

MAX_RSS_BYTES = 2_000_000


class SourceCreateIn(BaseModel):
    model_config = {"str_strip_whitespace": True}

    name: str = Field(min_length=1, max_length=200)
    url: str = Field(max_length=2000)
    kind: Literal["rss", "telegram", "max", "kwork"] = "rss"
    enabled: bool = True
    include_keywords: str = Field(default="", max_length=2000)
    exclude_keywords: str = Field(default="", max_length=2000)
    max_offers: int = Field(default=8, ge=1, le=200)
    sync_interval_seconds: int = Field(default=90, ge=30, le=3600)


class SourceUpdateIn(BaseModel):
    model_config = {"str_strip_whitespace": True, "extra": "forbid"}

    name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    url: Optional[str] = Field(default=None, max_length=2000)
    kind: Optional[Literal["rss", "telegram", "max", "kwork"]] = None
    enabled: Optional[bool] = None
    include_keywords: Optional[str] = Field(default=None, max_length=2000)
    exclude_keywords: Optional[str] = Field(default=None, max_length=2000)
    max_offers: Optional[int] = Field(default=None, ge=1, le=200)
    sync_interval_seconds: Optional[int] = Field(default=None, ge=30, le=3600)


def serialize_source(source: models.Source) -> dict:
    return {
        "id": source.id,
        "name": source.name,
        "kind": source.kind,
        "url": source.url,
        "enabled": source.enabled,
        "include_keywords": source.include_keywords,
        "exclude_keywords": source.exclude_keywords,
        "max_offers": source.max_offers,
        "sync_interval_seconds": source.sync_interval_seconds,
        "last_synced_at": source.last_synced_at,
        "last_error": source.last_error,
        "created_at": source.created_at,
    }


def _is_public_ip(raw_ip: str) -> bool:
    addr = ipaddress.ip_address(raw_ip)
    return bool(
        addr.is_global
        and not addr.is_private
        and not addr.is_loopback
        and not addr.is_link_local
        and not addr.is_multicast
        and not addr.is_reserved
        and not addr.is_unspecified
    )


def _resolve_public_addresses(url: str) -> tuple[object, list[str]]:
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        raise HTTPException(
            422, "Нужен публичный HTTP(S) URL без учётных данных"
        ) from None
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise HTTPException(
            422, "Нужен публичный HTTP(S) URL без учётных данных"
        )
    try:
        ipaddress.ip_address(parsed.hostname)
    except ValueError:
        pass
    else:
        if not _is_public_ip(parsed.hostname):
            raise HTTPException(422, "Внутренние и служебные адреса запрещены")
        return parsed, [parsed.hostname]
    effective_port = port or (443 if parsed.scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(parsed.hostname, effective_port)
    except OSError:
        raise HTTPException(422, "Не удалось разрешить адрес источника") from None
    addresses = [info[4][0] for info in infos]
    if not addresses or any(not _is_public_ip(ip) for ip in addresses):
        raise HTTPException(422, "Внутренние и служебные адреса запрещены")
    return parsed, addresses


def public_url(url: str) -> str:
    """Validate that a URL is HTTP(S) and resolves exclusively to public IPs."""
    _resolve_public_addresses(url)
    return url


def pinned_source_url(url: str) -> tuple[str, str, str]:
    """Pin the validated IP address so DNS rebinding cannot target private networks."""
    parsed, addresses = _resolve_public_addresses(url)
    address = addresses[0]
    host = f"[{address}]" if ":" in address else address
    if parsed.port:
        host += f":{parsed.port}"
    pinned = urlunsplit((parsed.scheme, host, parsed.path, parsed.query, ""))
    return pinned, parsed.netloc, parsed.hostname


def normalize_kwork_source_url(url: str) -> str:
    """Accept seller bookmark or public Kwork exchange URL with optional filters."""
    raw = (url or "").strip()
    try:
        parsed = urlparse(raw)
    except ValueError as exc:
        raise HTTPException(422, "Некорректный адрес Kwork.") from exc
    host = (parsed.hostname or "").lower()
    if host not in ("kwork.ru", "www.kwork.ru"):
        raise HTTPException(422, "Адрес Kwork должен быть на kwork.ru.")
    path = (parsed.path or "/").rstrip("/") or "/"
    if path == "/seller/projects":
        return "https://kwork.ru/seller/projects"
    if path == "/projects":
        params = [
            (k, v)
            for k, v in parse_qsl(parsed.query, keep_blank_values=False)
            if k.lower() != "page"
        ]
        query = urlencode(params)
        return urlunparse(("https", "kwork.ru", "/projects", "", query, ""))
    raise HTTPException(
        422,
        "Для Kwork укажите https://kwork.ru/projects или ссылку с фильтрами, "
        "например https://kwork.ru/projects?hiring-from=40",
    )


def validate_source_input(data: SourceCreateIn) -> None:
    if data.kind == "kwork":
        data.url = normalize_kwork_source_url(data.url)
    elif data.kind == "rss":
        public_url(data.url)
    elif data.kind == "telegram":
        from telegram_adapter import channel_username

        try:
            channel_username(data.url)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
    elif data.kind == "max":
        from max_adapter import max_chat_id

        try:
            max_chat_id(data.url)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None


def matches_source(source: models.Source, title: str, description: str) -> bool:
    """Case-insensitive HTML-stripped keyword match; exclude overrides include."""
    text = unescape(re.sub(r"<[^>]+>", " ", f"{title} {description}")).casefold()
    text = " ".join(text.split())
    include = [
        " ".join(x.casefold().split())
        for x in re.split(r"[,\n]", source.include_keywords or "")
        if x.strip()
    ]
    exclude = [
        " ".join(x.casefold().split())
        for x in re.split(r"[,\n]", source.exclude_keywords or "")
        if x.strip()
    ]
    if any(word in text for word in exclude):
        return False
    return not include or any(word in text for word in include)


def _get_source(db: Session, source_id: int) -> models.Source:
    source = db.get(models.Source, source_id)
    if source is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Источник не найден")
    return source


def sync_source(source_id: int, db: Session) -> dict:
    """Synchronize a single source (RSS / Telegram / MAX / Kwork)."""
    source = _get_source(db, source_id)
    if source.kind == "kwork":
        if not source.enabled:
            raise HTTPException(409, "Источник приостановлен")
        try:
            from . import channels as channels_router  # type: ignore[attr-defined]
        except ImportError:
            raise HTTPException(
                501,
                "Синхронизация Kwork выполняется через модуль подключений (/api/channels/connections).",
            ) from None
        sync_connection = getattr(channels_router, "sync_connection", None)
        if not callable(sync_connection):
            raise HTTPException(
                501,
                "Синхронизация Kwork выполняется через модуль подключений (/api/channels/connections).",
            )
        connection = db.scalar(
            select(models.ChannelConnection).where(
                models.ChannelConnection.source_id == source_id
            )
        )
        if connection is None:
            raise HTTPException(
                409, "Подключите аккаунт Kwork в разделе подключений."
            )
        result = sync_connection(connection.id, db)
        db.refresh(source)
        return {
            "imported": result["imported"],
            "rejected": result.get("rejected", 0),
            "source": serialize_source(source),
        }

    if not source.enabled:
        raise HTTPException(
            409, "Источник отключён. Включите его перед синхронизацией"
        )

    try:
        if source.kind in ("telegram", "max"):
            if source.kind == "telegram":
                from telegram_adapter import fetch_telegram_posts as fetch_posts
            else:
                from max_adapter import fetch_max_posts as fetch_posts

            posts = asyncio.run(fetch_posts(source.url))
            imported = 0
            rejected = 0
            for post in posts:
                if not matches_source(source, post["title"], post["description"]):
                    rejected += 1
                    continue
                _, added = insert_order(
                    db,
                    OrderCreateData(
                        title=post["title"][:500],
                        description=post["description"][:50000],
                        url=post.get("url") or "",
                        source_id=source_id,
                    ),
                    external_id=str(post["external_id"]),
                )
                imported += int(added)
            source.last_synced_at = utc_now()
            source.last_error = None
            db.commit()
            return {
                "imported": imported,
                "rejected": rejected,
                "source": serialize_source(source),
            }

        target_url, host, hostname = pinned_source_url(source.url)
        with httpx.Client(
            timeout=25, follow_redirects=False, trust_env=False
        ) as client:
            with client.stream(
                "GET",
                target_url,
                headers={"User-Agent": "Simple-CRM/1.0", "Host": host},
                extensions={"sni_hostname": hostname},
            ) as response:
                response.raise_for_status()
                content = bytearray()
                for chunk in response.iter_bytes():
                    content.extend(chunk)
                    if len(content) > MAX_RSS_BYTES:
                        raise ValueError("Лента превышает 2 МБ")

        feed = feedparser.parse(bytes(content))
        if not feed.version:
            raise ValueError("Ответ не является RSS/Atom лентой")

        from rss_adapter import normalize_entry

        imported = 0
        rejected = 0
        for entry in feed.entries[:200]:
            post = normalize_entry(entry, source.url)
            title, description = post["title"], post["description"]
            if not matches_source(source, title, description):
                rejected += 1
                continue
            _, added = insert_order(
                db,
                OrderCreateData(
                    title=title,
                    description=description,
                    url=post["url"],
                    source_id=source_id,
                ),
                external_id=post["external_id"],
            )
            imported += int(added)

        source.last_synced_at = utc_now()
        source.last_error = None
        db.commit()
        return {
            "imported": imported,
            "rejected": rejected,
            "source": serialize_source(source),
        }
    except (httpx.HTTPError, ValueError, HTTPException) as exc:
        db.rollback()
        source = _get_source(db, source_id)
        if isinstance(exc, HTTPException):
            source.last_error = str(exc.detail)
        elif isinstance(exc, httpx.HTTPError):
            source.last_error = "Источник недоступен или вернул ошибку HTTP"
        else:
            source.last_error = str(exc)
        db.commit()
        raise HTTPException(502, source.last_error) from None


# --- Public settings & AI integration routes ---


@router.get("/api/settings")
def get_settings(
    db: Session = Depends(get_db),
    _user: models.User = Depends(get_current_user),
):
    ai = public_ai_settings(db)
    return {
        "ai_configured": ai["configured"],
        "ai_model": ai["model"],
        "ai_base_url": ai["base_url"],
        "ai_source": ai["source"],
        "ai": ai,
    }


@router.get("/api/integrations/ai/settings")
def get_ai_settings(
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    return public_ai_settings(db)


@router.put("/api/integrations/ai/settings")
def update_ai_settings(
    data: AISettingsIn,
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    return save_ai_config(db, data)


@router.post("/api/integrations/ai/test")
def test_ai_settings(
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    return test_ai_provider(db)


# --- Source presets & CRUD ---


@router.get("/api/source-presets")
def get_source_presets(
    _user: models.User = Depends(get_current_user),
):
    from source_catalog import source_presets

    return source_presets()


@router.get("/api/sources")
def list_sources(
    db: Session = Depends(get_db),
    _user: models.User = Depends(get_current_user),
):
    rows = db.scalars(select(models.Source).order_by(models.Source.id.desc())).all()
    return [serialize_source(row) for row in rows]


@router.post("/api/sources", status_code=status.HTTP_201_CREATED)
def create_source(
    data: SourceCreateIn,
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    if data.kind == "kwork":
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Источники Kwork создаются через /api/channels/connections.",
        )
    validate_source_input(data)
    source = models.Source(**data.model_dump())
    db.add(source)
    db.commit()
    db.refresh(source)
    return serialize_source(source)


@router.patch("/api/sources/{source_id}")
def update_source(
    source_id: int,
    data: SourceUpdateIn,
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    source = _get_source(db, source_id)
    changes = data.model_dump(exclude_unset=True)
    if changes.get("kind", source.kind) != source.kind and "kwork" in (
        source.kind,
        changes.get("kind"),
    ):
        raise HTTPException(
            422,
            "Тип подключённого Kwork нельзя менять. Создайте отдельный источник.",
        )
    if any(value is None for value in changes.values()):
        raise HTTPException(422, "Поля источника не могут быть null")

    merged = {key: getattr(source, key) for key in SourceCreateIn.model_fields}
    merged.update(changes)
    validated = SourceCreateIn(**merged)
    if "kind" in changes or "url" in changes:
        validate_source_input(validated)
        if validated.kind == "kwork":
            changes["url"] = validated.url

    for key, value in changes.items():
        setattr(source, key, value)

    if "enabled" in changes:
        db.query(models.ChannelConnection).filter(
            models.ChannelConnection.source_id == source.id
        ).update(
            {models.ChannelConnection.enabled: source.enabled},
            synchronize_session=False,
        )

    db.commit()
    db.refresh(source)
    return serialize_source(source)


@router.delete("/api/sources/{source_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_source(
    source_id: int,
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    source = _get_source(db, source_id)
    db.query(models.Order).filter(models.Order.source_id == source.id).update(
        {models.Order.source_id: None}, synchronize_session=False
    )
    db.query(models.ChannelConnection).filter(
        models.ChannelConnection.source_id == source.id
    ).update(
        {models.ChannelConnection.source_id: None}, synchronize_session=False
    )
    db.delete(source)
    db.commit()
    return None


@router.post("/api/sources/{source_id}/sync")
def trigger_source_sync(
    source_id: int,
    db: Session = Depends(get_db),
    _admin: models.User = Depends(get_current_admin),
):
    return sync_source(source_id, db)
