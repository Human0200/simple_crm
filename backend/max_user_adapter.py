"""MAX user-session via PyMax (maxapi-python).

Auth: WebClient QR (no SMS). Session = PyMax SessionInfo JSON in CRM credentials.
"""
from __future__ import annotations

import asyncio
import io
import logging
import os
import secrets
import tempfile
import threading
from datetime import datetime, timezone

logger = logging.getLogger('crm.max_user')


class MaxUserAdapterError(Exception):
    pass


def _proxy() -> str | None:
    value = (os.environ.get('MAX_SOCKS_PROXY') or '').strip()
    return value or None


def _extra(**kwargs):
    from pymax import ExtraConfig

    return ExtraConfig(
        log_level='WARNING',
        reconnect=False,
        relogin=False,
        telemetry=False,
        request_timeout=45,
        password_max_attempts=3,
        proxy=_proxy(),
        **kwargs,
    )


class _MemorySessionStore:
    """In-process StoreProtocol backed by a SessionInfo dict (CRM credentials)."""

    def __init__(self, session: dict | None = None):
        from pymax.session.models import SessionInfo

        self._SessionInfo = SessionInfo
        self._session = SessionInfo.model_validate(session) if session else None

    async def save_session(self, session_info) -> None:
        self._session = session_info

    async def update_token(self, old_token: str, new_token: str) -> None:
        if self._session and self._session.token == old_token:
            self._session = self._session.model_copy(update={'token': new_token})

    async def load_session(self):
        return self._session

    async def load_session_by_device_id(self, device_id: str):
        if self._session and self._session.device_id == device_id:
            return self._session
        return None

    async def load_session_by_phone(self, phone: str):
        if self._session and self._session.phone == phone:
            return self._session
        return None

    async def delete_session(self, token: str) -> None:
        if self._session and self._session.token == token:
            self._session = None

    async def close(self) -> None:
        return None

    def to_dict(self) -> dict:
        if not self._session or not self._session.token:
            raise MaxUserAdapterError('Сессия MAX без токена. Пройдите вход заново.')
        return self._session.model_dump(mode='json')


def _safe_error(exc: BaseException, fallback: str) -> MaxUserAdapterError:
    name = type(exc).__name__
    text = str(exc or '')
    if isinstance(exc, MaxUserAdapterError):
        return exc
    if 'unsupported-version' in text.lower() or 'устарел' in text.lower():
        return MaxUserAdapterError('MAX отклонил версию клиента. Обновите CRM.')
    if name in ('AuthBlockedError', 'AuthBlocked') or 'blocked' in text.lower():
        return MaxUserAdapterError('Авторизация MAX заблокирована. Повторите позже.')
    if name in ('SessionExpiredError', 'SessionExpired') or ('token' in text.lower() and 'invalid' in text.lower()):
        return MaxUserAdapterError('Сессия MAX истекла. Подключите аккаунт повторно.')
    if name in ('FloodWaitError',):
        return MaxUserAdapterError('MAX ограничил запросы. Подождите и повторите.')
    if isinstance(exc, (ConnectionError, TimeoutError, OSError)):
        return MaxUserAdapterError('Соединение с MAX оборвалось. Повторите попытку.')
    if text and len(text) < 160 and 'traceback' not in text.lower():
        return MaxUserAdapterError(text)
    return MaxUserAdapterError(fallback)


def phone_digits(phone: str) -> str:
    """Normalize to RU-friendly digit string (7XXXXXXXXXX when possible)."""
    digits = ''.join(ch for ch in str(phone or '') if ch.isdigit())
    if len(digits) == 11 and digits.startswith('8'):
        digits = '7' + digits[1:]
    elif len(digits) == 10:
        digits = '7' + digits
    return digits


def normalize_phone(phone: str) -> str:
    digits = phone_digits(phone)
    if len(digits) < 11:
        raise MaxUserAdapterError('Укажите телефон в международном формате, например +79001234567.')
    return '+' + digits


