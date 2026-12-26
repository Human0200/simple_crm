#!/usr/bin/env python3
"""Interactive VK login helper (Kate Mobile OAuth URL -> paste token)."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path


def main() -> int:
    from vk_qr_login import kate_oauth_url
    from vk_user_adapter import VkUserAdapterError, credentials_from_token, verify_token

    print('Kate Mobile OAuth (client_id=2685278) VK часто блокирует («Сервис заблокирован»).')
    print('Предпочтительный путь: CRM → ВКонтакте → QR-код.')
    print('Если уже есть access_token — вставьте его ниже.')
    print()
    print('Ссылка (может не открываться):')
    print(kate_oauth_url())
    print()
    raw = input('Вставьте токен или OAuth URL (или Enter для выхода): ').strip()
    if not raw:
        print('Выход. Используйте QR в CRM.')
        return 0
    try:
        credentials = credentials_from_token(raw)
        identity = asyncio.run(verify_token(credentials))
    except VkUserAdapterError as exc:
        print(exc, file=sys.stderr)
        return 1
    except Exception as exc:
        print(f'Не удалось проверить токен: {exc}', file=sys.stderr)
        return 1

    out = Path('vk.session.json')
    out.write_text(json.dumps(credentials, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print()
    print(f'OK: {identity}')
    print(f'Сохранено: {out.resolve()}')
    print('Вставьте токен в CRM → ВКонтакте → «Вставить токен», либо содержимое файла.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
