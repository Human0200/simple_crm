"""Real provider transports. Unsupported operations fail explicitly."""
import asyncio
import json
import os
import re
import threading
from html import unescape
from urllib.parse import parse_qsl, urlparse

import httpx

browser_lock = threading.Lock()


class ChannelError(ValueError):
    pass


def capabilities(provider):
    return {
        'orders': provider == 'kwork',
        'dialogs': provider in ('telegram', 'max', 'vk', 'kwork'),
        'send': provider in ('telegram', 'max', 'vk', 'kwork'),
        'external_import': True,
    }


def _kwork_domain_ok(domain):
    host = str(domain or '').lstrip('.').lower()
    return host == 'kwork.ru' or host.endswith('.kwork.ru')


def _kwork_storage_state(state):
    if not isinstance(state, dict) or not isinstance(state.get('cookies'), list):
        raise ChannelError('Нужен Playwright storage_state с cookies авторизованного Kwork.')
    cookies = [c for c in state['cookies'] if isinstance(c, dict) and _kwork_domain_ok(c.get('domain'))]
    if not cookies:
        raise ChannelError('Нужен Playwright storage_state с cookies авторизованного Kwork.')
    if len(cookies) > 500:
        raise ChannelError('Слишком много cookies.')
    state = dict(state)
    state['cookies'] = cookies
    state['origins'] = [
        o for o in state.get('origins', [])
        if o.get('origin') in ('https://kwork.ru', 'https://www.kwork.ru')
    ]
    return state


def validate_credentials(provider, value):
    if provider == 'kwork':
        login = str(value.get('login', '')).strip()
        password = str(value.get('password', ''))
        has_state = isinstance(value.get('storage_state'), dict) and bool(value.get('storage_state', {}).get('cookies'))
        if login or password:
            if not login or not password:
                raise ChannelError('Укажите и логин, и пароль Kwork.')
            if len(login) > 200 or len(password) > 200:
                raise ChannelError('Логин или пароль слишком длинные.')
            result = {'login': login, 'password': password}
            if has_state:
                result['storage_state'] = _kwork_storage_state(value['storage_state'])
            return result
        return {'storage_state': _kwork_storage_state(value.get('storage_state'))}
    if provider == 'telegram':
        if not str(value.get('api_id', '')).isdigit() or not value.get('api_hash') or not value.get('session'):
            raise ChannelError('Telegram не авторизован. Пройдите вход по телефону и коду.')
        return {'api_id': str(value['api_id']), 'api_hash': str(value['api_hash']), 'session': str(value['session'])}
    if provider == 'max':
        from max_user_adapter import MaxUserAdapterError, credentials_from_token

        session = value.get('session')
        token = str(value.get('token') or '').strip()
        if isinstance(session, dict) and str(session.get('token') or '').strip():
            return {'session': session, 'library': value.get('library') or 'pymax'}
        if token:
            try:
                return credentials_from_token(token, phone=str(value.get('phone') or '').strip() or None)
            except MaxUserAdapterError as exc:
                raise ChannelError(str(exc)) from None
        raise ChannelError('MAX не авторизован. Войдите по QR или вставьте токен сессии.')
    if provider == 'vk':
        from vk_user_adapter import VkUserAdapterError, credentials_from_token as vk_credentials_from_token

        token = str(value.get('token') or '').strip()
        if token:
            try:
                result = vk_credentials_from_token(
                    token,
                    browser_state=value.get('browser_state') if isinstance(value.get('browser_state'), dict) else None,
                )
            except VkUserAdapterError as exc:
                raise ChannelError(str(exc)) from None
            return result
        raise ChannelError('VK не авторизован. Войдите по QR на vk.ru/im.')
    raise ChannelError('Авторизованный сборщик этой площадки пока не реализован. Используйте RSS или внешний импорт.')


def _telegram_auth_error(exc: Exception) -> ChannelError:
    text = str(exc or '')
    upper = text.upper()
    if 'PHONE_NUMBER_INVALID' in upper:
        return ChannelError('Некорректный номер телефона. Укажите номер в международном формате, например +79001234567.')
    if 'PHONE_CODE_INVALID' in upper:
        return ChannelError('Неверный код подтверждения.')
    if 'PHONE_CODE_EXPIRED' in upper:
        return ChannelError('Код подтверждения истёк. Запросите новый код.')
    if 'PHONE_CODE_EMPTY' in upper:
        return ChannelError('Введите код подтверждения.')
    if 'PASSWORD_HASH_INVALID' in upper or 'PASSWORD_INVALID' in upper:
        return ChannelError('Неверный пароль двухфакторной защиты.')
    if 'FLOOD' in upper:
        return ChannelError('Слишком много попыток. Подождите и повторите позже.')
    if 'API_ID_INVALID' in upper:
        return ChannelError('Неверный API ID. Проверьте приложение на my.telegram.org.')
    return ChannelError('Авторизация Telegram не выполнена. Проверьте API ID/hash, телефон и код.')


async def telegram_send_code(api_id: int, api_hash: str, phone: str) -> dict:
    """Official auth.sendCode via Telethon. Returns pending session + phone_code_hash."""
    from telethon import TelegramClient, errors
    from telethon.sessions import StringSession

    phone = str(phone or '').strip()
    if not phone.startswith('+') or len(phone) < 8:
        raise ChannelError('Укажите телефон в международном формате, например +79001234567.')
    client = TelegramClient(
        StringSession(), api_id, api_hash,
        flood_sleep_threshold=0, request_retries=0, connection_retries=1,
    )
    try:
        await client.connect()
        sent = await client.send_code_request(phone)
        return {
            'api_id': str(api_id),
            'api_hash': api_hash,
            'phone': phone,
            'phone_code_hash': sent.phone_code_hash,
            'session': client.session.save(),
            'code_type': type(sent.type).__name__ if sent.type else '',
        }
    except ChannelError:
        raise
    except errors.RPCError as exc:
        raise _telegram_auth_error(exc) from None
    except Exception as exc:
        raise _telegram_auth_error(exc) from None
    finally:
        await client.disconnect()


