"""Warm Playwright Chromium session for Kwork offers (one process, many submits)."""
from __future__ import annotations

import atexit
import logging
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger('crm.kwork_browser')

# Close idle Chromium after this many seconds without an offer.
_DEFAULT_IDLE_TTL = 15 * 60


def _idle_ttl_seconds() -> int:
    try:
        return max(60, int(os.getenv('KWORK_BROWSER_IDLE_SECONDS', str(_DEFAULT_IDLE_TTL))))
    except ValueError:
        return _DEFAULT_IDLE_TTL


def _headless() -> bool:
    return os.getenv('KWORK_HEADLESS', '1').lower() not in {'0', 'false', 'no'}


def _proxy_server() -> str | None:
    value = (os.getenv('KWORK_HTTP_PROXY') or '').strip()
    return value or None


def _write_temp_state(storage_state: dict[str, Any]) -> Path:
    fd, name = tempfile.mkstemp(prefix='kwork-state-', suffix='.json')
    os.close(fd)
    path = Path(name)
    import json

    path.write_text(json.dumps(storage_state), encoding='utf-8')
    return path


class KworkBrowserSession:
    """Singleton-friendly warm Chromium + BrowserContext for sequential offers."""

    def __init__(self, *, idle_ttl_seconds: int | None = None):
        self.idle_ttl_seconds = idle_ttl_seconds if idle_ttl_seconds is not None else _idle_ttl_seconds()
        self._lock = threading.RLock()
        self._pw = None
        self._browser = None
        self._context = None
        self._state_path: Path | None = None
        self._last_used = 0.0
        self._proxy: str | None = None
        self._headless: bool | None = None
        self.launch_count = 0

    @property
    def is_warm(self) -> bool:
        return self._context is not None and self._browser is not None

    def _idle_expired(self) -> bool:
        if not self.is_warm or not self._last_used:
            return False
        return (time.monotonic() - self._last_used) > self.idle_ttl_seconds

    def _cleanup_state_file(self) -> None:
        if self._state_path is None:
            return
        try:
            self._state_path.unlink(missing_ok=True)
        except Exception:
            pass
        self._state_path = None

    def reset(self) -> None:
        """Tear down browser/context; next acquire will cold-start."""
        with self._lock:
            context, browser, pw = self._context, self._browser, self._pw
            self._context = None
            self._browser = None
            self._pw = None
            self._proxy = None
            self._headless = None
            self._last_used = 0.0
            self._cleanup_state_file()
        for closer, target in (
            (getattr(context, 'close', None), context),
            (getattr(browser, 'close', None), browser),
            (getattr(pw, 'stop', None), pw),
        ):
            if closer is None:
                continue
            try:
                closer()
            except Exception as exc:
                logger.debug('kwork browser reset close failed: %s', type(exc).__name__)
        logger.info('kwork browser session reset')

    def _launch(self, storage_state: dict[str, Any] | None) -> None:
        from playwright.sync_api import sync_playwright

        self.reset()
        headless = _headless()
        proxy = _proxy_server()
        launch_kwargs: dict[str, Any] = {'headless': headless}
        if proxy:
            launch_kwargs['proxy'] = {'server': proxy}

        pw = sync_playwright().start()
        try:
            browser = pw.chromium.launch(**launch_kwargs)
            context_kwargs: dict[str, Any] = {
                'locale': 'ru-RU',
                'viewport': {'width': 1280, 'height': 800},
                'user_agent': (
                    'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 '
                    '(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36'
                ),
            }
            if storage_state:
                self._state_path = _write_temp_state(storage_state)
                context_kwargs['storage_state'] = str(self._state_path)
            context = browser.new_context(**context_kwargs)
            try:
                context.add_init_script(
                    'Object.defineProperty(navigator, "webdriver", {get: () => undefined})'
                )
            except Exception:
                pass
        except Exception:
            try:
                pw.stop()
            except Exception:
                pass
            self._cleanup_state_file()
            raise

        self._pw = pw
        self._browser = browser
        self._context = context
        self._proxy = proxy
        self._headless = headless
        self._last_used = time.monotonic()
        self.launch_count += 1
        logger.info(
            'kwork browser launched launch_count=%s headless=%s proxy=%s',
            self.launch_count,
            headless,
            bool(proxy),
        )

    def _config_changed(self) -> bool:
        return self._headless != _headless() or self._proxy != _proxy_server()

    def acquire_page(self, storage_state: dict[str, Any] | None = None):
        """Return a fresh page on a warm context (launching Chromium if needed)."""
        with self._lock:
            if self.is_warm and (self._idle_expired() or self._config_changed()):
                reason = 'idle' if self._idle_expired() else 'config'
                logger.info('kwork browser recycle reason=%s', reason)
                self.reset()
            if not self.is_warm:
                self._launch(storage_state)
            assert self._context is not None
            page = self._context.new_page()
            self._last_used = time.monotonic()
            return page

    def storage_state(self) -> dict[str, Any] | None:
        with self._lock:
            if self._context is None:
                return None
            try:
                state = self._context.storage_state()
                self._last_used = time.monotonic()
                return state
            except Exception:
                return None

    def mark_used(self) -> None:
        with self._lock:
            if self.is_warm:
                self._last_used = time.monotonic()

    def close_page(self, page) -> None:
        try:
            page.close()
        except Exception:
            pass
        self.mark_used()


_session: KworkBrowserSession | None = None
_session_lock = threading.Lock()
_atexit_registered = False


def get_kwork_browser_session() -> KworkBrowserSession:
    global _session, _atexit_registered
    with _session_lock:
        if _session is None:
            _session = KworkBrowserSession()
            if not _atexit_registered:
                atexit.register(shutdown_kwork_browser_session)
                _atexit_registered = True
        return _session


def shutdown_kwork_browser_session() -> None:
    global _session
    with _session_lock:
        session = _session
        _session = None
    if session is not None:
        session.reset()


def reset_kwork_browser_session_for_tests() -> KworkBrowserSession:
    """Replace the process singleton (tests only)."""
    shutdown_kwork_browser_session()
    return get_kwork_browser_session()
