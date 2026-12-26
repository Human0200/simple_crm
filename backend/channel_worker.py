"""Sequential poller and live-listener manager for connected messaging accounts (Telegram, MAX, VK, Kwork).

Telegram, MAX, and VK run long-lived listeners (telegram_poller / max_poller / vk_poller).
Full sync remains as catch-up for history, Kwork exchange projects, and scheduled VK cookie->token auto-refresh.
"""
from __future__ import annotations

import logging
import os
import signal
import threading
import time
from datetime import timedelta

from sqlalchemy import select

from app import models
from app.database import SessionLocal, utc_now
from app.routers.channels import sync_connection
from max_poller import list_max_connections, start_listener as start_max_listener
from telegram_poller import (
    list_telegram_connections,
    start_listener as start_telegram_listener,
)
from vk_poller import list_vk_connections, start_listener as start_vk_listener

logger = logging.getLogger("crm.channels.worker")
PROVIDERS = ("telegram", "max", "vk", "kwork")

# When QRATOR bans the egress IP, keep polling messengers but cool down Kwork hard.
_kwork_blocked_until = 0.0
_KWORK_BLOCK_MARKERS = ("заблокирован", "not_access", "qrator")

# VK short-lived web tokens die often; retry cookie refresh even while status=error.
_vk_refresh_attempted: dict[int, float] = {}
_VK_TOKEN_ERROR_MARKERS = (
    "истёк",
    "отозван",
    "недействителен",
    "токен",
    "авториз",
    "войдите",
)


def _kwork_block_seconds() -> int:
    try:
        return max(300, int(os.getenv("KWORK_BLOCK_BACKOFF_SECONDS", "1800")))
    except ValueError:
        return 1800


def _tick_seconds() -> int:
    """How often the worker wakes to check due connections."""
    try:
        return max(15, int(os.getenv("CHANNEL_SYNC_INTERVAL_SECONDS", "15")))
    except ValueError:
        return 15


def _vk_refresh_interval_seconds() -> int:
    """How often to retry VK cookie->token refresh while connection is in error."""
    try:
        return max(60, int(os.getenv("VK_TOKEN_REFRESH_INTERVAL_SECONDS", "300")))
    except ValueError:
        return 300


def _source_interval(source: models.Source | None, provider: str) -> int:
    if source and source.sync_interval_seconds:
        return max(30, min(3600, int(source.sync_interval_seconds)))
    return 90 if provider == "kwork" else 60


def _due(last_sync_at, interval_seconds: int) -> bool:
    if last_sync_at is None:
        return True
    return utc_now() - last_sync_at >= timedelta(seconds=interval_seconds)


def _vk_token_error_recoverable(status: str, last_error: str | None) -> bool:
    if status != "error":
        return False
    detail = (last_error or "").lower()
    return any(marker in detail for marker in _VK_TOKEN_ERROR_MARKERS)


def cycle(stop_event=None) -> None:
    global _kwork_blocked_until
    with SessionLocal() as session:
        rows = list(
            session.scalars(
                select(models.ChannelConnection)
                .where(
                    models.ChannelConnection.enabled.is_(True),
                    models.ChannelConnection.credentials.is_not(None),
                    models.ChannelConnection.provider.in_(PROVIDERS),
                )
                .order_by(models.ChannelConnection.id)
            )
        )
        plan = []
        for row in rows:
            if row.status == "needs_login":
                continue
            if row.status == "error":
                # Only VK token deaths are auto-retried (browser cookies -> new token).
                if row.provider != "vk" or not _vk_token_error_recoverable(
                    row.status, row.last_error
                ):
                    continue
                plan.append(
                    (
                        row.id,
                        row.provider,
                        _vk_refresh_interval_seconds(),
                        row.last_sync_at,
                        True,
                        True,
                    )
                )
                continue
            source = (
                session.get(models.Source, row.source_id) if row.source_id else None
            )
            interval = _source_interval(source, row.provider)
            last_at = (
                source.last_synced_at
                if source and source.last_synced_at
                else None
            ) or row.last_sync_at
            plan.append(
                (
                    row.id,
                    row.provider,
                    interval,
                    last_at,
                    source.enabled if source else True,
                    False,
                )
            )

    clock = time.time()
    for (
        connection_id,
        provider,
        interval,
        last_at,
        source_enabled,
        vk_error_refresh,
    ) in plan:
        if stop_event is not None and stop_event.is_set():
            break
        if not source_enabled:
            continue
        if provider == "kwork" and clock < _kwork_blocked_until:
            logger.info(
                "connection_id=%s status=skipped reason=kwork_ip_block cooldown_seconds=%s",
                connection_id,
                int(_kwork_blocked_until - clock),
            )
            continue
        if vk_error_refresh:
            last_try = _vk_refresh_attempted.get(connection_id, 0.0)
            if clock - last_try < interval:
                logger.debug(
                    "connection_id=%s status=skipped reason=vk_refresh_cooldown interval=%s",
                    connection_id,
                    interval,
                )
                continue
            _vk_refresh_attempted[connection_id] = clock
        elif not _due(last_at, interval):
            logger.debug(
                "connection_id=%s status=skipped reason=not_due interval=%s",
                connection_id,
                interval,
            )
            continue
        try:
            with SessionLocal() as session:
                result = sync_connection(connection_id, session)
            if provider == "kwork":
                _kwork_blocked_until = 0.0
            if vk_error_refresh:
                _vk_refresh_attempted.pop(connection_id, None)
                logger.info(
                    "connection_id=%s status=recovered provider=vk dialogs=%s",
                    connection_id,
                    result.get("dialogs"),
                )
            else:
                logger.info(
                    "connection_id=%s status=ok dialogs=%s imported=%s interval=%s",
                    connection_id,
                    result.get("dialogs"),
                    result.get("imported"),
                    interval,
                )
        except Exception as exc:
            detail = str(getattr(exc, "detail", "") or exc).lower()
            if provider == "kwork" and any(
                marker in detail for marker in _KWORK_BLOCK_MARKERS
            ):
                _kwork_blocked_until = time.time() + _kwork_block_seconds()
                logger.warning(
                    "connection_id=%s status=blocked cooldown_seconds=%s",
                    connection_id,
                    _kwork_block_seconds(),
                )
            logger.warning(
                "Channel synchronization failed connection_id=%s%s",
                connection_id,
                " (vk auto-refresh)" if vk_error_refresh else "",
                exc_info=True,
            )


