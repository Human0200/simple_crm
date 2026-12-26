"""Long-lived Telegram user-session polling (Telethon NewMessage)."""
from __future__ import annotations

import asyncio
import logging
import threading
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

logger = logging.getLogger('crm.telegram_poller')


async def _listen(connection_id: int, credentials: dict, stop: threading.Event):
    from telethon import TelegramClient, events
    from telethon.sessions import StringSession
    from telethon.tl.types import User

    from app import models
    from app.database import SessionLocal, utc_now
    from app.routers.channels import upsert_chat
    from channel_transport import ChannelError, telegram_presence

    client = TelegramClient(
        StringSession(credentials['session']),
        int(credentials['api_id']),
        credentials['api_hash'],
        flood_sleep_threshold=0,
        request_retries=1,
        connection_retries=2,
    )

    @client.on(events.NewMessage(incoming=True, outgoing=True))
    async def on_message(event):  # noqa: ANN001
        if stop.is_set():
            return
        try:
            message = event.message
            text = (message.message or '').strip()
            if not text:
                return
            chat = await event.get_chat()
            if not isinstance(chat, User) or chat.bot or chat.is_self:
                return
            title = (
                ' '.join(filter(None, [chat.first_name, chat.last_name])).strip()
                or chat.username
                or str(event.chat_id)
            )
            dialog = {
                'external_id': str(event.chat_id),
                'title': str(title)[:300],
                'presence': telegram_presence(chat),
                'messages': [
                    {
                        'external_id': str(message.id),
                        'body': text,
                        'direction': 'out' if message.out else 'in',
                        'sent_at': (message.date or datetime.now(timezone.utc)).isoformat(),
                    }
                ],
            }
            with SessionLocal() as session:
                item = session.get(models.ChannelConnection, connection_id)
                if not item or not item.enabled:
                    return
                upsert_chat(session, connection_id, dialog)
                item.last_sync_at = utc_now()
                item.status = 'ready'
                item.last_error = None
                session.commit()
            logger.info(
                'telegram_poll connection_id=%s chat=%s message_id=%s direction=%s',
                connection_id,
                dialog['external_id'],
                message.id,
                'out' if message.out else 'in',
            )
        except Exception:
            logger.warning('telegram_poll handler failed connection_id=%s', connection_id, exc_info=True)

    try:
        await client.connect()
        if not await client.is_user_authorized():
            raise ChannelError('Сессия Telegram истекла. Подключите аккаунт повторно.')
        me = await client.get_me()
        logger.info(
            'telegram_poll started connection_id=%s identity=%s',
            connection_id,
            me.username or me.id,
        )
        try:
            await client.catch_up()
        except Exception:
            logger.warning('telegram_poll catch_up failed connection_id=%s', connection_id, exc_info=True)
        while not stop.is_set():
            if not client.is_connected():
                await client.connect()
            await asyncio.sleep(1)
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass
        logger.info('telegram_poll stopped connection_id=%s', connection_id)


def start_listener(connection_id: int, credentials: dict, stop: threading.Event) -> threading.Thread:
    def runner():
        try:
            asyncio.run(_listen(connection_id, credentials, stop))
        except Exception:
            logger.warning('telegram_poll exited connection_id=%s', connection_id, exc_info=True)

    thread = threading.Thread(target=runner, name=f'tg-poll-{connection_id}', daemon=True)
    thread.start()
    return thread


def list_telegram_connections(session: Session):
    from app import models
    from app.routers.channels import credentials

    rows = []
    for item in session.scalars(
        select(models.ChannelConnection).where(
            models.ChannelConnection.provider == 'telegram',
            models.ChannelConnection.enabled.is_(True),
            models.ChannelConnection.credentials.is_not(None),
        ).order_by(models.ChannelConnection.id)
    ):
        try:
            rows.append((item.id, credentials(item)))
        except Exception:
            logger.warning('telegram_poll skip connection_id=%s (credentials)', item.id)
    return rows
