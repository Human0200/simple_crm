"""MAX channel/source ingestion via PyMax user session (no Bot API).

Credentials:
- MAX_SESSION — JSON session dict (PyMax SessionInfo / token)
- or MAX_SESSION_FILE
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from urllib.parse import urlsplit


class MaxAdapterError(ValueError):
    """Safe, actionable error suitable for an integration status."""


def max_chat_id(value: str) -> int:
    try:
        chat_id = int(value.strip())
    except ValueError:
        raise MaxAdapterError("Для MAX укажите числовой ID чата или канала.") from None
    if chat_id == 0 or not -(2**63) <= chat_id < 2**63:
        raise MaxAdapterError("Некорректный ID MAX.")
    return chat_id


def max_session_credentials() -> dict:
    raw = os.getenv("MAX_SESSION", "").strip()
    session_file = os.getenv("MAX_SESSION_FILE", "").strip()
    if not raw and session_file:
        try:
            raw = Path(session_file).read_text(encoding="utf-8").strip()
        except OSError:
            raise MaxAdapterError("Не удалось прочитать MAX_SESSION_FILE.") from None
    if not raw:
        raise MaxAdapterError(
            "Настройте MAX_SESSION (JSON сессии) или MAX_SESSION_FILE. "
            "Сессию создаёт вход в Интеграциях → MAX (QR)."
        )
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        raise MaxAdapterError("MAX_SESSION должен быть JSON-сессией MAX.") from None
    session = data.get("session") if isinstance(data, dict) and "session" in data else data
    if not isinstance(session, dict) or not str(session.get("token") or "").strip():
        raise MaxAdapterError("MAX_SESSION без токена. Подключите аккаунт MAX заново.")
    return {"session": session, "library": "pymax"}


async def fetch_max_posts(source_url: str, limit: int = 100) -> list[dict]:
    try:
        from max_user_adapter import (
            MaxUserAdapterError,
            _message_sent_at,
            client_from_credentials,
        )
    except ImportError:
        raise MaxAdapterError(
            "Адаптер MAX-пользователя ещё не подключён в этой установке."
        ) from None

    chat_id = max_chat_id(source_url)
    credentials = max_session_credentials()
    client = client_from_credentials(credentials, auto_reconnect=False)
    try:
        await client.connect()
        await client.login()
        history = await client.get_history(chat_id, count=max(1, min(limit, 100)))
        result = []
        for message in history:
            text = (getattr(message, "text", None) or "").strip()
            mid = getattr(message, "id", None)
            if not text or not mid:
                continue
            url = f"https://max.ru/{chat_id}/{mid}"
            if urlsplit(url).scheme not in ("http", "https"):
                url = None
            result.append(
                {
                    "title": text.splitlines()[0][:300],
                    "description": text[:50000],
                    "url": url,
                    "external_id": f"max:{chat_id}:{mid}",
                    "sent_at": _message_sent_at(message),
                }
            )
        return result
    except MaxAdapterError:
        raise
    except MaxUserAdapterError as exc:
        raise MaxAdapterError(str(exc)) from None
    except Exception:
        raise MaxAdapterError(
            "Не удалось получить сообщения MAX. Проверьте сессию и доступ к чату."
        ) from None
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass
