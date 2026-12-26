"""VK QR login via headless Chromium.

Opens vk.ru/im, captures the id.vk.ru QR, waits for messages.* access_token
on network requests after the user scans in the VK mobile app.
"""
from __future__ import annotations

import base64
import logging
import os
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

logger = logging.getLogger('crm.vk_qr')

KATE_MOBILE_CLIENT_ID = 2685278
KATE_MOBILE_SCOPE = 1073737727

_QR_LOCK = threading.Lock()
_QR_JOBS: dict[str, '_VkQrJob'] = {}


class VkQrLoginError(Exception):
    pass


def kate_oauth_url() -> str:
    params = {
        'client_id': str(KATE_MOBILE_CLIENT_ID),
        'display': 'page',
        'redirect_uri': 'https://oauth.vk.com/blank.html',
        'scope': str(KATE_MOBILE_SCOPE),
        'response_type': 'token',
        'v': '5.199',
        'revoke': '1',
    }
    return f'https://oauth.vk.com/authorize?{urlencode(params)}'


def token_from_vk_request(url: str, body: str | None = None, authorization: str | None = None) -> str:
    """Extract access_token from VK API request (messages.* / execute)."""
    try:
        target = urlparse(url)
        if target.scheme != 'https':
            return ''
        host = (target.hostname or '').lower()
        if host not in ('api.vk.ru', 'api.vk.com', 'web.api.vk.ru', 'web.api.vk.com'):
            return ''
        if not re.fullmatch(r'/method/(messages\.[A-Za-z]+|execute)', target.path or ''):
            return ''
        params = parse_qs(target.query)
        token = (params.get('access_token') or [''])[0]
        if not token and body:
            raw = body.strip()
            if raw.startswith('{'):
                import json

                try:
                    token = str((json.loads(raw) or {}).get('access_token') or '')
                except Exception:
                    token = ''
            else:
                token = (parse_qs(raw).get('access_token') or [''])[0]
        if not token and authorization:
            m = re.match(r'^Bearer\s+(\S+)$', authorization.strip(), re.I)
            token = m.group(1) if m else ''
        token = (token or '').strip()
        if re.fullmatch(r'[A-Za-z0-9._\-]{20,4096}', token or ''):
            return token
    except Exception:
        return ''
    return ''


def _proxy_server() -> str | None:
    for key in ('VK_SOCKS_PROXY', 'VK_HTTP_PROXY', 'MAX_SOCKS_PROXY'):
        value = (os.environ.get(key) or '').strip()
        if value:
            return value
    return None


def _is_vk_host(host: str) -> bool:
    value = (host or '').lower().lstrip('.')
    return bool(re.search(r'(?:^|\.)vk\.(?:ru|com)$', value))


async def capture_browser_state(context) -> dict:
    """Persist VK cookies/origins so an expired API token can be refreshed."""
    state = await context.storage_state()
    cookies = [
        cookie
        for cookie in (state.get('cookies') or [])
        if _is_vk_host(str(cookie.get('domain') or ''))
    ]
    origins = []
    for origin in state.get('origins') or []:
        try:
            host = urlparse(str(origin.get('origin') or '')).hostname or ''
        except Exception:
            continue
        if _is_vk_host(host):
            origins.append(origin)
    return {'cookies': cookies, 'origins': origins}


def _qr_svg(url: str) -> str:
    import qrcode
    from qrcode.image.svg import SvgPathImage

    qr = qrcode.QRCode(version=None, box_size=6, border=2)
    qr.add_data(url)
    qr.make(fit=True)
    img = qr.make_image(image_factory=SvgPathImage)
    return img.to_string().decode('utf-8') if isinstance(img.to_string(), bytes) else str(img.to_string())


@dataclass
class _VkQrJob:
    job_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    stop: threading.Event = field(default_factory=threading.Event)
    ready_qr: threading.Event = field(default_factory=threading.Event)
    done: threading.Event = field(default_factory=threading.Event)
    qr_url: str = ''
    qr_svg: str = ''
    qr_png: str = ''
    credentials: dict | None = None
    identity: str = ''
    error: str = ''
    needs_code: bool = False
    awaiting_confirm: bool = False
    pending_code: str = ''
    code_lock: threading.Lock = field(default_factory=threading.Lock)
    thread: threading.Thread | None = None
    _loop: Any = None


