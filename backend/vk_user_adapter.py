"""VK user messaging via official API + user token.

Traffic goes only through VK_SOCKS_PROXY / VK_HTTP_PROXY / MAX_SOCKS_PROXY, never direct
(trust_env=False so global HTTP_PROXY/HTTPS_PROXY is ignored).
Sync allowlist: existing CRM dialogs + peers matching client phone / vk_id.
"""
from __future__ import annotations

import json
import logging
import os
import re
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

import httpx

logger = logging.getLogger('crm.vk_user')

VK_API = 'https://api.vk.com/method'
VK_VERSION = '5.199'


class VkUserAdapterError(Exception):
    pass


def _proxy() -> str | None:
    for key in ('VK_SOCKS_PROXY', 'VK_HTTP_PROXY', 'MAX_SOCKS_PROXY'):
        value = (os.environ.get(key) or '').strip()
        if value:
            return value
    return None


def phone_digits(phone: str) -> str:
    digits = ''.join(ch for ch in str(phone or '') if ch.isdigit())
    if len(digits) == 11 and digits.startswith('8'):
        digits = '7' + digits[1:]
    elif len(digits) == 10:
        digits = '7' + digits
    return digits


def normalize_phone(phone: str) -> str:
    digits = phone_digits(phone)
    if len(digits) < 11:
        raise VkUserAdapterError('Укажите телефон в международном формате, например +79001234567.')
    return '+' + digits


def parse_vk_token(raw: str) -> str:
    value = str(raw or '').strip()
    if value.startswith('https://'):
        try:
            url = urlparse(value)
            if url.hostname not in ('oauth.vk.com', 'oauth.vk.ru') or url.path != '/blank.html':
                raise VkUserAdapterError('Ожидается OAuth-адрес VK (oauth.vk.com/blank.html#…).')
            from urllib.parse import parse_qs

            params = parse_qs(url.fragment)
            value = (params.get('access_token') or [''])[0].strip()
        except VkUserAdapterError:
            raise
        except Exception as exc:
            raise VkUserAdapterError('Некорректный OAuth-адрес VK.') from exc
    if not re.fullmatch(r'[A-Za-z0-9._\-]{20,4096}', value or ''):
        raise VkUserAdapterError('Некорректный пользовательский токен VK.')
    return value


def parse_vk_id(raw: str) -> str:
    value = str(raw or '').strip()
    if not value:
        return ''
    if value.lstrip('-').isdigit():
        return value.lstrip('+')
    try:
        path = urlparse(value if '://' in value else f'https://{value}').path.strip('/')
    except Exception:
        path = value
    path = path.split('?', 1)[0].split('#', 1)[0]
    if path.startswith('id') and path[2:].isdigit():
        return path[2:]
    m = re.search(r'(?:^|/)id(\d+)(?:/|$)', value)
    if m:
        return m.group(1)
    return ''


def credentials_from_token(token: str, browser_state: dict | None = None) -> dict:
    out: dict[str, Any] = {'token': parse_vk_token(token)}
    if isinstance(browser_state, dict) and (
        browser_state.get('cookies') or browser_state.get('origins')
    ):
        out['browser_state'] = browser_state
    return out


def _http() -> httpx.Client:
    proxy = _proxy()
    if not proxy:
        raise VkUserAdapterError(
            'VK требует прокси. Задайте VK_SOCKS_PROXY (например socks5://xray-max:10808).'
        )
    try:
        return httpx.Client(proxy=proxy, timeout=45.0, follow_redirects=True, trust_env=False)
    except Exception as exc:
        raise VkUserAdapterError(f'Не удалось открыть прокси VK ({proxy.split("@")[-1]}).') from exc