def _user_display_name(user) -> str:
    if user is None:
        return ''
    for name in getattr(user, 'names', None) or []:
        full = (getattr(name, 'name', None) or '').strip()
        if full:
            return full
        parts = ' '.join(
            p.strip()
            for p in (getattr(name, 'first_name', None), getattr(name, 'last_name', None))
            if p and str(p).strip()
        )
        if parts:
            return parts
    return ''


def _peer_id_for_dialog(chat, own_id: int | None) -> int | None:
    try:
        participants = [int(uid) for uid in (getattr(chat, 'participants', None) or [])]
    except (TypeError, ValueError):
        participants = []
    if own_id is not None:
        peers = [uid for uid in participants if uid != own_id]
        if len(peers) == 1:
            return peers[0]
        try:
            return int(chat.id) ^ int(own_id)
        except (TypeError, ValueError):
            return None
    return participants[0] if len(participants) == 1 else None


def credentials_from_session_info(session: dict) -> dict:
    if not isinstance(session, dict) or not str(session.get('token') or '').strip():
        raise MaxUserAdapterError('Некорректная сессия MAX.')
    return {'session': session, 'library': 'pymax'}


def credentials_from_token(token: str, phone: str | None = None) -> dict:
    """Bare token or SessionInfo / {session: ...} JSON -> CRM credentials."""
    import json
    from pymax.session.models import SessionInfo

    value = str(token or '').strip()
    if not value:
        raise MaxUserAdapterError('Вставьте токен или JSON сессии MAX.')
    if value.startswith('{'):
        try:
            payload = json.loads(value)
        except json.JSONDecodeError as exc:
            raise MaxUserAdapterError('Некорректный JSON сессии MAX.') from exc
        if isinstance(payload.get('session'), dict):
            payload = payload['session']
        if not isinstance(payload, dict) or not str(payload.get('token') or '').strip():
            raise MaxUserAdapterError('В JSON нет поля token.')
        if phone and not payload.get('phone'):
            payload['phone'] = phone
        if 'device_id' not in payload:
            payload = {
                'token': payload['token'],
                'device_id': secrets.token_hex(8),
                'phone': payload.get('phone') or (phone or ''),
                'mt_instance_id': secrets.token_hex(8),
            }
        info = SessionInfo.model_validate(payload)
        return credentials_from_session_info(info.model_dump(mode='json'))
    if len(value) < 20:
        raise MaxUserAdapterError('Токен MAX слишком короткий.')
    info = SessionInfo(
        token=value,
        device_id=secrets.token_hex(8),
        phone=(phone or '').strip() or '',
        mt_instance_id=secrets.token_hex(8),
    )
    return credentials_from_session_info(info.model_dump(mode='json'))


def session_dict_from_credentials(credentials: dict) -> dict:
    if not isinstance(credentials, dict):
        raise MaxUserAdapterError('MAX не авторизован.')
    session = credentials.get('session')
    if isinstance(session, dict) and session.get('token'):
        return session
    token = str(credentials.get('token') or '').strip()
    if token:
        return credentials_from_token(token, phone=str(credentials.get('phone') or '').strip() or None)['session']
    raise MaxUserAdapterError('MAX не авторизован. Войдите по QR или вставьте токен.')


def _identity_from_me(me) -> str:
    if me is None:
        return 'MAX'
    contact = getattr(me, 'contact', None)
    if contact is not None:
        names = getattr(contact, 'names', None) or []
        for name in names:
            full = (getattr(name, 'name', None) or '').strip()
            if full:
                return full
            parts = ' '.join(
                p.strip()
                for p in (getattr(name, 'first_name', None), getattr(name, 'last_name', None))
                if p and str(p).strip()
            )
            if parts:
                return parts
        if getattr(contact, 'id', None) is not None:
            return str(contact.id)
    return 'MAX'


def _own_id(me) -> int | None:
    contact = getattr(me, 'contact', None)
    if contact is None:
        return None
    try:
        return int(contact.id)
    except (TypeError, ValueError):
        return None