async def telegram_sign_in(
    api_id: int,
    api_hash: str,
    session: str,
    phone: str,
    phone_code_hash: str,
    code: str | None = None,
    password: str | None = None,
) -> dict:
    """Official auth.signIn / auth.checkPassword via Telethon."""
    from telethon import TelegramClient, errors
    from telethon.sessions import StringSession

    client = TelegramClient(
        StringSession(session), api_id, api_hash,
        flood_sleep_threshold=0, request_retries=0, connection_retries=1,
    )
    try:
        await client.connect()
        if password and not code:
            await client.sign_in(password=password)
        else:
            try:
                await client.sign_in(phone=phone, code=str(code or '').strip(), phone_code_hash=phone_code_hash)
            except errors.SessionPasswordNeededError:
                if not password:
                    return {
                        'needs_password': True,
                        'api_id': str(api_id),
                        'api_hash': api_hash,
                        'phone': phone,
                        'phone_code_hash': phone_code_hash,
                        'session': client.session.save(),
                    }
                await client.sign_in(password=password)
        if not await client.is_user_authorized():
            raise ChannelError('Авторизация Telegram не завершена.')
        me = await client.get_me()
        username = getattr(me, 'username', None)
        identity = f'@{username}' if username else (getattr(me, 'phone', None) or str(me.id))
        return {
            'needs_password': False,
            'credentials': {
                'api_id': str(api_id),
                'api_hash': api_hash,
                'session': client.session.save(),
            },
            'identity': identity,
        }
    except ChannelError:
        raise
    except errors.RPCError as exc:
        raise _telegram_auth_error(exc) from None
    except Exception as exc:
        raise _telegram_auth_error(exc) from None
    finally:
        await client.disconnect()


def telegram_login_send_code(api_id, api_hash, phone):
    return asyncio.run(asyncio.wait_for(telegram_send_code(int(api_id), str(api_hash), phone), timeout=60))


def telegram_login_sign_in(**kwargs):
    return asyncio.run(asyncio.wait_for(
        telegram_sign_in(
            int(kwargs['api_id']),
            str(kwargs['api_hash']),
            kwargs['session'],
            kwargs['phone'],
            kwargs['phone_code_hash'],
            code=kwargs.get('code'),
            password=kwargs.get('password'),
        ),
        timeout=60,
    ))


def _telegram_qr_svg(url: str) -> str:
    import io
    import qrcode
    import qrcode.image.svg

    img = qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage, box_size=8, border=2)
    buf = io.BytesIO()
    img.save(buf)
    return buf.getvalue().decode('utf-8')


def _telegram_identity(me) -> str:
    username = getattr(me, 'username', None)
    return f'@{username}' if username else (getattr(me, 'phone', None) or str(me.id))


async def telegram_qr_start(api_id: int, api_hash: str) -> dict:
    """Official auth.exportLoginToken — returns tg://login URL for QR."""
    from datetime import timezone
    from telethon import TelegramClient, errors
    from telethon.sessions import StringSession

    client = TelegramClient(
        StringSession(), api_id, api_hash,
        flood_sleep_threshold=0, request_retries=0, connection_retries=1,
    )
    try:
        await client.connect()
        qr = await client.qr_login()
        expires = qr.expires
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        return {
            'api_id': str(api_id),
            'api_hash': api_hash,
            'session': client.session.save(),
            'url': qr.url,
            'expires_at': expires.isoformat(),
            'qr_svg': _telegram_qr_svg(qr.url),
        }
    except errors.RPCError as exc:
        raise _telegram_auth_error(exc) from None
    except Exception as exc:
        raise _telegram_auth_error(exc) from None
    finally:
        await client.disconnect()


async def telegram_qr_poll(api_id: int, api_hash: str, session: str, password: str | None = None) -> dict:
    """Poll auth.exportLoginToken until LoginTokenSuccess (or recreate expired token)."""
    from datetime import datetime, timezone
    from telethon import TelegramClient, errors
    from telethon.sessions import StringSession
    from telethon.tl import functions, types

    client = TelegramClient(
        StringSession(session), api_id, api_hash,
        flood_sleep_threshold=0, request_retries=0, connection_retries=1,
    )
    try:
        await client.connect()
        if password:
            try:
                await client.sign_in(password=password)
            except errors.RPCError as exc:
                raise _telegram_auth_error(exc) from None
            if await client.is_user_authorized():
                me = await client.get_me()
                return {
                    'status': 'ready',
                    'needs_password': False,
                    'credentials': {'api_id': str(api_id), 'api_hash': api_hash, 'session': client.session.save()},
                    'identity': _telegram_identity(me),
                }

        if await client.is_user_authorized():
            me = await client.get_me()
            return {
                'status': 'ready',
                'needs_password': False,
                'credentials': {'api_id': str(api_id), 'api_hash': api_hash, 'session': client.session.save()},
                'identity': _telegram_identity(me),
            }

        try:
            resp = await client(functions.auth.ExportLoginTokenRequest(api_id, api_hash, []))
        except errors.SessionPasswordNeededError:
            return {
                'status': 'needs_password',
                'needs_password': True,
                'api_id': str(api_id),
                'api_hash': api_hash,
                'session': client.session.save(),
            }

        if isinstance(resp, types.auth.LoginTokenMigrateTo):
            await client._switch_dc(resp.dc_id)
            resp = await client(functions.auth.ImportLoginTokenRequest(resp.token))

        if isinstance(resp, types.auth.LoginTokenSuccess):
            user = resp.authorization.user
            await client._on_login(user)
            return {
                'status': 'ready',
                'needs_password': False,
                'credentials': {'api_id': str(api_id), 'api_hash': api_hash, 'session': client.session.save()},
                'identity': _telegram_identity(user),
            }

        if isinstance(resp, types.auth.LoginToken):
            expires = datetime.fromtimestamp(resp.expires, tz=timezone.utc)
            now = datetime.now(timezone.utc)
            if expires <= now:
                qr = await client.qr_login()
                expires = qr.expires
                if expires.tzinfo is None:
                    expires = expires.replace(tzinfo=timezone.utc)
                url = qr.url
            else:
                import base64
                url = 'tg://login?token={}'.format(base64.urlsafe_b64encode(resp.token).decode('utf-8').rstrip('='))
            return {
                'status': 'pending',
                'needs_password': False,
                'api_id': str(api_id),
                'api_hash': api_hash,
                'session': client.session.save(),
                'url': url,
                'expires_at': expires.isoformat(),
                'qr_svg': _telegram_qr_svg(url),
            }

        raise ChannelError('Неожиданный ответ Telegram при QR-входе. Попробуйте снова.')
    except ChannelError:
        raise
    except errors.SessionPasswordNeededError:
        return {
            'status': 'needs_password',
            'needs_password': True,
            'api_id': str(api_id),
            'api_hash': api_hash,
            'session': client.session.save(),
        }
    except errors.RPCError as exc:
        raise _telegram_auth_error(exc) from None
    except Exception as exc:
        raise _telegram_auth_error(exc) from None
    finally:
        await client.disconnect()


