"""Long-lived VK long-poll listener (allowlisted dialogs only, with cookie->token auto-refresh)."""
from __future__ import annotations

import asyncio
import logging
import threading

from sqlalchemy import select
from sqlalchemy.orm import Session

logger = logging.getLogger('crm.vk_poller')


def _mark_vk_auth_failed(connection_id: int, detail: str) -> None:
    """Stop hammering VK after token death; UI shows re-auth state."""
    from app import models
    from app.database import SessionLocal

    with SessionLocal() as db:
        item = db.get(models.ChannelConnection, connection_id)
        if not item:
            return
        item.status = 'error'
        item.last_error = (detail or 'Токен VK недействителен.')[:500]
        db.commit()


def _try_refresh_credentials(connection_id: int, credentials: dict) -> dict | None:
    """Refresh short-lived VK token from browser cookies; persist if successful."""
    from app import models
    from app.database import SessionLocal
    from app.routers.channels import save_credentials
    from channel_transport import ChannelError, validate_credentials, vk_ensure_fresh_credentials

    try:
        fresh = vk_ensure_fresh_credentials(credentials)
    except ChannelError as exc:
        logger.warning('vk_poll refresh failed connection_id=%s: %s', connection_id, exc)
        return None
    secret = fresh.get('credentials') or credentials
    with SessionLocal() as db:
        item = db.get(models.ChannelConnection, connection_id)
        if not item or not item.enabled:
            return None
        if fresh.get('refreshed'):
            save_credentials(item, validate_credentials('vk', secret))
        if fresh.get('identity'):
            item.identity = fresh['identity']
        item.status = 'ready'
        item.last_error = None
        db.commit()
    logger.info(
        'vk_poll credentials %s connection_id=%s',
        'refreshed' if fresh.get('refreshed') else 'reverified',
        connection_id,
    )
    return secret


async def _listen(connection_id: int, credentials: dict, stop: threading.Event):
    from vk_user_adapter import VkUserAdapterError, long_poll_once
    from app import models
    from app.database import SessionLocal, utc_now
    from app.conversation_links import _vk_crm_allowlist
    from app.routers.channels import upsert_chat
    from channel_transport import ChannelError

    state = None
    auth_failures = 0
    refresh_attempted = False
    while not stop.is_set():
        try:
            state, events = await asyncio.to_thread(long_poll_once, credentials, state)
            auth_failures = 0
            refresh_attempted = False
        except (VkUserAdapterError, ChannelError) as exc:
            detail = str(exc)
            auth_like = any(
                marker in detail.lower()
                for marker in ('недействителен', 'отозван', 'истёк', 'сообщен', 'авториз', 'войдите')
            )
            logger.warning('vk_poll auth/network connection_id=%s: %s', connection_id, exc)
            if auth_like:
                if not refresh_attempted:
                    refresh_attempted = True
                    refreshed = await asyncio.to_thread(_try_refresh_credentials, connection_id, credentials)
                    if refreshed:
                        credentials = refreshed
                        state = None
                        auth_failures = 0
                        continue
                auth_failures += 1
                if auth_failures >= 2:
                    _mark_vk_auth_failed(connection_id, detail)
                    return
                await asyncio.sleep(15)
            else:
                await asyncio.sleep(5)
            continue
        except Exception:
            logger.warning('vk_poll cycle failed connection_id=%s', connection_id, exc_info=True)
            await asyncio.sleep(5)
            continue
        if not events:
            continue
        with SessionLocal() as db:
            item = db.get(models.ChannelConnection, connection_id)
            if not item or not item.enabled:
                return
            allow = _vk_crm_allowlist(db, connection_id)
            allowed = set(allow.get('known_external_ids') or []) | set(allow.get('allowed_vk_ids') or [])
            links = allow.get('vk_id_links') or {}
            for dialog in events:
                peer = str(dialog.get('external_id') or '')
                if peer not in allowed:
                    continue
                existing = db.scalar(
                    select(models.ChannelConversation.id).where(
                        models.ChannelConversation.connection_id == connection_id,
                        models.ChannelConversation.external_id == peer,
                    )
                )
                if existing is None and peer not in set(allow.get('allowed_vk_ids') or []):
                    continue
                chat_row = upsert_chat(db, connection_id, dialog)
                link = links.get(peer) or {}
                if link.get('client_id') and not chat_row.client_id:
                    chat_row.client_id = link['client_id']
            item.last_sync_at = utc_now()
            item.status = 'ready'
            item.last_error = None
            db.commit()


def start_listener(connection_id: int, credentials: dict, stop: threading.Event) -> threading.Thread:
    def runner():
        try:
            asyncio.run(_listen(connection_id, credentials, stop))
        except Exception:
            logger.warning('vk_poll exited connection_id=%s', connection_id, exc_info=True)

    thread = threading.Thread(target=runner, name=f'vk-poll-{connection_id}', daemon=True)
    thread.start()
    return thread


def list_vk_connections(session: Session):
    from app import models
    from app.routers.channels import credentials

    rows = []
    for item in session.scalars(
        select(models.ChannelConnection).where(
            models.ChannelConnection.provider == 'vk',
            models.ChannelConnection.enabled.is_(True),
            models.ChannelConnection.credentials.is_not(None),
            models.ChannelConnection.status.in_(('ready', 'unverified')),
        ).order_by(models.ChannelConnection.id)
    ):
        try:
            rows.append((item.id, credentials(item)))
        except Exception:
            logger.warning('vk_poll skip connection_id=%s (credentials)', item.id)
    return rows