async def _decode_qr_png(page, png: bytes) -> str:
    b64 = base64.b64encode(png).decode('ascii')
    try:
        value = await page.evaluate(
            """async (b64) => {
              if (!('BarcodeDetector' in window)) return '';
              const bin = atob(b64);
              const bytes = new Uint8Array(bin.length);
              for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
              const blob = new Blob([bytes], { type: 'image/png' });
              const bitmap = await createImageBitmap(blob);
              const detector = new BarcodeDetector({ formats: ['qr_code'] });
              const codes = await detector.detect(bitmap);
              return (codes[0] && codes[0].rawValue) || '';
            }""",
            b64,
        )
    except Exception:
        return ''
    value = str(value or '').strip()
    if not value:
        return ''
    try:
        parsed = urlparse(value)
        host = (parsed.hostname or '').lower()
        if parsed.scheme == 'https' and host in ('qr.vk.ru', 'qr.vk.com', 'id.vk.ru', 'id.vk.com'):
            return value
    except Exception:
        return ''
    return ''


async def _qr_on_page(page) -> tuple[str, str]:
    for frame in page.frames:
        try:
            host = urlparse(frame.url).hostname or ''
        except Exception:
            continue
        if host not in ('id.vk.ru', 'id.vk.com'):
            continue
        images = frame.locator(
            'svg[class*="QRCode__image"], canvas, img[alt*="QR"], img[alt*="qr"]'
        )
        try:
            count = await images.count()
        except Exception:
            count = 0
        for index in range(min(count, 8)):
            image = images.nth(index)
            try:
                bounds = await image.bounding_box()
            except Exception:
                bounds = None
            if not bounds:
                continue
            w, h = bounds.get('width', 0), bounds.get('height', 0)
            if w < 90 or h < 90 or w > 600 or h > 600:
                continue
            try:
                png = await image.screenshot(timeout=1500)
            except Exception:
                continue
            if not png:
                continue
            data_url = 'data:image/png;base64,' + base64.b64encode(png).decode('ascii')
            decoded = await _decode_qr_png(page, png)
            return decoded, data_url
    return '', ''


_CODE_INPUT_SEL = (
    'input[name="otp-cell"]:visible, input[autocomplete="one-time-code"]:visible, '
    'input[name="code"]:visible, input[name="otp"]:visible, '
    'input[name="auth_code"]:visible, input[name="otp_code"]:visible, '
    'input[inputmode="numeric"][maxlength="6"]:visible, '
    'input[inputmode="numeric"][maxlength="1"]:visible, '
    'input[type="tel"][maxlength="6"]:visible, '
    'input[type="text"][inputmode="numeric"]:visible'
)


async def _frames_need_code(page) -> bool:
    for frame in page.frames:
        try:
            host = (urlparse(frame.url).hostname or '').lower()
        except Exception:
            continue
        if host not in ('vk.ru', 'vk.com', 'id.vk.ru', 'id.vk.com'):
            continue
        try:
            text = await frame.locator('body').inner_text(timeout=800)
        except Exception:
            text = ''
        if re.search(
            r'код\s+из\s+приложени|введите\s+код|код\s+подтвержден|confirmation\s+code|enter\s+the\s+code',
            text or '',
            re.I,
        ):
            return True
        loc = frame.locator(_CODE_INPUT_SEL)
        try:
            if await loc.count() > 0:
                return True
        except Exception:
            pass
    return False


async def _qr_still_visible(page) -> bool:
    for frame in page.frames:
        try:
            host = (urlparse(frame.url).hostname or '').lower()
        except Exception:
            continue
        if host not in ('id.vk.ru', 'id.vk.com'):
            continue
        images = frame.locator(
            'svg[class*="QRCode__image"], canvas, img[alt*="QR"], img[alt*="qr"]'
        )
        try:
            count = await images.count()
        except Exception:
            count = 0
        for index in range(min(count, 8)):
            try:
                bounds = await images.nth(index).bounding_box()
            except Exception:
                bounds = None
            if bounds and 90 <= bounds.get('width', 0) <= 600 and 90 <= bounds.get('height', 0) <= 600:
                return True
    return False