def telegram_login_qr_start(api_id, api_hash):
    return asyncio.run(asyncio.wait_for(telegram_qr_start(int(api_id), str(api_hash)), timeout=60))


def telegram_login_qr_poll(**kwargs):
    return asyncio.run(asyncio.wait_for(
        telegram_qr_poll(
            int(kwargs['api_id']),
            str(kwargs['api_hash']),
            kwargs['session'],
            password=kwargs.get('password'),
        ),
        timeout=60,
    ))


async def telegram_call(credentials, operation, chat=None, body=None):
    from telethon import TelegramClient
    from telethon.sessions import StringSession
    from telethon.tl.functions.messages import SendMessageRequest

    client = TelegramClient(
        StringSession(credentials['session']),
        int(credentials['api_id']),
        credentials['api_hash'],
        flood_sleep_threshold=0,
        request_retries=0,
        connection_retries=1,
    )
    try:
        await client.connect()
        if not await client.is_user_authorized():
            raise ChannelError('Сессия Telegram истекла. Подключите аккаунт повторно.')
        if operation == 'check':
            user = await client.get_me()
            return {'identity': user.username or str(user.id)}
        if operation in ('send', 'presence', 'resolve'):
            peer_entity = None
            if str(chat).lstrip('-').isdigit():
                async for dialog in client.iter_dialogs(limit=100):
                    if str(dialog.id) == str(chat):
                        peer_entity = dialog.entity
                        break
                if peer_entity is None:
                    try:
                        peer_entity = await client.get_entity(int(chat))
                    except Exception:
                        raise ChannelError(
                            'Диалог не найден среди доступных Telegram-диалогов. Сначала синхронизируйте аккаунт.'
                        ) from None
            else:
                peer_entity = await client.get_entity(chat)
            peer_id = str(getattr(peer_entity, 'id', chat))
            title = (
                ' '.join(filter(None, [getattr(peer_entity, 'first_name', None), getattr(peer_entity, 'last_name', None)])).strip()
                or getattr(peer_entity, 'username', None)
                or peer_id
            )
            if operation == 'resolve':
                from telethon.tl.types import User
                return {
                    'peer_id': peer_id,
                    'title': str(title)[:300],
                    'is_person': isinstance(peer_entity, User) and not peer_entity.bot and not peer_entity.is_self,
                }
            if operation == 'presence':
                return {'presence': telegram_presence(peer_entity), 'peer_id': peer_id}
            import hashlib
            peer = await client.get_input_entity(peer_entity)
            random_id = int.from_bytes(hashlib.sha256(body['key'].encode()).digest()[:8], 'big', signed=True)
            result = await client(SendMessageRequest(peer=peer, message=body['text'], random_id=random_id))
            for update in getattr(result, 'updates', []):
                if getattr(update, 'message', None):
                    return {'external_id': str(update.message.id), 'peer_id': peer_id, 'title': str(title)[:300]}
            return {'external_id': str(getattr(result, 'id', body['key'])), 'peer_id': peer_id, 'title': str(title)[:300]}
        dialogs = []
        async for dialog in client.iter_dialogs(limit=30):
            if not dialog.is_user or dialog.entity.bot or dialog.entity.is_self:
                continue
            messages = []
            async for message in client.iter_messages(dialog.entity, limit=50):
                if message.message:
                    messages.append({
                        'external_id': str(message.id),
                        'body': message.message,
                        'direction': 'out' if message.out else 'in',
                        'sent_at': message.date.isoformat(),
                    })
            dialogs.append({
                'external_id': str(dialog.id),
                'title': dialog.name or str(dialog.id),
                'messages': messages,
                'presence': telegram_presence(dialog.entity),
            })
        return {'dialogs': dialogs}
    finally:
        await client.disconnect()


async def max_user_transport_call(
    credentials,
    operation,
    chat=None,
    body=None,
    known_external_ids=None,
    allowed_phones=None,
    allowed_max_ids=None,
    phone_links=None,
    max_id_links=None,
):
    from max_user_adapter import MaxUserAdapterError, max_user_call

    try:
        return await max_user_call(
            credentials,
            operation,
            chat=chat,
            body=body,
            known_external_ids=known_external_ids,
            allowed_phones=allowed_phones,
            allowed_max_ids=allowed_max_ids,
            phone_links=phone_links,
            max_id_links=max_id_links,
        )
    except MaxUserAdapterError as exc:
        raise ChannelError(str(exc)) from None
    except ChannelError:
        raise
    except Exception:
        raise ChannelError('Операция MAX не выполнена. Проверьте сессию и сеть.') from None


def max_login_send_code(phone, *, resend=False, session_data=None):
    from max_user_adapter import MaxUserAdapterError, max_request_code

    try:
        return asyncio.run(asyncio.wait_for(
            max_request_code(phone, resend=bool(resend), session_data=session_data),
            timeout=60,
        ))
    except MaxUserAdapterError as exc:
        raise ChannelError(str(exc)) from None
    except asyncio.TimeoutError:
        raise ChannelError('MAX не ответил вовремя. Повторите запрос кода.') from None
    except Exception as exc:
        from max_user_adapter import _safe_error
        raise ChannelError(str(_safe_error(exc, 'Не удалось запросить код MAX. Проверьте номер и сеть.'))) from None