def _message_sent_at(message) -> str:
    raw = getattr(message, 'time', None) or 0
    try:
        ms = int(raw)
    except (TypeError, ValueError):
        ms = 0
    if ms <= 0:
        return datetime.now(timezone.utc).isoformat()
    if ms > 10_000_000_000:
        return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat()
    return datetime.fromtimestamp(ms, tz=timezone.utc).isoformat()


def _dialog_title(chat, peer_name: str = '') -> str:
    title = (getattr(chat, 'title', None) or '').strip()
    if title:
        return title[:300]
    if peer_name:
        return peer_name[:300]
    return str(getattr(chat, 'id', ''))[:300]


def _qr_svg(url: str) -> str:
    import qrcode
    from qrcode.image.svg import SvgPathImage

    qr = qrcode.QRCode(version=None, box_size=6, border=2)
    qr.add_data(url)
    qr.make(fit=True)
    img = qr.make_image(image_factory=SvgPathImage)
    buf = io.BytesIO()
    img.save(buf)
    return buf.getvalue().decode('utf-8')


_QR_JOBS: dict[str, '_QrJob'] = {}
_QR_LOCK = threading.Lock()


class _QrJob:
    def __init__(self):
        self.job_id = secrets.token_hex(12)
        self.qr_url: str | None = None
        self.ready_qr = threading.Event()
        self.done = threading.Event()
        self.stop = threading.Event()
        self.error: str | None = None
        self.credentials: dict | None = None
        self.identity: str = ''
        self.thread: threading.Thread | None = None
        self.password_future: asyncio.Future | None = None
        self.password_hint: str | None = None
        self._loop: asyncio.AbstractEventLoop | None = None


async def _run_qr_job(job: _QrJob) -> None:
    from pymax import QrAuthFlow, WebClient

    store = _MemorySessionStore()
    job._loop = asyncio.get_running_loop()

    class Handler:
        async def show_qr(self, qr_url: str) -> None:
            job.qr_url = qr_url
            job.ready_qr.set()

        async def get_password(self, hint=None) -> str:
            job.password_hint = (str(hint).strip() if hint else '') or None
            fut = job._loop.create_future()
            job.password_future = fut
            try:
                return await fut
            finally:
                job.password_future = None

    handler = Handler()
    client = WebClient(
        work_dir=tempfile.mkdtemp(prefix=f'max-qr-{job.job_id}-'),
        session_name='web.db',
        auth_flow=QrAuthFlow(handler, password_provider=handler),
        extra_config=_extra(store=store, persist_session=True),
    )
    try:
        await client.connect()
        if client.me is None:
            raise MaxUserAdapterError('MAX не вернул профиль после QR-входа.')
        job.identity = _identity_from_me(client.me)
        job.credentials = credentials_from_session_info(store.to_dict())
        job.done.set()
    except Exception as exc:
        job.error = str(_safe_error(exc, 'QR-вход MAX не выполнен.'))
        job.ready_qr.set()
        job.done.set()
    finally:
        try:
            await client.close()
        except Exception:
            pass


def max_qr_start() -> dict:
    job = _QrJob()
    with _QR_LOCK:
        _QR_JOBS[job.job_id] = job

    def runner():
        try:
            asyncio.run(_run_qr_job(job))
        except Exception as exc:
            job.error = str(exc)
            job.ready_qr.set()
            job.done.set()

    job.thread = threading.Thread(target=runner, name=f'max-qr-{job.job_id}', daemon=True)
    job.thread.start()
    if not job.ready_qr.wait(timeout=60):
        job.stop.set()
        with _QR_LOCK:
            _QR_JOBS.pop(job.job_id, None)
        raise MaxUserAdapterError('MAX не выдал QR вовремя. Повторите.')
    if job.error and not job.qr_url:
        with _QR_LOCK:
            _QR_JOBS.pop(job.job_id, None)
        raise MaxUserAdapterError(job.error)
    url = job.qr_url or ''
    return {
        'job_id': job.job_id,
        'url': url,
        'qr_svg': _qr_svg(url) if url else '',
        'status': 'pending',
    }