def _call(token: str, method: str, **params) -> Any:
    payload = {k: v for k, v in params.items() if v is not None}
    payload.update({'access_token': token, 'v': VK_VERSION})
    with _http() as client:
        response = client.post(f'{VK_API}/{method}', data=payload)
    if response.status_code >= 400:
        raise VkUserAdapterError('VK API недоступен через прокси. Проверьте сеть и токен.')
    try:
        data = response.json()
    except Exception as exc:
        raise VkUserAdapterError('VK вернул некорректный ответ.') from exc
    if 'error' in data:
        err = data['error'] or {}
        code = err.get('error_code')
        msg = str(err.get('error_msg') or '')
        logger.warning('vk api error method=%s code=%s msg=%s', method, code, (msg or '')[:200])
        if code == 5:
            raise VkUserAdapterError(
                'Токен VK истёк или отозван. Если вход был по QR — нажмите «Проверить» '
                '(сессия браузера обновит токен) или войдите по QR заново.'
            )
        if code in (7, 15, 27, 1051):
            raise VkUserAdapterError(
                'VK отказал в доступе к сообщениям. Нужен пользовательский токен с правами messages '
                '(вход по QR на vk.ru/im).'
            )
        if code == 14:
            raise VkUserAdapterError('VK запросил капчу. Повторите позже или смените прокси/IP.')
        if msg and len(msg) < 160:
            raise VkUserAdapterError(msg)
        raise VkUserAdapterError(f'Ошибка VK API (код {code}).')
    return data.get('response')


def _message_sent_at(unix_ts) -> str:
    try:
        ts = int(unix_ts or 0)
    except (TypeError, ValueError):
        ts = 0
    if ts <= 0:
        return datetime.now(timezone.utc).isoformat()
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def _dialog_title(item: dict, profiles: dict[int, dict]) -> str:
    conv = (item or {}).get('conversation') or {}
    peer = conv.get('peer') or {}
    peer_id = peer.get('id')
    chat_settings = conv.get('chat_settings') or {}
    title = (chat_settings.get('title') or '').strip()
    if title:
        return title[:300]
    if peer_id is not None and int(peer_id) in profiles:
        p = profiles[int(peer_id)]
        name = f"{p.get('first_name') or ''} {p.get('last_name') or ''}".strip()
        if name:
            return name[:300]
    return str(peer_id or '')[:300]


async def verify_token(credentials: dict) -> str:
    """Confirm profile + messages access."""
    token = parse_vk_token((credentials or {}).get('token') or '')
    me = _call(token, 'users.get')
    if not me:
        raise VkUserAdapterError('VK не вернул профиль.')
    try:
        _call(token, 'messages.getConversations', count=1, filter='all')
    except VkUserAdapterError as exc:
        text = str(exc)
        if 'сообщен' in text.lower() or 'messages' in text.lower() or 'недействителен' in text.lower():
            raise
        raise VkUserAdapterError(
            'Токен без доступа к сообщениям или уже отозван. Войдите по QR на vk.ru/im.'
        ) from exc
    user = me[0]
    name = f"{user.get('first_name') or ''} {user.get('last_name') or ''}".strip()
    return name or str(user.get('id') or 'VK')


async def lookup_users_by_phones(credentials: dict, phones: list[str]) -> dict[str, dict]:
    """Map phone_digits -> {user_id, name, link} via account.lookupContacts."""
    token = parse_vk_token((credentials or {}).get('token') or '')
    unique: list[str] = []
    seen: set[str] = set()
    for raw in phones:
        digits = phone_digits(raw)
        if len(digits) < 11 or digits in seen:
            continue
        seen.add(digits)
        unique.append(digits)
        if len(unique) >= 80:
            break
    if not unique:
        return {}
    contacts = [{'phone': '+' + d} for d in unique]
    try:
        response = _call(
            token,
            'account.lookupContacts',
            contacts=json.dumps(contacts, ensure_ascii=False),
            service='phone',
        )
    except VkUserAdapterError:
        return {}
    found: dict[str, dict] = {}
    items = (
        response
        if isinstance(response, list)
        else (response or {}).get('found') or (response or {}).get('items') or []
    )
    if isinstance(response, dict) and not items:
        mapping = response.get('contacts') or response.get('phones') or {}
        if isinstance(mapping, dict):
            for phone, user_id in mapping.items():
                digits = phone_digits(phone)
                if digits and user_id:
                    found[digits] = {
                        'user_id': str(int(user_id)),
                        'name': '',
                        'link': f'https://vk.com/id{int(user_id)}',
                        'phone': digits,
                    }
            return found
    for item in items:
        if not isinstance(item, dict):
            continue
        user_id = item.get('id') or item.get('user_id')
        phone = item.get('contact') or item.get('phone') or item.get('phone_number') or ''
        if isinstance(phone, dict):
            phone = phone.get('phone') or ''
        digits = phone_digits(str(phone))
        if not user_id or len(digits) < 11:
            continue
        name = f"{item.get('first_name') or ''} {item.get('last_name') or ''}".strip()
        found[digits] = {
            'user_id': str(int(user_id)),
            'name': name,
            'link': f'https://vk.com/id{int(user_id)}',
            'phone': digits,
        }
    missing = [int(v['user_id']) for v in found.values() if not v.get('name')]
    if missing:
        try:
            users = _call(token, 'users.get', user_ids=','.join(str(i) for i in missing[:100]))
            by_id = {int(u['id']): u for u in (users or [])}
            for row in found.values():
                u = by_id.get(int(row['user_id']))
                if u:
                    row['name'] = f"{u.get('first_name') or ''} {u.get('last_name') or ''}".strip()
        except VkUserAdapterError:
            pass
    return found