async def _submit_confirmation_code(context, code: str, submitted: dict) -> bool:
    digits = re.sub(r'\D', '', str(code or ''))
    if not re.fullmatch(r'\d{4,8}', digits):
        raise VkQrLoginError('Код подтверждения VK: 4–8 цифр с телефона.')
    entered = False
    for page in context.pages:
        for frame in page.frames:
            try:
                host = urlparse(frame.url).hostname or ''
            except Exception:
                continue
            if host not in ('vk.ru', 'vk.com', 'id.vk.ru', 'id.vk.com'):
                continue
            inputs = frame.locator(_CODE_INPUT_SEL)
            try:
                count = await inputs.count()
            except Exception:
                count = 0
            if count == 0:
                continue
            use_cells = count >= 4
            if count == 1:
                try:
                    if await inputs.get_attribute('maxlength') == '1':
                        continue
                except Exception:
                    pass
                use_cells = False
            if use_cells and count not in (4, 5, 6, 7, 8):
                use_cells = False
            try:
                current = await inputs.evaluate_all(
                    """(elements) => elements.map((el) => el.value || '').join('')"""
                )
            except Exception:
                current = ''
            if submitted.get(id(frame)) == current == digits:
                continue
            if use_cells:
                n = min(count, len(digits))
                for i in range(n):
                    await inputs.nth(i).fill(digits[i], timeout=5000)
            else:
                await inputs.first.fill(digits, timeout=5000)
            submitted[id(frame)] = digits
            entered = True
            try:
                button = frame.get_by_role(
                    'button',
                    name=re.compile(
                        r'^(?:Продолжить|Подтвердить|Войти|Continue|Confirm|Sign in)$',
                        re.I,
                    ),
                )
                if await button.count():
                    await button.first.click(timeout=5000)
                else:
                    await inputs.last.press('Enter', timeout=5000)
            except Exception:
                pass
    return entered