def max_qr_poll(job_id: str, password: str | None = None) -> dict:
    with _QR_LOCK:
        job = _QR_JOBS.get(str(job_id or ''))
    if not job:
        raise MaxUserAdapterError('QR-сессия MAX истекла. Запросите код заново.')
    if password and job.password_future and job._loop and not job.password_future.done():
        job._loop.call_soon_threadsafe(job.password_future.set_result, password)
    if job.done.is_set():
        with _QR_LOCK:
            _QR_JOBS.pop(job.job_id, None)
        if job.error or not job.credentials:
            raise MaxUserAdapterError(job.error or 'QR-вход MAX не выполнен.')
        return {
            'status': 'ready',
            'credentials': job.credentials,
            'identity': job.identity or 'MAX',
        }
    if job.password_future is not None and not job.password_future.done():
        return {
            'status': 'needs_password',
            'needs_password': True,
            'job_id': job.job_id,
            'hint': job.password_hint or '',
        }
    url = job.qr_url or ''
    return {
        'status': 'pending',
        'job_id': job.job_id,
        'url': url,
        'qr_svg': _qr_svg(url) if url else '',
    }


def max_qr_cancel(job_id: str) -> None:
    with _QR_LOCK:
        job = _QR_JOBS.pop(str(job_id or ''), None)
    if job:
        job.stop.set()


async def verify_session_credentials(credentials: dict) -> str:
    client = None
    try:
        client = await _connect_web(credentials)
        return _identity_from_me(client.me)
    except MaxUserAdapterError:
        raise
    except Exception as exc:
        raise _safe_error(exc, 'Токен MAX недействителен или сессия истекла.') from None
    finally:
        if client is not None:
            try:
                await client.close()
            except Exception:
                pass


async def _connect_web(credentials: dict):
    from pymax import WebClient

    session = session_dict_from_credentials(credentials)
    store = _MemorySessionStore(session)

    class SessionRequired:
        async def authenticate(self, app):
            raise MaxUserAdapterError('Сессия MAX отсутствует. Войдите по QR.')

    client = WebClient(
        work_dir=tempfile.mkdtemp(prefix='max-sess-'),
        session_name='web.db',
        auth_flow=SessionRequired(),
        extra_config=_extra(store=store, persist_session=True),
    )
    await client.connect()
    if client.me is None:
        await client.close()
        raise MaxUserAdapterError('MAX не вернул профиль. Сессия недействительна.')
    return client


def client_from_credentials(credentials: dict, *, auto_reconnect: bool = False):
    return _PyMaxClientFacade(credentials, auto_reconnect=auto_reconnect)


class _PyMaxClientFacade:
    """Thin facade for callers expecting connect/login/get_history or start/on_message."""

    def __init__(self, credentials: dict, *, auto_reconnect: bool = False):
        self._credentials = credentials
        self._auto_reconnect = auto_reconnect
        self._client = None
        self.me = None
        self._handlers: list = []

    def on_message(self):
        def decorator(fn):
            self._handlers.append(fn)
            return fn

        return decorator

    async def connect(self):
        self._client = await _connect_web(self._credentials)
        self.me = self._client.me
        for fn in self._handlers:
            self._client.on_message()(fn)
        return None

    async def login(self, *args, **kwargs):
        return self.me

    async def start(self):
        from pymax import WebClient

        session = session_dict_from_credentials(self._credentials)
        store = _MemorySessionStore(session)

        class SessionRequired:
            async def authenticate(self, app):
                raise MaxUserAdapterError('Сессия MAX отсутствует.')

        self._client = WebClient(
            work_dir=tempfile.mkdtemp(prefix='max-poll-'),
            session_name='web.db',
            auth_flow=SessionRequired(),
            extra_config=_extra(store=store, persist_session=True, reconnect=self._auto_reconnect),
        )
        for fn in self._handlers:
            self._client.on_message()(fn)
        await self._client.start()
        self.me = self._client.me

    async def disconnect(self):
        if self._client is not None:
            await self._client.close()
            self._client = None

    async def close(self):
        await self.disconnect()

    async def get_history(self, chat_id, count=30):
        assert self._client is not None
        return await self._client.fetch_history(int(chat_id), backward=max(1, min(int(count), 100)))

    async def get_chat(self, chat_id):
        assert self._client is not None
        return await self._client.get_chat(int(chat_id))

    async def iter_dialogs(self, limit=30):
        assert self._client is not None
        chats = {c.id: c for c in (self._client.chats or [])}
        for chat in await self._client.fetch_chats():
            chats[chat.id] = chat
        count = 0
        for chat in chats.values():
            if getattr(chat, 'type', None) != 'DIALOG':
                continue
            chat.is_dialog = True  # type: ignore[attr-defined]
            yield chat
            count += 1
            if count >= limit:
                break


