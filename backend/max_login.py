#!/usr/bin/env python3
"""Interactive MAX login via QR (PyMax).

Scan the QR in the MAX mobile app -> Devices / linked sessions.
Prints a token JSON you can paste into CRM -> MAX -> «Вставить токен».
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path


async def main() -> int:
    from max_user_adapter import (
        MaxUserAdapterError,
        _MemorySessionStore,
        _extra,
        _identity_from_me,
        credentials_from_session_info,
    )
    from pymax import QrAuthFlow, WebClient

    store = _MemorySessionStore()

    class Handler:
        async def show_qr(self, qr_url: str) -> None:
            print()
            print('Отсканируйте QR в приложении MAX (Настройки → Устройства / вход по QR):')
            print(qr_url)
            print()
            try:
                import qrcode

                qr = qrcode.QRCode(border=1)
                qr.add_data(qr_url)
                qr.make(fit=True)
                qr.print_ascii(invert=True)
            except Exception:
                pass

        async def get_password(self, hint=None) -> str:
            prompt = f'Пароль 2FA{f" ({hint})" if hint else ""}: '
            return await asyncio.to_thread(lambda: input(prompt).strip())

    handler = Handler()
    work = Path('max_pymax_cache')
    work.mkdir(exist_ok=True)
    client = WebClient(
        work_dir=str(work),
        session_name='login.db',
        auth_flow=QrAuthFlow(handler, password_provider=handler),
        extra_config=_extra(store=store, persist_session=True),
    )
    print('Подключение к MAX (QR)…')
    try:
        await client.connect()
    except Exception as exc:
        print(MaxUserAdapterError(str(exc)) if not isinstance(exc, MaxUserAdapterError) else exc, file=sys.stderr)
        return 1

    if client.me is None:
        print('Нет профиля после входа', file=sys.stderr)
        await client.close()
        return 1

    credentials = credentials_from_session_info(store.to_dict())
    identity = _identity_from_me(client.me)
    out = Path('max.session.json')
    out.write_text(json.dumps(credentials['session'], ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print()
    print('Готово:', identity)
    print('Файл сессии:', out.resolve())
    print('Вставьте в CRM → MAX → «Вставить токен» (весь JSON или только token):')
    print(credentials['session']['token'])
    await client.close()
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(asyncio.run(main()))
    except KeyboardInterrupt:
        print('\nОтмена', file=sys.stderr)
        raise SystemExit(130)
