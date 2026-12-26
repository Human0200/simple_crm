"""Interactive local login. No passwords/cookies are printed. Upload state in CRM."""
from pathlib import Path
import json
from playwright.sync_api import sync_playwright


def main():
    path=Path('.secrets/kwork-state.json')
    path.parent.mkdir(exist_ok=True)
    with sync_playwright() as pw:
        browser=pw.chromium.launch(headless=False)
        context=browser.new_context()
        page=context.new_page()
        page.goto('https://kwork.ru/login',wait_until='domcontentloaded')
        input('Войдите в Kwork в браузере, завершите CAPTCHA/2FA и нажмите Enter здесь. ')
        if '/login' in page.url or page.locator('input[type=password]').count():
            raise SystemExit('Вход не завершён, сессия не сохранена.')
        state=context.storage_state()
        state['cookies']=[c for c in state['cookies'] if c.get('domain','').lstrip('.')=='kwork.ru' or c.get('domain','').lstrip('.').endswith('.kwork.ru')]
        state['origins']=[o for o in state.get('origins',[]) if o.get('origin') in ('https://kwork.ru','https://www.kwork.ru')]
        path.write_text(json.dumps(state),encoding='utf-8')
        path.chmod(0o600)
        browser.close()
    print('Сессия сохранена в .secrets/kwork-state.json. Загрузите файл в CRM, не отправляйте его в Git.')


if __name__=='__main__':main()