def _format_max_phone(raw: str) -> str | None:
    digits = phone_digits(raw)
    if len(digits) < 11:
        return None
    return '+' + digits


def _user_public_link(user) -> str:
    link = getattr(user, 'link', None)
    if isinstance(link, str) and link.strip():
        value = link.strip()
        if value.startswith('http'):
            return value[:2000]
        return f'https://max.ru/{value.lstrip("/")}'[:2000]
    if getattr(user, 'id', None) is not None:
        return f'https://max.ru/id{user.id}'[:2000]
    return ''


async def lookup_users_by_phones(credentials: dict, phones: list[str]) -> dict[str, dict]:
    """Map phone_digits -> {user_id, name, link, phone} via MAX search_by_phone."""
    unique: list[str] = []
    seen: set[str] = set()
    for raw in phones:
        digits = phone_digits(raw)
        formatted = _format_max_phone(raw)
        if not formatted or digits in seen:
            continue
        seen.add(digits)
        unique.append(digits)
        if len(unique) >= 80:
            break
    if not unique:
        return {}
    client = None
    found: dict[str, dict] = {}
    try:
        client = await _connect_web(credentials)
        for digits in unique:
            try:
                user = await client.search_by_phone('+' + digits)
            except Exception:
                continue
            if user is None or getattr(user, 'id', None) is None:
                continue
            found[digits] = {
                'user_id': str(int(user.id)),
                'name': _user_display_name(user),
                'link': _user_public_link(user),
                'phone': digits,
            }
        return found
    except MaxUserAdapterError:
        raise
    except Exception as exc:
        raise _safe_error(exc, 'Не удалось найти пользователей MAX по телефону.') from None
    finally:
        if client is not None:
            try:
                await client.close()
            except Exception:
                pass


async def _history_messages(client, chat_id: int, own: int | None) -> list[dict]:
    try:
        history = await client.fetch_history(chat_id, backward=50)
    except Exception:
        history = []
    messages = []
    for message in history:
        text = (getattr(message, 'text', None) or '').strip()
        mid = getattr(message, 'id', None)
        if not text or not mid:
            continue
        sender = getattr(message, 'sender', None)
        direction = 'out' if own is not None and sender == own else 'in'
        messages.append({
            'external_id': str(mid),
            'body': text[:50000],
            'direction': direction,
            'sent_at': _message_sent_at(message),
        })
    return messages