def max_login_sign_in(session_data, pending_token, phone, code):
    from max_user_adapter import MaxUserAdapterError, max_sign_in

    try:
        return asyncio.run(asyncio.wait_for(
            max_sign_in(session_data, pending_token, phone, code),
            timeout=60,
        ))
    except MaxUserAdapterError as exc:
        raise ChannelError(str(exc)) from None
    except asyncio.TimeoutError:
        raise ChannelError('MAX не ответил вовремя. Повторите вход.') from None
    except Exception as exc:
        from max_user_adapter import _safe_error
        raise ChannelError(str(_safe_error(exc, 'Вход в MAX не выполнен. Проверьте код и повторите.'))) from None


def max_login_with_token(token, phone=None):
    """Paste token / session JSON — alternative when SMS never arrives on the server IP."""
    from max_user_adapter import (
        MaxUserAdapterError,
        credentials_from_token,
        verify_session_credentials,
    )

    try:
        credentials = credentials_from_token(token, phone=phone)
        identity = asyncio.run(asyncio.wait_for(
            verify_session_credentials(credentials),
            timeout=60,
        ))
        return {'credentials': credentials, 'identity': identity}
    except MaxUserAdapterError as exc:
        raise ChannelError(str(exc)) from None
    except asyncio.TimeoutError:
        raise ChannelError('MAX не ответил вовремя при проверке токена.') from None
    except Exception as exc:
        from max_user_adapter import _safe_error
        raise ChannelError(str(_safe_error(exc, 'Токен MAX не принят. Получите новый через QR или max_login.py.'))) from None


def max_login_qr_start():
    from max_user_adapter import MaxUserAdapterError, max_qr_start

    try:
        return max_qr_start()
    except MaxUserAdapterError as exc:
        raise ChannelError(str(exc)) from None
    except Exception as exc:
        from max_user_adapter import _safe_error
        raise ChannelError(str(_safe_error(exc, 'Не удалось получить QR MAX.'))) from None


def max_login_qr_poll(job_id, password=None):
    from max_user_adapter import MaxUserAdapterError, max_qr_poll

    try:
        return max_qr_poll(job_id, password=password)
    except MaxUserAdapterError as exc:
        raise ChannelError(str(exc)) from None
    except Exception as exc:
        from max_user_adapter import _safe_error
        raise ChannelError(str(_safe_error(exc, 'Ошибка ожидания QR MAX.'))) from None


def max_lookup_phones(credentials, phones):
    from max_user_adapter import MaxUserAdapterError, lookup_users_by_phones

    try:
        return asyncio.run(asyncio.wait_for(
            lookup_users_by_phones(credentials, list(phones or [])),
            timeout=120,
        ))
    except MaxUserAdapterError as exc:
        raise ChannelError(str(exc)) from None
    except asyncio.TimeoutError:
        raise ChannelError('MAX не ответил вовремя при поиске по телефону.') from None
    except Exception as exc:
        from max_user_adapter import _safe_error
        raise ChannelError(str(_safe_error(exc, 'Поиск MAX по телефону не выполнен.'))) from None


def vk_login_with_token(token):
    from vk_user_adapter import VkUserAdapterError, credentials_from_token, verify_token

    try:
        credentials = credentials_from_token(token)
        identity = asyncio.run(asyncio.wait_for(verify_token(credentials), timeout=60))
        return {'credentials': credentials, 'identity': identity}
    except VkUserAdapterError as exc:
        raise ChannelError(str(exc)) from None
    except asyncio.TimeoutError:
        raise ChannelError('VK не ответил вовремя при проверке токена.') from None
    except Exception:
        raise ChannelError('Токен VK не принят. Проверьте токен и прокси.') from None


def vk_login_qr_start():
    from vk_qr_login import VkQrLoginError, vk_qr_start

    try:
        return vk_qr_start()
    except VkQrLoginError as exc:
        raise ChannelError(str(exc)) from None
    except Exception:
        raise ChannelError('Не удалось получить QR VK. Проверьте Chromium и прокси.') from None


def vk_login_qr_poll(job_id, code=None):
    from vk_qr_login import VkQrLoginError, vk_qr_poll

    try:
        return vk_qr_poll(job_id, code=code)
    except VkQrLoginError as exc:
        raise ChannelError(str(exc)) from None
    except Exception:
        raise ChannelError('Ошибка ожидания QR VK.') from None


def vk_ensure_fresh_credentials(credentials):
    """If access_token expired but browser cookies remain, refresh like chatmeld."""
    from vk_user_adapter import VkUserAdapterError, verify_token
    from vk_qr_login import VkQrLoginError, refresh_vk_token

    try:
        identity = asyncio.run(asyncio.wait_for(verify_token(credentials), timeout=45))
        return {'credentials': credentials, 'identity': identity, 'refreshed': False}
    except VkUserAdapterError as exc:
        detail = str(exc).lower()
        if 'истёк' not in detail and 'отозван' not in detail and 'недействителен' not in detail:
            raise ChannelError(str(exc)) from None
        if not isinstance((credentials or {}).get('browser_state'), dict):
            raise ChannelError(
                'Токен VK истёк, а cookies сессии нет. Войдите снова по QR.'
            ) from None
    except asyncio.TimeoutError:
        raise ChannelError('VK не ответил при проверке токена.') from None

    try:
        refreshed = refresh_vk_token(credentials)
    except VkQrLoginError as exc:
        raise ChannelError(str(exc)) from None
    except Exception:
        raise ChannelError('Не удалось обновить сессию VK по cookies. Войдите по QR заново.') from None
    if not refreshed or not refreshed.get('credentials'):
        raise ChannelError('Сессия VK в браузере тоже истекла. Войдите по QR заново.')
    return {
        'credentials': refreshed['credentials'],
        'identity': refreshed.get('identity') or '',
        'refreshed': True,
    }


def vk_lookup_phones(credentials, phones):
    from vk_user_adapter import VkUserAdapterError, lookup_users_by_phones

    try:
        return asyncio.run(asyncio.wait_for(
            lookup_users_by_phones(credentials, list(phones or [])),
            timeout=120,
        ))
    except VkUserAdapterError as exc:
        raise ChannelError(str(exc)) from None
    except asyncio.TimeoutError:
        raise ChannelError('VK не ответил вовремя при поиске по телефону.') from None
    except Exception:
        raise ChannelError('Поиск VK по телефону не выполнен.') from None