async def _run_qr_job(job: _VkQrJob) -> None:
    import asyncio
    from playwright.async_api import async_playwright

    job._loop = asyncio.get_running_loop()
    candidate = ''
    last_qr = ''
    last_png = ''
    signed_in = False
    opened_messages = False
    submitted: dict = {}
    deadline = time.monotonic() + 180

    proxy = _proxy_server()
    launch_kwargs: dict[str, Any] = {'headless': True, 'chromium_sandbox': True}
    context_kwargs: dict[str, Any] = {'viewport': {'width': 1280, 'height': 900}}
    if proxy:
        context_kwargs['proxy'] = {'server': proxy}

    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(**launch_kwargs)
            try:
                context = await browser.new_context(**context_kwargs)

                def on_request(request):
                    nonlocal candidate
                    if (last_qr or last_png) and not candidate:
                        try:
                            path = urlparse(request.url).path
                        except Exception:
                            path = ''
                        if not signed_in and path == '/method/execute':
                            return
                        found = token_from_vk_request(
                            request.url,
                            request.post_data,
                            (request.headers or {}).get('authorization'),
                        )
                        if found:
                            candidate = found

                context.on('request', on_request)
                page = await context.new_page()
                await page.goto('https://vk.ru/im', wait_until='domcontentloaded', timeout=30000)

                while time.monotonic() < deadline and not job.stop.is_set():
                    if candidate:
                        from vk_user_adapter import credentials_from_token, verify_token

                        browser_state = await capture_browser_state(context)
                        credentials = credentials_from_token(candidate, browser_state=browser_state)
                        identity = await verify_token(credentials)
                        job.credentials = credentials
                        job.identity = identity
                        job.done.set()
                        return

                    qr_shown = bool(last_qr or last_png)
                    if qr_shown:
                        try:
                            has_im = await page.locator(
                                'a[href="/im"], a[href^="/im/"], a[href^="/im?"]'
                            ).evaluate_all(
                                """(links) => links.some((link) => {
                                  const b = link.getBoundingClientRect();
                                  return b.width > 0 && b.height > 0;
                                })"""
                            )
                        except Exception:
                            has_im = False
                        if has_im:
                            signed_in = True
                            if not opened_messages:
                                opened_messages = True
                                await page.goto(
                                    'https://vk.ru/im',
                                    wait_until='domcontentloaded',
                                    timeout=30000,
                                )

                    try:
                        if qr_shown:
                            wants_code = await _frames_need_code(page)
                            still_qr = await _qr_still_visible(page)
                            if wants_code:
                                if not job.needs_code:
                                    job.needs_code = True
                                    job.awaiting_confirm = True
                                    job.ready_qr.set()
                            elif not still_qr and not job.awaiting_confirm:
                                job.awaiting_confirm = True
                                job.ready_qr.set()
                        with job.code_lock:
                            code = job.pending_code
                            job.pending_code = ''
                        if code:
                            job.needs_code = True
                            job.awaiting_confirm = True
                            await _submit_confirmation_code(context, code, submitted)
                    except VkQrLoginError as exc:
                        logger.warning('vk qr code submit: %s', exc)
                        job.error = ''
                    except Exception:
                        pass

                    qr_url, png = await _qr_on_page(page)
                    if png and (qr_url != last_qr or png != last_png):
                        last_png = png
                        job.qr_png = png
                        if qr_url:
                            last_qr = qr_url
                            job.qr_url = qr_url
                            try:
                                job.qr_svg = _qr_svg(qr_url)
                            except Exception:
                                job.qr_svg = ''
                        job.ready_qr.set()

                    await asyncio.sleep(0.75)

                if job.stop.is_set():
                    job.error = 'QR-вход VK отменён.'
                elif last_qr or last_png:
                    job.error = (
                        'Время QR-входа VK истекло. Подтвердите вход в приложении VK на телефоне и повторите.'
                    )
                else:
                    job.error = (
                        'VK не показал QR-код. Страница входа могла измениться или запросить доп. проверку. '
                        'Повторите «Показать QR».'
                    )
                job.ready_qr.set()
                job.done.set()
            finally:
                await browser.close()
    except VkQrLoginError as exc:
        job.error = str(exc)
        job.ready_qr.set()
        job.done.set()
    except Exception as exc:
        logger.exception('vk qr login failed')
        msg = str(exc)
        if 'Executable doesn' in msg or 'playwright' in msg.lower():
            job.error = 'Chromium для QR VK не установлен. На сервере: playwright install chromium.'
        else:
            job.error = 'Не удалось завершить QR-вход VK. Повторите QR.'
        job.ready_qr.set()
        job.done.set()


def refresh_vk_token(credentials: dict, timeout: float = 25.0) -> dict | None:
    """Re-open vk.ru/im with saved cookies and capture a fresh access_token."""
    import asyncio

    previous = str((credentials or {}).get('token') or '').strip()
    state = (credentials or {}).get('browser_state')
    if not isinstance(state, dict) or not (state.get('cookies') or state.get('origins')):
        return None

    async def _run() -> dict | None:
        from playwright.async_api import async_playwright
        from vk_user_adapter import credentials_from_token, verify_token

        proxy = _proxy_server()
        launch_kwargs: dict[str, Any] = {'headless': True, 'chromium_sandbox': True}
        context_kwargs: dict[str, Any] = {
            'viewport': {'width': 1280, 'height': 900},
            'storage_state': state,
        }
        if proxy:
            context_kwargs['proxy'] = {'server': proxy}
        candidates: set[str] = set()
        rejected = {previous} if previous else set()
        deadline = time.monotonic() + timeout

        async with async_playwright() as pw:
            browser = await pw.chromium.launch(**launch_kwargs)
            try:
                context = await browser.new_context(**context_kwargs)

                def on_request(request):
                    found = token_from_vk_request(
                        request.url,
                        request.post_data,
                        (request.headers or {}).get('authorization'),
                    )
                    if found and found not in rejected:
                        candidates.add(found)

                context.on('request', on_request)
                page = await context.new_page()
                await page.goto('https://vk.ru/im', wait_until='domcontentloaded', timeout=int(timeout * 1000))
                while time.monotonic() < deadline:
                    try:
                        host = (urlparse(page.url).hostname or '').lower()
                    except Exception:
                        host = ''
                    if host and not _is_vk_host(host):
                        return None
                    for token in list(candidates):
                        candidates.discard(token)
                        rejected.add(token)
                        try:
                            creds = credentials_from_token(token)
                            identity = await verify_token(creds)
                        except Exception:
                            continue
                        browser_state = await capture_browser_state(context)
                        return {
                            'credentials': credentials_from_token(token, browser_state=browser_state),
                            'identity': identity,
                        }
                    await asyncio.sleep(0.2)
            finally:
                await browser.close()
        return None

    try:
        return asyncio.run(_run())
    except Exception as exc:
        logger.exception('vk session refresh failed')
        raise VkQrLoginError(
            'Не удалось обновить токен VK по сохранённой сессии. Войдите по QR заново.'
        ) from exc