async def max_user_call(
    credentials: dict,
    operation: str,
    chat=None,
    body=None,
    known_external_ids=None,
    allowed_phones=None,
    allowed_max_ids=None,
    phone_links=None,
    max_id_links=None,
) -> dict:
    """Sync dialogs that are already in CRM or match client phone / max_id."""
    client = None
    try:
        client = await _connect_web(credentials)
        me = client.me
        own = _own_id(me)
        if operation == 'check':
            return {'identity': _identity_from_me(me)}
        if operation == 'send':
            text = str((body or {}).get('text') or '')
            if not text.strip():
                raise MaxUserAdapterError('Пустое сообщение.')
            if len(text) > 4000:
                raise MaxUserAdapterError('MAX принимает текст до 4000 символов.')
            chat_id = int(str(chat).strip())
            await client.get_chat(chat_id)
            message = await client.send_message(chat_id=chat_id, text=text)
            mid = getattr(message, 'id', None) or str((body or {}).get('key') or chat_id)
            return {'external_id': str(mid)}

        known = {str(x).strip() for x in (known_external_ids or []) if str(x).strip()}
        phones = {phone_digits(x) for x in (allowed_phones or []) if phone_digits(x)}
        max_ids = {str(x).strip() for x in (allowed_max_ids or []) if str(x).strip()}
        phone_links = phone_links or {}
        max_id_links = max_id_links or {}
        if not known and not phones and not max_ids:
            return {'dialogs': [], 'identity': _identity_from_me(me)}

        selected: dict[int, dict] = {}

        def _link_for(*, phone: str = '', max_id: str = '') -> dict:
            link = {}
            if phone and phone in phone_links:
                link.update(phone_links[phone])
            if max_id and max_id in max_id_links:
                for key, value in max_id_links[max_id].items():
                    link.setdefault(key, value)
            return link

        seed_ids = set()
        for value in list(known) + list(max_ids):
            try:
                seed_ids.add(int(value))
            except (TypeError, ValueError):
                continue
        for chat_id in sorted(seed_ids)[:100]:
            try:
                item = await client.get_chat(chat_id)
            except Exception:
                continue
            if item is None:
                continue
            peer_id = _peer_id_for_dialog(item, own)
            peer_key = str(peer_id) if peer_id is not None else str(chat_id)
            link = _link_for(max_id=str(chat_id))
            if not link and peer_id is not None:
                link = _link_for(max_id=peer_key)
            selected[chat_id] = {
                'external_id': str(chat_id),
                'title': _dialog_title(item, ''),
                'messages': await _history_messages(client, chat_id, own),
                **link,
            }

        if phones or max_ids:
            chats = {c.id: c for c in (client.chats or [])}
            try:
                for item in await client.fetch_chats():
                    chats[item.id] = item
            except Exception:
                pass
            peer_map: dict[int, int] = {}
            for item in chats.values():
                if getattr(item, 'type', None) != 'DIALOG':
                    continue
                peer_id = _peer_id_for_dialog(item, own)
                if peer_id is not None:
                    peer_map[int(item.id)] = peer_id
            users = {}
            ids = sorted(set(peer_map.values()))
            for offset in range(0, len(ids), 100):
                try:
                    batch = await client.get_users(ids[offset:offset + 100])
                except Exception:
                    batch = []
                for user in batch:
                    users[user.id] = user
            for chat_id, peer_id in peer_map.items():
                if chat_id in selected:
                    continue
                user = users.get(peer_id)
                user_phone = phone_digits(getattr(user, 'phone', None) or '')
                peer_key = str(peer_id)
                chat_key = str(chat_id)
                matched = False
                link = {}
                if peer_key in max_ids or chat_key in max_ids:
                    matched = True
                    link = _link_for(max_id=peer_key if peer_key in max_ids else chat_key)
                elif user_phone and user_phone in phones:
                    matched = True
                    link = _link_for(phone=user_phone)
                if not matched:
                    continue
                item = chats.get(chat_id)
                title = _dialog_title(item, _user_display_name(user)) if item else (_user_display_name(user) or chat_key)
                selected[chat_id] = {
                    'external_id': chat_key,
                    'title': title,
                    'messages': await _history_messages(client, chat_id, own),
                    **link,
                }
                if len(selected) >= 100:
                    break

        return {'dialogs': list(selected.values()), 'identity': _identity_from_me(me)}
    except MaxUserAdapterError:
        raise
    except Exception as exc:
        raise _safe_error(exc, 'Операция MAX не выполнена. Проверьте сессию и сеть.') from None
    finally:
        if client is not None:
            try:
                await client.close()
            except Exception:
                pass


async def max_request_code(phone: str, *, resend: bool = False, session_data: dict | None = None) -> dict:
    raise MaxUserAdapterError(
        'SMS-вход отключён: код не доходит. Используйте QR (PyMax).'
    )


async def max_send_code(phone: str) -> dict:
    return await max_request_code(phone)


async def max_sign_in(session_data: dict, pending_token: str, phone: str, code: str) -> dict:
    raise MaxUserAdapterError('SMS-вход отключён. Используйте QR.')