def _reconcile_listeners(
    active: dict[int, tuple[threading.Event, threading.Thread]],
    root_stop: threading.Event,
    *,
    list_fn,
    start_fn,
    label: str,
) -> None:
    with SessionLocal() as session:
        wanted = {cid: secret for cid, secret in list_fn(session)}
    for cid in list(active):
        if cid not in wanted or root_stop.is_set():
            stop, thread = active.pop(cid)
            stop.set()
            thread.join(timeout=5)
            logger.info("%s removed connection_id=%s", label, cid)
    for cid, secret in wanted.items():
        if cid in active:
            continue
        stop = threading.Event()
        thread = start_fn(cid, secret, stop)
        active[cid] = (stop, thread)
        logger.info("%s attached connection_id=%s", label, cid)


def reconcile_telegram_listeners(
    active: dict[int, tuple[threading.Event, threading.Thread]],
    root_stop: threading.Event,
) -> None:
    _reconcile_listeners(
        active,
        root_stop,
        list_fn=list_telegram_connections,
        start_fn=start_telegram_listener,
        label="telegram_poll",
    )


def reconcile_max_listeners(
    active: dict[int, tuple[threading.Event, threading.Thread]],
    root_stop: threading.Event,
) -> None:
    _reconcile_listeners(
        active,
        root_stop,
        list_fn=list_max_connections,
        start_fn=start_max_listener,
        label="max_poll",
    )


def reconcile_vk_listeners(
    active: dict[int, tuple[threading.Event, threading.Thread]],
    root_stop: threading.Event,
) -> None:
    _reconcile_listeners(
        active,
        root_stop,
        list_fn=list_vk_connections,
        start_fn=start_vk_listener,
        label="vk_poll",
    )


def main() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    tick = _tick_seconds()
    stopped = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopped.set())
    signal.signal(signal.SIGINT, lambda *_: stopped.set())
    telegram_listeners: dict[int, tuple[threading.Event, threading.Thread]] = {}
    max_listeners: dict[int, tuple[threading.Event, threading.Thread]] = {}
    vk_listeners: dict[int, tuple[threading.Event, threading.Thread]] = {}
    logger.info(
        "Channel worker started; tick_seconds=%s providers=%s telegram_live_poll=on max_live_poll=on vk_live_poll=on vk_proxy=%s kwork_proxy=%s",
        tick,
        ",".join(PROVIDERS),
        "yes"
        if (os.getenv("VK_SOCKS_PROXY") or os.getenv("MAX_SOCKS_PROXY") or "").strip()
        else "no",
        "yes" if (os.getenv("KWORK_HTTP_PROXY") or "").strip() else "no",
    )
    while not stopped.is_set():
        try:
            reconcile_telegram_listeners(telegram_listeners, stopped)
        except Exception:
            logger.warning("telegram_poll reconcile failed", exc_info=True)
        try:
            reconcile_max_listeners(max_listeners, stopped)
        except Exception:
            logger.warning("max_poll reconcile failed", exc_info=True)
        try:
            reconcile_vk_listeners(vk_listeners, stopped)
        except Exception:
            logger.warning("vk_poll reconcile failed", exc_info=True)
        try:
            cycle(stop_event=stopped)
        except Exception:
            logger.warning("Channel cycle failed", exc_info=True)
        stopped.wait(tick)

    all_listeners = (
        list(telegram_listeners.values())
        + list(max_listeners.values())
        + list(vk_listeners.values())
    )
    for stop, _ in all_listeners:
        stop.set()
    for _, thread in all_listeners:
        thread.join(timeout=5)


if __name__ == "__main__":
    main()