def vk_qr_start() -> dict:
    job = _VkQrJob()
    with _QR_LOCK:
        _QR_JOBS[job.job_id] = job

    def runner():
        import asyncio

        try:
            asyncio.run(_run_qr_job(job))
        except Exception as exc:
            job.error = str(exc)
            job.ready_qr.set()
            job.done.set()

    job.thread = threading.Thread(target=runner, name=f'vk-qr-{job.job_id}', daemon=True)
    job.thread.start()
    if not job.ready_qr.wait(timeout=90):
        job.stop.set()
        with _QR_LOCK:
            _QR_JOBS.pop(job.job_id, None)
        raise VkQrLoginError('VK не выдал QR вовремя. Повторите.')
    if job.error and not job.qr_png and not job.qr_url and not job.credentials:
        with _QR_LOCK:
            _QR_JOBS.pop(job.job_id, None)
        raise VkQrLoginError(job.error)
    return {
        'job_id': job.job_id,
        'url': job.qr_url or '',
        'qr_svg': job.qr_svg or '',
        'qr_png': job.qr_png or '',
        'status': 'needs_code' if job.needs_code else ('awaiting_confirm' if job.awaiting_confirm else 'pending'),
        'needs_code': job.needs_code,
        'awaiting_confirm': job.awaiting_confirm,
    }


def vk_qr_poll(job_id: str, code: str | None = None) -> dict:
    with _QR_LOCK:
        job = _QR_JOBS.get(str(job_id or ''))
    if not job:
        raise VkQrLoginError('QR-сессия VK истекла. Запросите код заново.')
    digits = re.sub(r'\D', '', str(code or ''))
    if digits:
        job.awaiting_confirm = True
        job.needs_code = True
        with job.code_lock:
            job.pending_code = digits
    if job.done.is_set():
        with _QR_LOCK:
            _QR_JOBS.pop(job.job_id, None)
        if job.error or not job.credentials:
            raise VkQrLoginError(job.error or 'QR-вход VK не выполнен.')
        return {
            'status': 'ready',
            'credentials': job.credentials,
            'identity': job.identity or 'VK',
        }
    if job.needs_code:
        return {
            'status': 'needs_code',
            'needs_code': True,
            'awaiting_confirm': True,
            'job_id': job.job_id,
            'url': job.qr_url or '',
            'qr_svg': job.qr_svg or '',
            'qr_png': job.qr_png or '',
            'hint': 'Введите код с телефона в поле ниже и нажмите «Отправить код».',
        }
    if job.awaiting_confirm:
        return {
            'status': 'awaiting_confirm',
            'needs_code': False,
            'awaiting_confirm': True,
            'job_id': job.job_id,
            'url': job.qr_url or '',
            'qr_svg': job.qr_svg or '',
            'qr_png': job.qr_png or '',
            'hint': 'Подтвердите вход в приложении VK. Если на телефоне код — введите его здесь.',
            'kate_oauth_url': kate_oauth_url(),
        }
    return {
        'status': 'pending',
        'job_id': job.job_id,
        'url': job.qr_url or '',
        'qr_svg': job.qr_svg or '',
        'qr_png': job.qr_png or '',
        'kate_oauth_url': kate_oauth_url(),
    }


def vk_qr_cancel(job_id: str) -> None:
    with _QR_LOCK:
        job = _QR_JOBS.pop(str(job_id or ''), None)
    if job:
        job.stop.set()
