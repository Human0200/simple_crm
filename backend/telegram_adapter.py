"""Read accessible public Telegram channels using an existing user session."""
import asyncio
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

from telethon import TelegramClient, errors
from telethon.sessions import StringSession


class TelegramAdapterError(ValueError):
    """Safe, actionable error suitable for an integration status."""


def channel_username(source_url: str) -> str:
    value = source_url.strip()
    if value.startswith("@"):
        value = value[1:]
    else:
        parsed = urlsplit(value if "://" in value else "https://" + value)
        if parsed.scheme != "https" or parsed.hostname not in ("t.me", "telegram.me"):
            raise TelegramAdapterError(
                "Укажите публичный канал: https://t.me/channel или @channel."
            )
        parts = parsed.path.strip("/").split("/")
        if len(parts) == 2 and parts[0] == "s":
            parts = parts[1:]
        if (
            len(parts) != 1
            or parsed.query
            or parsed.fragment
            or parsed.username
            or parsed.port
        ):
            raise TelegramAdapterError(
                "Нужна ссылка на канал, а не на сообщение или приглашение."
            )
        value = parts[0]
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{3,31}", value):
        raise TelegramAdapterError("Некорректное имя публичного Telegram-канала.")
    return value


def telegram_credentials() -> tuple[int, str, str]:
    try:
        api_id = int(os.getenv("TELEGRAM_API_ID", "0"))
    except ValueError:
        raise TelegramAdapterError("TELEGRAM_API_ID должен быть числом.") from None
    api_hash = os.getenv("TELEGRAM_API_HASH", "").strip()
    session = os.getenv("TELEGRAM_SESSION", "").strip()
    session_file = os.getenv("TELEGRAM_SESSION_FILE", "").strip()
    if not session and session_file:
        try:
            session = Path(session_file).read_text(encoding="utf-8").strip()
        except OSError:
            raise TelegramAdapterError(
                "Не удалось прочитать TELEGRAM_SESSION_FILE."
            ) from None
    if api_id <= 0 or not api_hash or not session:
        raise TelegramAdapterError(
            "Настройте TELEGRAM_API_ID, TELEGRAM_API_HASH и TELEGRAM_SESSION "
            "или TELEGRAM_SESSION_FILE."
        )
    return api_id, api_hash, session


async def fetch_telegram_posts(source_url: str, limit: int = 100) -> list[dict]:
    username = channel_username(source_url)
    api_id, api_hash, session = telegram_credentials()
    try:
        client = TelegramClient(
            StringSession(session),
            api_id,
            api_hash,
            receive_updates=False,
            flood_sleep_threshold=0,
            request_retries=1,
            connection_retries=1,
        )
    except (ValueError, TypeError):
        raise TelegramAdapterError(
            "Некорректная Telegram-сессия. Создайте её заново."
        ) from None
    try:
        async with asyncio.timeout(45):
            await client.connect()
            if not await client.is_user_authorized():
                raise TelegramAdapterError(
                    "Telegram-сессия отозвана. Подключите аккаунт заново."
                )
            entity = await client.get_entity(username)
            result = []
            async for message in client.iter_messages(
                entity, limit=max(1, min(limit, 100))
            ):
                body = (message.message or "").strip()
                if not body:
                    continue
                result.append(
                    {
                        "title": body.splitlines()[0][:300],
                        "description": body[:50000],
                        "url": f"https://t.me/{username}/{message.id}",
                        "external_id": f"telegram:{entity.id}:{message.id}",
                    }
                )
            return result
    except errors.FloodWaitError as exc:
        raise TelegramAdapterError(
            f"Telegram ограничил запросы. Повторите через {exc.seconds} сек."
        ) from None
    except errors.RPCError:
        raise TelegramAdapterError(
            "Telegram отклонил запрос. Проверьте доступ аккаунта к каналу и состояние сессии."
        ) from None
    except (OSError, TimeoutError):
        raise TelegramAdapterError(
            "Telegram недоступен или истекло время ожидания. Повторите позже."
        ) from None
    except ValueError as exc:
        if isinstance(exc, TelegramAdapterError):
            raise
        raise TelegramAdapterError(
            "Telegram-канал не найден или недоступен аккаунту."
        ) from None
    finally:
        await client.disconnect()