async def resolve_screen_names(credentials: dict, names: list[str]) -> dict[str, str]:
    """screen_name / url -> numeric vk_id."""
    token = parse_vk_token((credentials or {}).get('token') or '')
    out: dict[str, str] = {}
    for raw in names:
        parsed = parse_vk_id(raw)
        if parsed:
            out[raw] = parsed
            continue
        value = str(raw or '').strip()
        if not value:
            continue
        try:
            path = urlparse(value if '://' in value else f'https://{value}').path.strip('/')
        except Exception:
            path = value
        screen = path.split('/')[0].split('?')[0]
        if not screen or screen.startswith('id'):
            continue
        try:
            info = _call(token, 'utils.resolveScreenName', screen_name=screen)
        except VkUserAdapterError:
            continue
        if isinstance(info, dict) and info.get('type') == 'user' and info.get('object_id'):
            out[raw] = str(int(info['object_id']))
    return out


async def vk_user_call(
    credentials: dict,
    operation: str,
    chat=None,
    body=None,
    known_external_ids=None,
    allowed_phones=None,
    allowed_vk_ids=None,
    phone_links=None,
    vk_id_links=None,
) -> dict:
    token = parse_vk_token((credentials or {}).get('token') or '')
    if operation == 'check':
        return {'identity': await verify_token(credentials)}
    if operation == 'send':
        text = str((body or {}).get('text') or '')
        if not text.strip():
            raise VkUserAdapterError('Пустое сообщение.')
        if len(text) > 4096:
            raise VkUserAdapterError('VK принимает текст до 4096 символов.')
        peer_id = int(str(chat).strip())
        key = str((body or {}).get('key') or '')
        random_id = abs(hash(key)) % (10**9) if key else abs(hash(text + str(peer_id))) % (10**9)
        mid = _call(token, 'messages.send', peer_id=peer_id, message=text, random_id=random_id)
        return {'external_id': str(mid)}

    known = {str(x).strip() for x in (known_external_ids or []) if str(x).strip()}
    phones = {phone_digits(x) for x in (allowed_phones or []) if len(phone_digits(x)) >= 10}
    vk_ids = {str(x).strip() for x in (allowed_vk_ids or []) if str(x).strip()}
    phone_links = phone_links or {}
    vk_id_links = vk_id_links or {}
    if not known and not phones and not vk_ids:
        identity = await verify_token(credentials)
        return {'dialogs': [], 'identity': identity}

    identity = await verify_token(credentials)

    raw = _call(token, 'messages.getConversations', count=50, extended=1, filter='all')
    items = (raw or {}).get('items') or []
    profiles = {int(p['id']): p for p in ((raw or {}).get('profiles') or []) if p.get('id') is not None}
    selected: dict[str, dict] = {}

    def _link_for(peer_id: str, phone: str = '') -> dict:
        link = {}
        if peer_id in vk_id_links:
            link.update(vk_id_links[peer_id])
        if phone and phone in phone_links:
            for k, v in phone_links[phone].items():
                link.setdefault(k, v)
        return link

    for item in items:
        conv = (item or {}).get('conversation') or {}
        peer = conv.get('peer') or {}
        peer_id = peer.get('id')
        if peer_id is None:
            continue
        peer_key = str(int(peer_id))
        peer_type = peer.get('type') or ''
        is_user = peer_type == 'user' or (isinstance(peer_id, int) and 0 < int(peer_id) < 2_000_000_000)
        if not is_user and peer_key not in known:
            continue
        matched = peer_key in known or peer_key in vk_ids
        if not matched:
            continue
        title = _dialog_title(item, profiles)
        history = _call(token, 'messages.getHistory', peer_id=int(peer_id), count=50) or {}
        messages = []
        for msg in (history.get('items') or []):
            text = (msg.get('text') or '').strip()
            mid = msg.get('id')
            if not text or mid is None:
                continue
            out = bool(msg.get('out'))
            messages.append({
                'external_id': str(mid),
                'body': text[:50000],
                'direction': 'out' if out else 'in',
                'sent_at': _message_sent_at(msg.get('date')),
            })
        selected[peer_key] = {
            'external_id': peer_key,
            'title': title,
            'messages': messages,
            **_link_for(peer_key),
        }

    seed = set()
    for value in list(known) + list(vk_ids):
        try:
            seed.add(int(value))
        except (TypeError, ValueError):
            continue
    for peer_id in sorted(seed):
        key = str(peer_id)
        if key in selected:
            continue
        try:
            history = _call(token, 'messages.getHistory', peer_id=peer_id, count=50) or {}
        except VkUserAdapterError:
            continue
        messages = []
        for msg in (history.get('items') or []):
            text = (msg.get('text') or '').strip()
            mid = msg.get('id')
            if not text or mid is None:
                continue
            messages.append({
                'external_id': str(mid),
                'body': text[:50000],
                'direction': 'out' if msg.get('out') else 'in',
                'sent_at': _message_sent_at(msg.get('date')),
            })
        title = key
        try:
            users = _call(token, 'users.get', user_ids=str(peer_id)) or []
            if users:
                title = f"{users[0].get('first_name') or ''} {users[0].get('last_name') or ''}".strip() or key
        except VkUserAdapterError:
            pass
        selected[key] = {
            'external_id': key,
            'title': title[:300],
            'messages': messages,
            **_link_for(key),
        }
        if len(selected) >= 100:
            break

    return {'dialogs': list(selected.values()), 'identity': identity}


