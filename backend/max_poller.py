"""Long-lived MAX user-session polling (PyMax WebClient on_message)."""
from __future__ import annotations

import asyncio
import logging
import threading

from sqlalchemy import select
from sqlalchemy.orm import Session

logger = logging.getLogger('crm.max_poller')


async def _listen(connection_id: int, credentials: dict, stop: threading.Event):
    from max_user_adapter import (
        MaxUserAdapterError,
        _MemorySessionStore,
        _extra,
        _identity_from_me,
        _message_sent_at,
        _own_id,
        session_dict_from_credentials,
    )
    from pymax import WebClient
    from app import models
    from app.database import SessionLocal, utc_now
    from app.conversation_links import _max_crm_allowlist
    from app.routers.channels import upsert_chat
    from channel_transport import ChannelError

    session = session_dict_from_credentials(credentials)
    store = _MemorySessionStore(session)

    class SessionRequired:
        async def authenticate(self, app):
            raise MaxUserAdapterError('Сессия MAX отсутствует.')

    client = WebClient(
        work_dir=f'/tmp/max-poll-{connection_id}',
        session_name='web.db',
        auth_flow=SessionRequired(),
        extra_config=_extra(store=store, persist_session=True, reconnect=True),
    )

    @client.on_message()
    async def on_message(message, client):  # noqa: ANN001
        if stop.is_set() or client.me is None:
            return
        try:
            from max_user_adapter import _peer_id_for_dialog, phone_digits

            text = (getattr(message, 'text', None) or '').strip()
            mid = getattr(message, 'id', None)
            chat_id = getattr(message, 'chat_id', None)
            if not text or not mid or chat_id is None:
                return
            chat = None
            try:
                chat = await client.get_chat(chat_id)
                if getattr(chat, 'type', None) != 'DIALOG':
                    return
                title = (getattr(chat, 'title', None) or '').strip() or str(chat_id)
            except Exception:
                title = str(chat_id)
            own = _own_id(client.me)
            sender = getattr(message, 'sender', None)
            direction = 'out' if own is not None and sender == own else 'in'
            dialog = {
                'external_id': str(chat_id),
                'title': str(title)[:300],
                'messages': [
                    {
                        'external_id': str(mid),
                        'body': text[:50000],
                        'direction': direction,
                        'sent_at': _message_sent_at(message),
                    }
                ],
            }
            with SessionLocal() as db:
                item = db.get(models.ChannelConnection, connection_id)
                if not item or not item.enabled:
                    return
                existing = db.scalar(
                    select(models.ChannelConversation.id).where(
                        models.ChannelConversation.connection_id == connection_id,
                        models.ChannelConversation.external_id == str(chat_id),
                    )
                )
                client_id = None
                if existing is None:
                    allow = _max_crm_allowlist(db, connection_id)
                    phones = set(allow.get('allowed_phones') or [])
                    max_ids = set(allow.get('allowed_max_ids') or [])
                    peer_id = _peer_id_for_dialog(chat, own) if chat is not None else None
                    matched = str(chat_id) in max_ids or (peer_id is not None and str(peer_id) in max_ids)
                    link = {}
                    if matched:
                        link = (allow.get('max_id_links') or {}).get(str(chat_id)) or {}
                        if not link and peer_id is not None:
                            link = (allow.get('max_id_links') or {}).get(str(peer_id)) or {}
                    if not matched and peer_id is not None and phones:
                        try:
                            users = await client.get_users([peer_id])
                            user = users[0] if users else None
                            digits = phone_digits(getattr(user, 'phone', None) or '')
                            if digits and digits in phones:
                                matched = True
                                link = (allow.get('phone_links') or {}).get(digits) or {}
                        except Exception:
                            matched = False
                    if not matched:
                        return
                    client_id = link.get('client_id')
                chat_row = upsert_chat(db, connection_id, dialog)
                if client_id and not chat_row.client_id:
                    chat_row.client_id = client_id
                item.last_sync_at = utc_now()
                item.status = 'ready'
                item.last_error = None
                db.commit()
            logger.info(
                'max_poll connection_id=%s chat=%s message_id=%s direction=%s',
                connection_id,
                dialog['external_id'],
                mid,
                direction,
            )
        except Exception:
            logger.warning('max_poll handler failed connection_id=%s', connection_id, exc_info=True)

    try:
        await client.connect()
        logger.info(
            'max_poll started connection_id=%s identity=%s',
            connection_id,
            _identity_from_me(client.me),
        )
        while not stop.is_set():
            if not getattr(client, 'is_connected', True):
                break
            await asyncio.sleep(1)
    except (MaxUserAdapterError, ChannelError) as exc:
        logger.warning('max_poll auth failed connection_id=%s: %s', connection_id, exc)
    finally:
        try:
            await client.close()
        except Exception:
            pass
        logger.info('max_poll stopped connection_id=%s', connection_id)


def start_listener(connection_id: int, credentials: dict, stop: threading.Event) -> threading.Thread:
    def runner():
        try:
            asyncio.run(_listen(connection_id, credentials, stop))
        except Exception:
            logger.warning('max_poll exited connection_id=%s', connection_id, exc_info=True)

    thread = threading.Thread(target=runner, name=f'max-poll-{connection_id}', daemon=True)
    thread.start()
    return thread


def list_max_connections(session: Session):
    from app import models
    from app.routers.channels import credentials

    rows = []
    for item in session.scalars(
        select(models.ChannelConnection).where(
            models.ChannelConnection.provider == 'max',
            models.ChannelConnection.enabled.is_(True),
            models.ChannelConnection.credentials.is_not(None),
        ).order_by(models.ChannelConnection.id)
    ):
        try:
            rows.append((item.id, credentials(item)))
        except Exception:
            logger.warning('max_poll skip connection_id=%s (credentials)', item.id)
    return rows
