"""Interactive one-time login. Run: python backend/telegram_login.py.

Set TELEGRAM_API_ID and TELEGRAM_API_HASH from https://my.telegram.org.
Session is written to .secrets/telegram.session.txt, never printed. Configure
TELEGRAM_SESSION_FILE with this path and mount the file read-only in Docker.
This utility must be run by the account owner in their own terminal.
"""
import asyncio
import getpass
import os
from pathlib import Path

from telethon import TelegramClient, errors
from telethon.sessions import StringSession


async def main():
    api_id = int(os.getenv('TELEGRAM_API_ID') or input('Telegram API ID: '))
    api_hash = os.getenv('TELEGRAM_API_HASH') or getpass.getpass('Telegram API hash: ')
    destination = Path(__file__).resolve().parent.parent / '.secrets' / 'telegram.session.txt'
    if destination.exists():
        raise SystemExit('Файл сессии уже существует. Переместите его перед повторной авторизацией.')
    client = TelegramClient(StringSession(), api_id, api_hash)
    try:
        await client.connect()
        phone = getpass.getpass('Телефон аккаунта (+7...): ')
        await client.send_code_request(phone)
        try:
            await client.sign_in(phone, getpass.getpass('Код Telegram: '))
        except errors.SessionPasswordNeededError:
            await client.sign_in(password=getpass.getpass('Пароль двухфакторной защиты: '))
        destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            stream.write(client.session.save())
        print('Сессия сохранена: .secrets/telegram.session.txt')
    finally:
        await client.disconnect()


if __name__ == '__main__':
    try:
        asyncio.run(main())
    except (ValueError, OSError, errors.RPCError):
        raise SystemExit('Авторизация не завершена. Проверьте реквизиты, код и соединение.') from None