async def vk_user_transport_call(
    credentials,
    operation,
    chat=None,
    body=None,
    known_external_ids=None,
    allowed_phones=None,
    allowed_vk_ids=None,
    phone_links=None,
    vk_id_links=None,
):
    from vk_user_adapter import VkUserAdapterError, vk_user_call

    try:
        return await vk_user_call(
            credentials,
            operation,
            chat=chat,
            body=body,
            known_external_ids=known_external_ids,
            allowed_phones=allowed_phones,
            allowed_vk_ids=allowed_vk_ids,
            phone_links=phone_links,
            vk_id_links=vk_id_links,
        )
    except VkUserAdapterError as exc:
        raise ChannelError(str(exc)) from None
    except Exception:
        raise ChannelError('Операция VK не выполнена. Проверьте токен, прокси и сеть.') from None


async def _kwork_sign_in(page, login, password):
    await page.goto('https://kwork.ru/login', wait_until='domcontentloaded', timeout=45000)
    password_field = page.get_by_placeholder('Пароль')
    try:
        await password_field.wait_for(state='visible', timeout=30000)
    except Exception as exc:
        raise ChannelError('Страница входа Kwork недоступна или изменилась.') from exc
    login_field = page.get_by_placeholder('Электронная почта или логин')
    if await login_field.count() == 0:
        login_field = page.locator('input[type=text].input-style.wMax').first
    if await login_field.count() == 0:
        raise ChannelError('Не найдено поле логина на странице Kwork.')
    await login_field.fill(login)
    await password_field.fill(password)
    submit = page.get_by_role('button', name='Войти')
    if await submit.count():
        await submit.click()
    else:
        await password_field.press('Enter')
    try:
        await page.wait_for_url(re.compile(r'kwork\.ru/(?!login)'), timeout=25000)
    except Exception:
        pass
    if '/login' not in page.url and await page.locator('input[type=password]').count() == 0:
        return
    text = ''
    try:
        text = (await page.inner_text('body')).lower()
    except Exception:
        pass
    if 'логин или пароль указаны неверно' in text or 'неверный логин' in text or 'неверный пароль' in text:
        raise ChannelError('Kwork не принял логин или пароль.')
    if 'captcha' in text or await page.locator('iframe[src*="recaptcha"], .g-recaptcha, [class*="captcha"]').count():
        raise ChannelError('Kwork запросил CAPTCHA. Повторите позже или войдите с другого IP.')
    raise ChannelError('Kwork не принял вход. Проверьте логин/пароль или повторите позже.')


def _kwork_cookies(state):
    jar = httpx.Cookies()
    for cookie in state.get('cookies', []):
        name, value = cookie.get('name'), cookie.get('value')
        if not name or value is None:
            continue
        jar.set(
            str(name),
            str(value),
            domain=str(cookie.get('domain') or 'kwork.ru').lstrip('.'),
            path=str(cookie.get('path') or '/'),
        )
    return jar


def _kwork_proxy_url() -> str | None:
    """Proxy for Kwork only — never reuse global HTTP(S)_PROXY (Telegram/API stay direct)."""
    value = (os.getenv('KWORK_HTTP_PROXY') or '').strip()
    return value or None


def _kwork_playwright_proxy() -> dict | None:
    proxy = _kwork_proxy_url()
    if not proxy:
        return None
    return {'server': proxy}


def _kwork_access_blocked(response) -> bool:
    url = str(getattr(response, 'url', '') or '')
    if 'not_access' in url:
        return True
    try:
        text = (response.text or '')[:2000]
    except Exception:
        text = ''
    return 'доступ заблокирован' in text.lower()


def _kwork_raise_if_blocked(response, *, context: str = 'Kwork'):
    if _kwork_access_blocked(response):
        raise ChannelError(
            f'{context}: доступ с IP сервера заблокирован (QRATOR / not_access). '
            'Нужен HTTP(S)-прокси (KWORK_HTTP_PROXY) или другой исходящий IP. '
            'Пока блок активен, синхронизация проектов невозможна.'
        )


def _kwork_client(state, *, anonymous: bool = False):
    kwargs = dict(
        base_url='https://kwork.ru',
        timeout=45,
        follow_redirects=True,
        trust_env=False,
        headers={
            'User-Agent': (
                'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 '
                '(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36'
            ),
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
            'Origin': 'https://kwork.ru',
            'Referer': 'https://kwork.ru/projects',
        },
    )
    if not anonymous:
        kwargs['cookies'] = _kwork_cookies(state)
        kwargs['headers'] = {
            **kwargs['headers'],
            'X-Requested-With': 'XMLHttpRequest',
            'Accept': 'application/json, text/javascript, */*; q=0.01',
            'Referer': 'https://kwork.ru/inbox',
        }
    proxy = _kwork_proxy_url()
    if proxy:
        kwargs['proxy'] = proxy
    return httpx.Client(**kwargs)


def _kwork_state_data(html):
    matched = re.search(r'window\.stateData\s*=\s*', html)
    if not matched:
        return None
    try:
        data, _ = json.JSONDecoder().raw_decode(html[matched.end():])
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _kwork_identity(state_data, dialogs=None):
    if state_data:
        name = state_data.get('userName')
        if name:
            return str(name)
        user = state_data.get('user') or state_data.get('currentUser') or state_data.get('userData')
        if isinstance(user, dict) and (user.get('id') or user.get('userId') or user.get('username')):
            return str(user.get('username') or user.get('id') or user.get('userId'))
        if user:
            return str(user)
    if dialogs:
        member = dialogs[0].get('member_id')
        if member:
            return str(member)
    return 'Kwork'


KWORK_CATEGORY = 11
KWORK_PROJECT_PAGES = 2
KWORK_MAX_OFFERS = 8


def _kwork_offers_count(item):
    """Seller offer count on a want — not views."""
    raw = next((item.get(key) for key in (
        'kwork_count', 'offers_count', 'offersCount', 'offers', 'offerCount',
    ) if item.get(key) is not None), None)
    try:
        return int(str(raw).replace(' ', '').replace('\u00a0', ''))
    except (TypeError, ValueError):
        return None