def long_poll_once(credentials: dict, server_state: dict | None = None) -> tuple[dict, list[dict]]:
    """One long-poll cycle. Returns (new_state, events[{external_id,title,messages}])."""
    token = parse_vk_token((credentials or {}).get('token') or '')
    state = dict(server_state or {})
    if not state.get('server'):
        lp = _call(token, 'messages.getLongPollServer', need_pts=0) or {}
        state = {'server': lp.get('server'), 'key': lp.get('key'), 'ts': lp.get('ts')}
    server = state.get('server')
    key = state.get('key')
    ts = state.get('ts')
    if not server or not key or ts is None:
        raise VkUserAdapterError('VK Long Poll недоступен.')
    url = f"https://{server}" if not str(server).startswith('http') else str(server)
    with _http() as client:
        response = client.get(
            url,
            params={'act': 'a_check', 'key': key, 'ts': ts, 'wait': 25, 'mode': 2, 'version': 3},
        )
    try:
        data = response.json()
    except Exception as exc:
        raise VkUserAdapterError('VK Long Poll вернул некорректный ответ.') from exc
    if data.get('failed'):
        lp = _call(token, 'messages.getLongPollServer', need_pts=0) or {}
        return {'server': lp.get('server'), 'key': lp.get('key'), 'ts': lp.get('ts')}, []
    state['ts'] = data.get('ts', ts)
    events = []
    for update in data.get('updates') or []:
        if not isinstance(update, list) or not update or update[0] != 4:
            continue
        if len(update) < 6:
            continue
        mid, flags, peer_id, ts_msg, text = update[1], update[2], update[3], update[4], update[5]
        text = (text or '').strip()
        if not text:
            continue
        out = bool(int(flags) & 2)
        events.append({
            'external_id': str(peer_id),
            'title': str(peer_id),
            'messages': [{
                'external_id': str(mid),
                'body': text[:50000],
                'direction': 'out' if out else 'in',
                'sent_at': _message_sent_at(ts_msg),
            }],
        })
    return state, events