def _kwork_is_expired(item):
    from datetime import datetime, timezone
    raw = item.get('date_expire') or item.get('dateExpire')
    if raw in (None, '', 0, '0'):
        return False
    try:
        ts = int(raw)
        if ts > 10_000_000_000:
            ts //= 1000
        return datetime.fromtimestamp(ts, timezone.utc) <= datetime.now(timezone.utc)
    except (TypeError, ValueError, OSError, OverflowError):
        return False


def _kwork_orders_from_state(state_data, max_offers=KWORK_MAX_OFFERS):
    wants = state_data.get('wantsListData', {}) if state_data else {}
    items = wants.get('pagination', {}).get('data', wants.get('wants', [])) if isinstance(wants, dict) else []
    if not isinstance(items, list):
        raise ChannelError('Неизвестный формат списка проектов Kwork.')
    orders = []
    for item in items[:100]:
        pid = str(item.get('id', ''))
        if not pid.isdigit():
            continue
        offers = _kwork_offers_count(item)
        if offers is None or offers > max_offers:
            continue
        if _kwork_is_expired(item):
            continue
        description = unescape(re.sub('<[^>]+>', '\n', str(item.get('description', ''))))
        budget = item.get('priceLimit') or item.get('possiblePriceLimit')
        if budget:
            description += '\nБюджет источника: ' + str(budget)
        possible_budget = item.get('possiblePriceLimit')
        if possible_budget and str(possible_budget) != str(budget or ''):
            description += '\nДопустимый бюджет до: ' + str(possible_budget)
        description += f'\nПредложений: {offers}'
        orders.append({
            'title': str(item.get('name', 'Проект Kwork'))[:500],
            'description': description[:50000] or str(item.get('name', 'Проект Kwork')),
            'url': f'https://kwork.ru/projects/{pid}',
            'external_id': pid,
            'offers_count': offers,
        })
    return orders


def _kwork_exchange_params(exchange_url: str | None = None) -> dict:
    """Build /projects query from source URL filters. Bare / default -> IT category (11)."""
    default = {'c': str(KWORK_CATEGORY)}
    if not exchange_url:
        return dict(default)
    try:
        parsed = urlparse(exchange_url)
    except ValueError:
        return dict(default)
    path = (parsed.path or '').rstrip('/') or '/'
    if path != '/projects':
        return dict(default)
    params: dict[str, str] = {}
    for key, value in parse_qsl(parsed.query, keep_blank_values=False):
        if key.lower() == 'page' or value == '':
            continue
        params[key] = value
    return params or dict(default)


def _kwork_fetch_exchange_orders(
    client,
    category=KWORK_CATEGORY,
    pages=KWORK_PROJECT_PAGES,
    max_offers=KWORK_MAX_OFFERS,
    exchange_url: str | None = None,
):
    """Pull active wants from public exchange pages."""
    orders = []
    seen = set()
    complete = True
    base = _kwork_exchange_params(exchange_url)
    if exchange_url is None and category != KWORK_CATEGORY:
        base = {'c': str(category)}
    for page in range(1, pages + 1):
        response = client.get('/projects', params={**base, 'page': page}, headers={'Accept': 'text/html'})
        _kwork_raise_if_blocked(response, context='Биржа Kwork')
        if response.status_code >= 400 or '/login' in str(response.url):
            complete = False
            break
        state_data = _kwork_state_data(response.text)
        if not state_data or 'wantsListData' not in state_data:
            complete = False
            break
        try:
            page_orders = _kwork_orders_from_state(state_data, max_offers=max_offers)
        except ChannelError:
            complete = False
            break
        for order in page_orders:
            if order['external_id'] in seen:
                continue
            seen.add(order['external_id'])
            orders.append(order)
    return orders, complete


def _kwork_message_time(value):
    from datetime import datetime, timezone
    try:
        ts = int(value)
        if ts > 10_000_000_000:
            ts //= 1000
        return datetime.fromtimestamp(ts, timezone.utc).isoformat()
    except (TypeError, ValueError, OSError, OverflowError):
        return None


async def _kwork_login_state(credentials):
    from playwright.async_api import async_playwright
    if not browser_lock.acquire(blocking=False):
        raise ChannelError('Браузерный сборщик занят. Повторите позже.')
    try:
        async with async_playwright() as pw:
            launch_kwargs = {
                'headless': True,
                'chromium_sandbox': True,
                'args': ['--disable-blink-features=AutomationControlled'],
            }
            proxy = _kwork_playwright_proxy()
            if proxy:
                launch_kwargs['proxy'] = proxy
            browser = await pw.chromium.launch(**launch_kwargs)
            try:
                context = await browser.new_context(
                    accept_downloads=False,
                    locale='ru-RU',
                    viewport={'width': 1280, 'height': 800},
                    user_agent='Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36',
                )
                page = await context.new_page()
                await page.add_init_script('Object.defineProperty(navigator, "webdriver", {get: () => undefined})')
                await _kwork_sign_in(page, credentials['login'], credentials['password'])
                state = await context.storage_state()
                state = _kwork_storage_state(state)
                return state
            finally:
                await browser.close()
    finally:
        browser_lock.release()


def _kwork_ensure_state(credentials):
    state = credentials.get('storage_state')
    if isinstance(state, dict) and state.get('cookies'):
        return _kwork_storage_state(state), False
    if not credentials.get('login') or not credentials.get('password'):
        raise ChannelError('Нужен логин/пароль Kwork или загруженная сессия.')
    return asyncio.run(asyncio.wait_for(_kwork_login_state(credentials), timeout=90)), True


def _kwork_post_json(client, path, data=None, *, retries=2):
    import time

    for attempt in range(max(1, retries + 1)):
        response = client.post(path, data=data or {})
        if response.status_code < 400:
            break
        if response.status_code in (429, 500, 502, 503, 504) or (
            response.status_code == 400 and path in ('/getdialogs', '/inbox_more_messages')
        ):
            if attempt < retries:
                time.sleep(1.5 * (attempt + 1))
                continue
        raise ChannelError('Kwork отклонил запрос. Обновите сессию или повторите позже.')
    else:
        raise ChannelError('Kwork отклонил запрос. Обновите сессию или повторите позже.')
    try:
        payload = response.json()
    except ValueError as exc:
        raise ChannelError('Kwork вернул неожиданный ответ.') from exc
    if payload is True or payload is False:
        raise ChannelError('Kwork вернул неожиданный ответ.')
    if isinstance(payload, str):
        raise ChannelError('Kwork вернул ошибку: обновите сессию.')
    return payload


def _kwork_file_entries(item):
    entries = []
    files = item.get('filesArray')
    if isinstance(files, list) and files:
        source = files
    elif isinstance(item.get('files'), dict):
        source = list(item['files'].values())
    else:
        source = []
    for file in source:
        if not isinstance(file, dict):
            continue
        name = str(file.get('name') or file.get('fname') or 'файл').strip() or 'файл'
        url = str(file.get('path') or file.get('url') or '').strip()
        if not url and isinstance(file.get('miniature'), dict):
            url = str(file['miniature'].get('url') or '').strip()
        if not url:
            continue
        if url.startswith('/'):
            url = 'https://kwork.ru' + url
        if not url.startswith('https://kwork.ru/files/'):
            continue
        lower = name.lower()
        kind = 'image' if lower.endswith(('.jpg', '.jpeg', '.png', '.gif', '.webp', '.bmp')) else 'file'
        entries.append({'name': name[:300], 'url': url, 'kind': kind})
    return entries


def _kwork_message_body(item):
    text = unescape(re.sub('<[^>]+>', '\n', str(item.get('message') or ''))).strip()
    parts = [text] if text else []
    for file in _kwork_file_entries(item):
        label = 'изображение' if file['kind'] == 'image' else 'файл'
        parts.append(f"[{label}: {file['name']}]({file['url']})")
    return '\n'.join(parts).strip()


def _kwork_dialogs(client, self_id=None):
    payload = _kwork_post_json(client, '/getdialogs')
    if not payload.get('success'):
        raise ChannelError('Не удалось получить диалоги Kwork. Проверьте авторизацию.')
    rows = payload.get('data', {}).get('rows', [])
    if not isinstance(rows, list):
        raise ChannelError('Неизвестный формат списка диалогов Kwork.')
    if self_id is None and rows:
        try:
            self_id = int(rows[0].get('member_id') or 0) or None
        except (TypeError, ValueError):
            self_id = None
    dialogs = []
    for row in rows[:50]:
        user_id = row.get('user_id') or row.get('USERID')
        username = str(row.get('username') or user_id or '').strip()
        if not user_id or not username:
            continue
        messages = []
        try:
            history = _kwork_post_json(client, '/inbox_more_messages', {'userId': str(user_id)})
        except ChannelError:
            dialogs.append({
                'external_id': str(user_id),
                'title': username[:300],
                'messages': [],
                'presence': {'state': 'online' if row.get('is_online') else 'offline'},
            })
            continue
        if history.get('success'):
            for item in (history.get('data', {}).get('messages') or [])[-50:]:
                mid = item.get('MID') or item.get('id')
                text = _kwork_message_body(item)
                if mid is None or not text:
                    continue
                try:
                    from_id = int(item.get('MSGFROM') or 0)
                except (TypeError, ValueError):
                    from_id = 0
                if self_id:
                    direction = 'out' if from_id == self_id else 'in'
                else:
                    direction = 'in' if str(item.get('mfrom') or '') == username else 'out'
                entry = {
                    'external_id': str(mid),
                    'body': text[:50000],
                    'direction': direction,
                }
                sent_at = _kwork_message_time(item.get('time'))
                if sent_at:
                    entry['sent_at'] = sent_at
                messages.append(entry)
        dialogs.append({
            'external_id': str(user_id),
            'title': username[:300],
            'messages': messages,
            'presence': {'state': 'online' if row.get('is_online') else 'offline'},
        })
    return dialogs, self_id


def _kwork_csrf_and_msgto(client, username, user_id):
    response = client.get(f'/inbox/{username}', headers={'Accept': 'text/html'})
    if '/login' in str(response.url):
        raise ChannelError('Сессия Kwork истекла. Обновите логин/пароль или сессию.')
    html = response.text
    token = (
        re.search(r'name=["\']csrftoken["\'][^>]*value=["\']([^"\']+)["\']', html)
        or re.search(r'value=["\']([^"\']+)["\'][^>]*name=["\']csrftoken["\']', html)
    )
    msgto = re.search(r'name=["\']msgto["\'][^>]*value=["\']([^"\']+)["\']', html)
    if not token:
        raise ChannelError('Не удалось получить CSRF-токен Kwork для отправки.')
    return token.group(1), (msgto.group(1) if msgto else str(user_id))


def _kwork_send(client, chat, body, dialogs=None):
    if len(body['text']) > 4000:
        raise ChannelError('Kwork принимает текст сообщения до 4000 символов.')
    user_id = str(chat)
    username = None
    for dialog in dialogs or []:
        if str(dialog.get('external_id')) == user_id:
            username = dialog.get('title')
            break
    if not username:
        payload = _kwork_post_json(client, '/getdialogs')
        for row in payload.get('data', {}).get('rows', []) if payload.get('success') else []:
            if str(row.get('user_id') or row.get('USERID')) == user_id:
                username = row.get('username')
                break
    if not username:
        raise ChannelError('Диалог Kwork не найден. Сначала синхронизируйте аккаунт.')
    csrf, msgto = _kwork_csrf_and_msgto(client, username, user_id)
    response = client.post(
        '/sendmessage',
        data={
            'csrftoken': csrf,
            'submg': '1',
            'msgto': msgto,
            'kworkId': '',
            'message_body': body['text'],
            'option_submitmode': '1',
            'message_message_format': '',
        },
        headers={'Referer': f'https://kwork.ru/inbox/{username}'},
    )
    if response.status_code >= 400:
        raise ChannelError('Kwork не принял сообщение. Проверьте диалог на площадке перед повтором.')
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    if isinstance(payload, dict) and payload.get('success') is False:
        raise ChannelError(str(payload.get('message') or 'Kwork отклонил отправку сообщения.'))
    if isinstance(payload, dict):
        for key in ('message_id', 'MID', 'id'):
            data = payload.get('data') if isinstance(payload.get('data'), dict) else payload
            if isinstance(data, dict) and data.get(key) is not None:
                return {'external_id': str(data[key])}
    return {'external_id': body.get('key') or f'kwork-{user_id}'}


def _kwork_relogin(credentials, client):
    if not credentials.get('login') or not credentials.get('password'):
        raise ChannelError('Kwork требует повторный вход или проверку CAPTCHA. Обновите логин/пароль или сессию.')
    state = asyncio.run(asyncio.wait_for(_kwork_login_state(credentials), timeout=90))
    client.cookies = _kwork_cookies(state)
    return state


def kwork_call(credentials, operation='sync', chat=None, body=None, exchange_url=None, max_offers=None):
    state, refreshed = _kwork_ensure_state(credentials)
    with _kwork_client(state) as client:
        if operation == 'send':
            inbox = client.get('/inbox', headers={'Accept': 'text/html'})
            _kwork_raise_if_blocked(inbox, context='Kwork')
            if '/login' in str(inbox.url):
                state = _kwork_relogin(credentials, client)
                refreshed = True
            result = _kwork_send(client, chat, body)
            if refreshed:
                result['storage_state'] = state
            return result
        projects = client.get('/seller/projects', headers={'Accept': 'text/html'})
        if _kwork_access_blocked(projects):
            with _kwork_client(state, anonymous=True) as anon:
                probe = anon.get(
                    '/projects',
                    params=_kwork_exchange_params(exchange_url),
                    headers={'Accept': 'text/html'},
                )
                _kwork_raise_if_blocked(probe, context='Биржа Kwork')
        if '/login' in str(projects.url):
            state = _kwork_relogin(credentials, client)
            refreshed = True
            projects = client.get('/seller/projects', headers={'Accept': 'text/html'})
            _kwork_raise_if_blocked(projects, context='Kwork')
            if '/login' in str(projects.url):
                raise ChannelError('Kwork требует повторный вход или проверку CAPTCHA. Обновите логин/пароль или сессию.')
        state_data = _kwork_state_data(projects.text)
        if not state_data and operation == 'check':
            inbox = client.get('/inbox', headers={'Accept': 'text/html'})
            _kwork_raise_if_blocked(inbox, context='Kwork')
            if '/login' in str(inbox.url):
                raise ChannelError('Авторизация Kwork не подтверждена. Обновите сессию или адаптер.')
            state_data = _kwork_state_data(inbox.text) or {}
        identity = _kwork_identity(state_data)
        result = {'identity': identity, 'storage_state': state}
        if operation == 'check':
            probe = _kwork_post_json(client, '/getdialogs')
            if not probe.get('success'):
                raise ChannelError('Авторизация Kwork не подтверждена. Обновите сессию или адаптер.')
            return result
        offer_cap = KWORK_MAX_OFFERS if max_offers is None else max(1, min(200, int(max_offers)))
        with _kwork_client(state, anonymous=True) as exchange_client:
            orders, snapshot_complete = _kwork_fetch_exchange_orders(
                exchange_client, exchange_url=exchange_url, max_offers=offer_cap
            )
        result['orders'] = orders
        result['orders_snapshot_complete'] = snapshot_complete
        result['max_offers'] = offer_cap
        try:
            dialogs, _self_id = _kwork_dialogs(client)
            result['dialogs'] = dialogs
        except ChannelError as exc:
            if 'заблокирован' in str(exc).lower() or 'not_access' in str(exc).lower():
                raise
            result['dialogs'] = []
            result['dialogs_error'] = 'inbox_throttled'
        return result


def execute(
    provider,
    credentials,
    operation='sync',
    chat=None,
    body=None,
    cursor=None,
    exchange_url=None,
    max_offers=None,
    known_external_ids=None,
    allowed_phones=None,
    allowed_max_ids=None,
    allowed_vk_ids=None,
    phone_links=None,
    max_id_links=None,
    vk_id_links=None,
):
    try:
        if provider == 'telegram':
            return asyncio.run(asyncio.wait_for(telegram_call(credentials, operation, chat, body), timeout=90))
        if provider == 'max':
            try:
                return asyncio.run(asyncio.wait_for(
                    max_user_transport_call(
                        credentials,
                        operation,
                        chat,
                        body,
                        known_external_ids=known_external_ids,
                        allowed_phones=allowed_phones,
                        allowed_max_ids=allowed_max_ids,
                        phone_links=phone_links,
                        max_id_links=max_id_links,
                    ),
                    timeout=90,
                ))
            except ChannelError:
                raise
            except Exception:
                raise ChannelError('Операция MAX не выполнена. Проверьте сессию и сеть.') from None
        if provider == 'vk':
            try:
                return asyncio.run(asyncio.wait_for(
                    vk_user_transport_call(
                        credentials,
                        operation,
                        chat,
                        body,
                        known_external_ids=known_external_ids,
                        allowed_phones=allowed_phones,
                        allowed_vk_ids=allowed_vk_ids,
                        phone_links=phone_links,
                        vk_id_links=vk_id_links,
                    ),
                    timeout=90,
                ))
            except ChannelError:
                raise
            except Exception:
                raise ChannelError('Операция VK не выполнена. Проверьте токен, прокси и сеть.') from None
        if provider == 'kwork':
            if operation not in ('sync', 'check', 'send'):
                raise ChannelError('Операция для этой площадки пока не поддерживается.')
            return kwork_call(
                credentials, operation, chat, body, exchange_url=exchange_url, max_offers=max_offers
            )
        raise ChannelError('Операция для этой площадки пока не поддерживается.')
    except ChannelError:
        raise
    except Exception:
        raise ChannelError(
            'Подключение не выполнено. Проверьте сессию, доступ и ответ площадки. '
            'Сообщение могло быть принято: проверьте диалог перед повтором.'
        ) from None


def telegram_presence(entity):
    from datetime import datetime, timezone
    status = getattr(entity, 'status', None)
    name = type(status).__name__
    result = {
        'state': {
            'UserStatusOnline': 'online',
            'UserStatusOffline': 'offline',
            'UserStatusRecently': 'recently',
            'UserStatusLastWeek': 'last_week',
            'UserStatusLastMonth': 'last_month',
        }.get(name, 'hidden'),
        'observed_at': datetime.now(timezone.utc).isoformat(),
    }
    for attr, key in [('was_online', 'last_seen'), ('expires', 'expires_at')]:
        value = getattr(status, attr, None)
        if value:
            result[key] = value.isoformat()
    return result
