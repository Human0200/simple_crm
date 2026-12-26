"""Автоотправка отклика на Kwork через Playwright (сессия CRM-подключения)."""
from __future__ import annotations

import re
from typing import Any

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from kwork_browser import get_kwork_browser_session


def _price_numbers(value: Any) -> list[int]:
    if value is None:
        return []
    text = str(value).replace("\u00a0", " ")
    nums: list[int] = []
    # «1 000 000» / «60000.00» / «500-1500» — без склейки «500 1500» → 500150
    pattern = r"\d{1,3}(?:\s\d{3})+(?!\d)(?:[.,]\d+)?|\d+(?:[.,]\d+)?"
    for match in re.finditer(pattern, text):
        raw = match.group(0).replace(" ", "").replace(",", ".")
        try:
            amount = int(float(raw))
        except ValueError:
            continue
        if amount > 0:
            nums.append(amount)
    return nums


def _parse_price(value: Any) -> int | None:
    """Максимальная цена из строки бюджета."""
    nums = _price_numbers(value)
    return max(nums) if nums else None


def project_budget_bounds(project: dict[str, Any]) -> tuple[int | None, int | None]:
    """(min, max) бюджета объявления."""
    nums = _price_numbers(project.get("price_limit")) + _price_numbers(
        project.get("possible_price_limit")
    )
    if not nums:
        return None, None
    return min(nums), max(nums)


def project_offer_price(project: dict[str, Any]) -> int | None:
    """Цена для «Откликнуться»: среднее между min и max бюджета (500–1500 → 1000)."""
    low, high = project_budget_bounds(project)
    if low is None:
        return None
    if high is None or high == low:
        return low
    return (low + high) // 2


def project_max_price(project: dict[str, Any]) -> int | None:
    """Верхняя граница бюджета (для подсказки «Своя цена»)."""
    _, high = project_budget_bounds(project)
    return high


def project_min_offer_price(project: dict[str, Any]) -> int | None:
    """Нижняя цена для кнопок: −20% от минимума бюджета объявления."""
    low, high = project_budget_bounds(project)
    if low is None and high is None:
        return None
    base = low if low is not None else high
    assert base is not None
    floor = int(base * 0.8)
    if high is not None:
        floor = min(floor, high)
    return max(500, floor)


PRICE_PRESET_PARTS = 6  # равных отрезков от (−20% min) до max


def project_price_presets(project: dict[str, Any], *, parts: int = PRICE_PRESET_PARTS) -> list[int]:
    """Пресеты: от (min×0.8) до max, ровно `parts` равных шагов (parts+1 значений)."""
    low, high = project_budget_bounds(project)
    if low is None and high is None:
        return [1000, 2000, 3000, 5000, 7000, 10000]

    high_v = high if high is not None else low
    low_v = low if low is not None else high
    assert high_v is not None and low_v is not None

    floor = project_min_offer_price(project) or max(500, int(low_v * 0.8))
    ceil = high_v
    if floor > ceil:
        floor = ceil
    if floor == ceil:
        return [floor]

    n = max(1, int(parts))
    # i = 0..n → n+1 точек с равным шагом
    return [floor + (ceil - floor) * i // n for i in range(n + 1)]


def build_response_text(project_name: str, description: str = "") -> str:
    template = (
        "Здравствуйте!\n\nМогу выполнить проект «{project_name}».\n\n"
        "С уважением,\nКоманда FlowTeam"
    )
    try:
        return template.format(project_name=project_name or "")
    except (KeyError, ValueError):
        return template


def _session_should_reset(exc: BaseException | str) -> bool:
    text = str(exc).lower()
    markers = (
        'login',
        'сессия',
        'captcha',
        'заблокирован',
        'not_access',
        'qrator',
        'target closed',
        'browser has been closed',
        'context has been closed',
    )
    return any(marker in text for marker in markers)


def _is_logged_in(page) -> bool:
    try:
        page.goto("https://kwork.ru/seller/projects", wait_until="domcontentloaded", timeout=30000)
        try:
            page.wait_for_load_state("networkidle", timeout=10000)
        except PlaywrightTimeoutError:
            pass
        page.wait_for_timeout(800)
        url = (page.url or "").lower()
        if "login" in url or "signup" in url:
            return False
        if page.locator("input[type='password']").count() and page.locator(
            "button[type='submit'], button.auth-form__button"
        ).count():
            if page.locator("text=Вход").count() and "kwork.ru/login" in url:
                return False
        return True
    except Exception:
        return False


def _login(page, context=None, *, login: str = "", password: str = "") -> None:
    if not login or not password:
        raise RuntimeError(
            "Сессия Kwork истекла. Обновите подключение Kwork в Интеграциях "
            "(логин/пароль или storage_state)."
        )
    page.goto("https://kwork.ru/login", wait_until="domcontentloaded", timeout=30000)
    login_input = page.locator(
        "input[name='login'], input[name='email'], input[placeholder*='Электронная почта'], input[type='email']"
    ).first
    password_input = page.locator(
        "input[name='password'], input[type='password']"
    ).first
    login_input.wait_for(state="visible", timeout=15000)
    login_input.fill(login)
    password_input.fill(password)
    page.locator("button[type='submit'], input[type='submit'], button.auth-form__button").first.click()
    try:
        page.wait_for_load_state("networkidle", timeout=20000)
    except PlaywrightTimeoutError:
        pass
    page.wait_for_timeout(1500)
    if "login" in page.url.lower():
        raise RuntimeError(
            "Не удалось войти в Kwork (остались на /login). "
            "Обновите сессию в Интеграциях или пройдите CAPTCHA вручную."
        )


def _ensure_auth(page, context, *, login: str = "", password: str = "") -> None:
    if _is_logged_in(page):
        return
    _login(page, context, login=login, password=password)


def _safe_click(locator, *, timeout: int = 5000) -> bool:
    """Клик только по видимому элементу; иначе False без долгого зависания."""
    try:
        if locator.count() == 0:
            return False
        target = locator.first
        if not target.is_visible():
            return False
        try:
            target.scroll_into_view_if_needed(timeout=2000)
        except Exception:
            pass
        target.click(timeout=timeout, force=True)
        return True
    except Exception:
        return False


def _open_offer_form(page, project_id: int | str, context=None, *, login: str = "", password: str = "") -> None:
    """Открывает форму отклика напрямую через new_offer."""
    url = f"https://kwork.ru/new_offer?project={project_id}"
    page.goto(url, wait_until="domcontentloaded", timeout=45000)
    try:
        page.wait_for_load_state("networkidle", timeout=15000)
    except PlaywrightTimeoutError:
        pass

    if "login" in page.url.lower():
        _login(page, context, login=login, password=password)
        page.goto(url, wait_until="domcontentloaded", timeout=45000)
        try:
            page.wait_for_load_state("networkidle", timeout=15000)
        except PlaywrightTimeoutError:
            pass

    # Если редиректнули с формы — пробуем страницу проекта и кнопку
    if "new_offer" not in page.url:
        project_url = f"https://kwork.ru/projects/{project_id}"
        page.goto(project_url, wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(1500)
        offer_btn = page.locator(
            ".want-card__buttons .kw-button--green, "
            ".projects-offer-btn.kw-button--green, "
            "div.kw-button--green, button.kw-button--green"
        ).filter(has_text=re.compile(r"Предложить услугу", re.I))
        if not _safe_click(offer_btn):
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(1500)

    if "new_offer" not in page.url and page.locator(".trumbowyg-editor, #offer-custom-price").count() == 0:
        raise RuntimeError(
            f"Форма отклика не открылась (редирект на {page.url}). "
            "Возможно, проект закрыт, уже есть отклик или закончились коннекты."
        )

    page.locator(".trumbowyg-editor, #offer-custom-price").first.wait_for(
        state="visible", timeout=25000
    )


def _fill_editor(page, text: str) -> None:
    editor = page.locator(".trumbowyg-editor").first
    editor.wait_for(state="visible", timeout=25000)
    try:
        editor.click(timeout=5000)
    except Exception:
        editor.click(force=True, timeout=5000)
    page.evaluate(
        """(payload) => {
            const el = document.querySelector('.trumbowyg-editor');
            if (!el) throw new Error('Редактор не найден');
            el.focus();
            const html = payload.split(/\\n/).map(line => `<div>${line || '<br>'}</div>`).join('');
            el.innerHTML = html;
            el.classList.remove('is-placeholder-mobile', 'force-placeholder');
            el.dispatchEvent(new Event('input', { bubbles: true }));
            el.dispatchEvent(new Event('change', { bubbles: true }));
        }""",
        text,
    )


def _fill_price(page, price: int) -> None:
    """Заполняет стоимость так, чтобы Vue/v-model принял значение."""
    price_s = str(int(price))
    # Иногда нужно сначала выбрать «своя цена»
    for hint in (
        page.get_by_text(re.compile(r"Своя цена|Указать цену|Другая цена", re.I)),
        page.locator("label, button, div, span").filter(has_text=re.compile(r"^Своя цена$", re.I)),
    ):
        _safe_click(hint, timeout=1500)

    candidates = [
        page.locator("#offer-custom-price"),
        page.locator("input[name*='price' i], input[id*='price' i]"),
        page.get_by_placeholder(re.compile(r"стоимость|цена|\d", re.I)),
        page.locator(
            "xpath=//*[contains(normalize-space(.),'Стоимость')]"
            "/following::input[not(@type='hidden')][1]"
        ),
    ]
    field = None
    for loc in candidates:
        try:
            if loc.count() == 0:
                continue
            cand = loc.first
            if cand.is_visible():
                field = cand
                break
        except Exception:
            continue
    if field is None:
        raise RuntimeError("Поле «Стоимость» не найдено")

    field.wait_for(state="visible", timeout=15000)
    try:
        field.scroll_into_view_if_needed(timeout=2000)
    except Exception:
        pass
    field.click(force=True, timeout=5000)
    field.fill("")
    field.type(price_s, delay=20)
    field.dispatch_event("input")
    field.dispatch_event("change")
    field.press("Tab")
    page.wait_for_timeout(200)

    current = ""
    try:
        current = re.sub(r"\D", "", field.input_value() or "")
    except Exception:
        current = ""
    if current != price_s:
        # Vue-совместимый setter
        ok = page.evaluate(
            """(price) => {
                const pick = () => {
                    const byId = document.querySelector('#offer-custom-price');
                    if (byId) return byId;
                    const inputs = Array.from(document.querySelectorAll('input')).filter(i => {
                        const r = i.getBoundingClientRect();
                        const s = getComputedStyle(i);
                        if (r.width < 40 || s.display === 'none' || s.visibility === 'hidden') return false;
                        if (['hidden','checkbox','radio','submit','button'].includes(i.type || '')) return false;
                        if (i.classList.contains('vs__search')) return false;
                        return /price|cost|стоим/i.test(i.id + i.name + (i.placeholder || ''))
                            || i.inputMode === 'numeric'
                            || i.type === 'number';
                    });
                    return inputs[0] || null;
                };
                const el = pick();
                if (!el) return false;
                el.focus();
                const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set;
                if (setter) setter.call(el, price); else el.value = price;
                el.dispatchEvent(new InputEvent('input', { bubbles: true, data: price, inputType: 'insertText' }));
                el.dispatchEvent(new Event('input', { bubbles: true }));
                el.dispatchEvent(new Event('change', { bubbles: true }));
                el.dispatchEvent(new Event('blur', { bubbles: true }));
                return String(el.value || '').replace(/\\D/g, '') === String(price);
            }""",
            price_s,
        )
        if not ok:
            raise RuntimeError(f"Не удалось ввести стоимость {price_s}")


def _order_name_required(page) -> bool:
    """Есть ли видимый блок «Название заказа» (часто Trumbowyg, не input)."""
    return bool(
        page.evaluate(
            """() => {
                const block = document.querySelector('.modal-individual-offer__name');
                if (block) {
                    const s = getComputedStyle(block);
                    if (s.display !== 'none' && s.visibility !== 'hidden' && block.offsetParent !== null) {
                        return true;
                    }
                }
                const lab = Array.from(document.querySelectorAll('label')).find(el =>
                    (el.textContent || '').replace(/\\s+/g, ' ').trim() === 'Название заказа'
                );
                if (!lab) return false;
                const root = lab.closest('.modal-individual-offer__name') || lab.parentElement;
                if (!root) return false;
                const s = getComputedStyle(root);
                return s.display !== 'none' && s.visibility !== 'hidden';
            }"""
        )
    )


def _fill_order_name(page, name: str) -> None:
    """Поле «Название заказа» — Trumbowyg contenteditable / textarea[name=name]."""
    if not _order_name_required(page):
        return

    title = (name or "Выполнение задачи").strip()
    title = re.sub(r"\s+", " ", title)[:70]
    if not title:
        title = "Выполнение задачи"
    page.wait_for_timeout(200)

    # 1) contenteditable в блоке названия
    editor = page.locator(
        ".modal-individual-offer__name .trumbowyg-editor, "
        ".modal-individual-offer__name [contenteditable='true']"
    ).first
    if editor.count() and editor.is_visible():
        try:
            editor.click(force=True, timeout=3000)
            page.evaluate(
                """(title) => {
                    const root = document.querySelector('.modal-individual-offer__name');
                    const el = root && (root.querySelector('.trumbowyg-editor')
                        || root.querySelector('[contenteditable="true"]'));
                    if (!el) return false;
                    el.focus();
                    el.classList.remove('is-placeholder-mobile', 'force-placeholder');
                    el.innerHTML = `<div>${title}</div>`;
                    el.dispatchEvent(new Event('input', { bubbles: true }));
                    el.dispatchEvent(new Event('change', { bubbles: true }));
                    el.dispatchEvent(new Event('blur', { bubbles: true }));
                    const ta = root.querySelector('textarea[name="name"]');
                    if (ta) {
                        ta.value = title;
                        ta.dispatchEvent(new Event('input', { bubbles: true }));
                        ta.dispatchEvent(new Event('change', { bubbles: true }));
                    }
                    return true;
                }""",
                title,
            )
            page.wait_for_timeout(200)
            current = (editor.inner_text() or "").strip()
            if current:
                return
        except Exception:
            pass

    # 2) скрытый textarea name=name
    filled = page.evaluate(
        """(title) => {
            const root = document.querySelector('.modal-individual-offer__name');
            if (!root) return {ok: false, reason: 'no_block'};
            const style = getComputedStyle(root);
            if (style.display === 'none') return {ok: false, reason: 'hidden'};
            const ta = root.querySelector('textarea[name="name"]');
            const el = root.querySelector('.trumbowyg-editor, [contenteditable="true"]');
            if (el) {
                el.focus();
                el.classList.remove('is-placeholder-mobile', 'force-placeholder');
                el.innerHTML = '<div>' + title + '</div>';
                el.dispatchEvent(new Event('input', { bubbles: true }));
                el.dispatchEvent(new Event('change', { bubbles: true }));
            }
            if (ta) {
                const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')?.set;
                if (setter) setter.call(ta, title); else ta.value = title;
                ta.dispatchEvent(new Event('input', { bubbles: true }));
                ta.dispatchEvent(new Event('change', { bubbles: true }));
            }
            const text = (el && (el.innerText || '').trim()) || (ta && ta.value) || '';
            return {ok: !!text, value: text};
        }""",
        title,
    )
    if isinstance(filled, dict) and filled.get("ok"):
        return

    raise RuntimeError(
        f"Не удалось заполнить «Название заказа» (попытка: {title!r}). "
        f"JS: {filled}"
    )


def _payment_order_selected(page) -> bool:
    try:
        if page.locator(".offer-payment-type__item.active").count() > 0:
            return True
    except Exception:
        pass
    return bool(
        page.evaluate(
            """() => {
                const items = Array.from(document.querySelectorAll('.offer-payment-type__item'));
                if (items.some(c => c.classList.contains('active'))) return true;
                return false;
            }"""
        )
    )


def _select_payment_order(page) -> None:
    """Обязательный блок «Желаемый порядок оплаты» — выбираем «Целиком».

    Класс active на загрузке часто декоративный: Vue/родительская форма
    не считает выбор сделанным, пока не было реального клика.
    Поэтому всегда делаем toggle: По мере → Целиком.
    """
    if page.locator(".offer-payment-type__item").count() == 0:
        if page.locator("text=Желаемый порядок оплаты").count() == 0:
            return

    stages = page.locator(".offer-payment-type__item").filter(
        has_text=re.compile(r"По мере", re.I)
    ).first
    full = page.locator(".offer-payment-type__item").filter(
        has_text=re.compile(r"Целиком", re.I)
    ).first

    # Toggle, чтобы точно триггернуть Vue
    if stages.count():
        _safe_click(stages, timeout=3000)
        page.wait_for_timeout(250)
    if full.count():
        _safe_click(full, timeout=3000)
        page.wait_for_timeout(350)
    else:
        page.evaluate(
            """() => {
                const items = Array.from(document.querySelectorAll('.offer-payment-type__item'));
                const stages = items.find(n => /По мере/i.test(n.textContent || ''));
                const all = items.find(n => /Целиком/i.test(n.textContent || ''));
                if (stages) stages.click();
                if (all) all.click();
            }"""
        )
        page.wait_for_timeout(350)

    # Через Vue data на всякий случай
    page.evaluate(
        """() => {
            const root = document.querySelector('.offer-payment-type');
            const vm = root && root.__vue__;
            if (vm && 'offerPayment' in vm) {
                vm.offerPayment = vm.offerPaymentAll || 'all';
            }
        }"""
    )
    page.wait_for_timeout(200)


def _select_deadline(page, days: int) -> None:
    """Выбор срока: клик по select у «Срок выполнения» или ввод числа в vs__search."""
    # Находим корневой v-select рядом с лейблом
    root_found = page.evaluate(
        """() => {
            const nodes = Array.from(document.querySelectorAll('label, div, span, p, h3, h4'));
            const label = nodes.find(el => {
                const t = (el.textContent || '').replace(/\\s+/g, ' ').trim();
                return t === 'Срок выполнения' || t.startsWith('Срок выполнения');
            });
            if (!label) return false;
            let root = label.closest('.v-select') || label.parentElement;
            for (let i = 0; i < 6 && root; i++) {
                if (root.querySelector && root.querySelector('.vs__dropdown-toggle, input.vs__search, select')) {
                    root.setAttribute('data-offer-duration', '1');
                    return true;
                }
                root = root.parentElement;
            }
            // соседние блоки
            let sib = label.parentElement;
            for (let i = 0; i < 4 && sib; i++) {
                const vs = sib.querySelector('.v-select, .vs__dropdown-toggle');
                if (vs) {
                    (vs.closest('.v-select') || vs).setAttribute('data-offer-duration', '1');
                    return true;
                }
                sib = sib.parentElement;
            }
            return false;
        }"""
    )

    duration = page.locator('[data-offer-duration="1"]')
    if not root_found or duration.count() == 0:
        # Часто срок — последний v-select в форме предложения
        duration = page.locator("form .v-select, .want-offer-form .v-select, .offer-form .v-select").last
        if duration.count() == 0:
            duration = page.locator(".v-select").last

    if duration.count() == 0:
        raise RuntimeError("Поле «Срок выполнения» не найдено")

    # 1) Пробуем ввести число в поиск vue-select и нажать Enter
    search = duration.locator("input.vs__search").first
    if search.count() == 0:
        search = page.locator("[data-offer-duration='1'] input.vs__search, .v-select input.vs__search").last

    if search.count():
        try:
            search.click(force=True, timeout=3000)
            search.fill("")
            search.type(str(days), delay=30)
            page.wait_for_timeout(400)
            # выбрать совпадение из открывшегося списка
            opt = page.locator(".vs__dropdown-option").filter(
                has_text=re.compile(rf"^\s*{days}\s*(день|дня|дней)?\b", re.I)
            ).first
            if opt.count() and opt.is_visible():
                opt.click(force=True, timeout=3000)
                return
            page.keyboard.press("Enter")
            page.wait_for_timeout(400)
            # Проверяем, что значение выбрано
            selected = duration.inner_text()
            if str(days) in (selected or ""):
                return
        except Exception:
            pass

    # 2) Открыть dropdown и кликнуть опцию
    toggle = duration.locator(".vs__dropdown-toggle, .vs__actions, .vs__open-indicator").first
    if toggle.count() == 0:
        toggle = duration
    try:
        toggle.click(force=True, timeout=4000)
    except Exception:
        page.evaluate(
            """() => {
                const root = document.querySelector('[data-offer-duration="1"]') || document.querySelector('.v-select:last-of-type');
                const t = root && (root.querySelector('.vs__dropdown-toggle') || root);
                if (t) t.click();
            }"""
        )
    page.wait_for_timeout(500)

    # Опции могут рендериться в портале у body
    option_sel = ".vs__dropdown-menu .vs__dropdown-option, .vs__dropdown-option, [role='listbox'] [role='option']"
    try:
        page.locator(option_sel).first.wait_for(state="visible", timeout=5000)
    except PlaywrightTimeoutError:
        # ещё одна попытка: клик по open-indicator
        ind = duration.locator(".vs__open-indicator").first
        if ind.count():
            try:
                ind.click(force=True, timeout=2000)
                page.wait_for_timeout(500)
                page.locator(option_sel).first.wait_for(state="visible", timeout=5000)
            except Exception as exc:
                raise RuntimeError(
                    f"Список сроков не открылся. Убедитесь, что форма new_offer загружена. ({exc})"
                ) from exc

    pattern = re.compile(rf"^\s*{days}\s*(день|дня|дней)\b", re.IGNORECASE)
    options = page.locator(option_sel)
    for i in range(options.count()):
        opt = options.nth(i)
        try:
            if not opt.is_visible():
                continue
            label = (opt.inner_text() or "").strip()
        except Exception:
            continue
        if pattern.search(label) or label == str(days) or re.match(rf"^{days}\b", label):
            opt.click(force=True, timeout=3000)
            return

    raise RuntimeError(f"Не найден срок выполнения: {days} дн.")


def _wait_page_stable(page, *, timeout: int = 15000) -> None:
    """Ждёт конца навигации/загрузки; не падает, если контекст уже новый."""
    try:
        page.wait_for_load_state("domcontentloaded", timeout=timeout)
    except Exception:
        pass
    try:
        page.wait_for_load_state("networkidle", timeout=min(8000, timeout))
    except Exception:
        pass
    try:
        page.wait_for_timeout(500)
    except Exception:
        pass


def _safe_evaluate(page, script: str, *args, default: Any = None) -> Any:
    """evaluate с защитой от «Execution context was destroyed» при навигации."""
    for attempt in range(3):
        try:
            return page.evaluate(script, *args) if args else page.evaluate(script)
        except Exception as exc:
            msg = str(exc).lower()
            if "execution context was destroyed" in msg or "navigation" in msg:
                _wait_page_stable(page, timeout=10000)
                continue
            raise
    return default


def _click_submit(page) -> None:
    submit_btn = page.locator("button.kw-button.kw-button--green, button.kw-button--green").filter(
        has_text=re.compile(r"Предложить", re.I)
    )
    # Клик может сразу увести со страницы — ловим навигацию
    try:
        with page.expect_navigation(wait_until="domcontentloaded", timeout=12000):
            if not _safe_click(submit_btn, timeout=8000):
                clicked = _safe_evaluate(
                    page,
                    """() => {
                        const buttons = Array.from(document.querySelectorAll('button, .kw-button'));
                        const btn = buttons.find(b => /предложить/i.test((b.textContent || '').trim())
                            && !/услугу/i.test((b.textContent || '')));
                        if (!btn) return false;
                        btn.click();
                        return true;
                    }""",
                    default=False,
                )
                if not clicked:
                    raise RuntimeError("Кнопка «Предложить» не найдена")
    except PlaywrightTimeoutError:
        # Модалки / AJAX без полной навигации — нормально
        pass
    except Exception as exc:
        if "предложить" in str(exc).lower() and "не найден" in str(exc).lower():
            raise
        # Клик мог пройти, навигация — иначе; дождёмся стабилизации ниже

    _wait_page_stable(page, timeout=8000)

    # Kwork часто показывает предупреждение о шаблонном тексте
    confirm = page.locator("button, .kw-button, a").filter(
        has_text=re.compile(r"Отправить как есть", re.I)
    )
    try:
        if confirm.count() > 0 and confirm.first.is_visible():
            try:
                with page.expect_navigation(wait_until="domcontentloaded", timeout=12000):
                    if not _safe_click(confirm, timeout=5000):
                        _safe_evaluate(
                            page,
                            """() => {
                                const el = Array.from(document.querySelectorAll('button, .kw-button, a'))
                                    .find(b => /отправить как есть/i.test(b.textContent || ''));
                                if (el) el.click();
                            }""",
                        )
            except PlaywrightTimeoutError:
                if not _safe_click(confirm, timeout=3000):
                    _safe_evaluate(
                        page,
                        """() => {
                            const el = Array.from(document.querySelectorAll('button, .kw-button, a'))
                                .find(b => /отправить как есть/i.test(b.textContent || ''));
                            if (el) el.click();
                        }""",
                    )
    except Exception:
        pass

    _wait_page_stable(page, timeout=12000)


def _collect_form_errors(page) -> list[str]:
    """Красные/валидационные сообщения на форме new_offer."""
    # Если уже ушли с формы — ошибок валидации нет
    try:
        url = (page.url or "").lower()
    except Exception:
        return []
    if "new_offer" not in url:
        return []

    errors = _safe_evaluate(
        page,
        """() => {
            const texts = new Set();
            const isValidation = (t) =>
                /введите|выберите|укажите|обязатель|не более|не менее|заполн|ошибк|стоимость может|название заказа|порядок оплаты/i.test(t);
            const push = (t) => {
                const s = (t || '').replace(/\\s+/g, ' ').trim();
                if (!s || s.length > 160) return;
                // Не тащим заголовок проекта / длинные описания
                if (!isValidation(s) && s.length > 60) return;
                if (!isValidation(s) && !/стоимость|цена|срок|назван|оплат/i.test(s)) return;
                texts.add(s);
            };
            document.querySelectorAll(
                '.error, .field-error, .form-error, .invalid-feedback, .help-block, [class*="error"]'
            ).forEach(el => {
                const style = getComputedStyle(el);
                if (style.display === 'none' || style.visibility === 'hidden') return;
                // class*="error" часто вешает на большие блоки — берём только короткий текст
                const t = (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim();
                if (t.length <= 160) push(t);
            });
            document.querySelectorAll('div, span, p, label, small').forEach(el => {
                if (el.children && el.children.length > 2) return;
                const style = getComputedStyle(el);
                if (style.display === 'none' || style.visibility === 'hidden') return;
                const color = style.color || '';
                const rgb = color.match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)/);
                if (!rgb) return;
                const r = +rgb[1], g = +rgb[2], b = +rgb[3];
                if (r < 160 || g > 120 || b > 120) return;
                const t = (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim();
                push(t);
            });
            return Array.from(texts);
        }""",
        default=[],
    )
    return [e for e in (errors or []) if e]


def _detect_form_max_price(page) -> int | None:
    """Читает максимально допустимую цену на открытой форме отклика Kwork."""
    raw = _safe_evaluate(
        page,
        """() => {
            const vals = [];
            const pushNums = (txt) => {
                if (!txt) return;
                const clean = String(txt).replace(/\\u00a0/g, ' ');
                const matches = clean.match(/\\d{1,3}(?:\\s\\d{3})+|\\d+/g) || [];
                for (const m of matches) {
                    const n = parseInt(m.replace(/\\s+/g, ''), 10);
                    if (n >= 500 && n <= 1000000) vals.push(n);
                }
            };
            const input = document.querySelector('#offer-custom-price, input[name*="price" i], input[id*="price" i]');
            if (input) {
                const maxAttr = parseInt(input.getAttribute('max') || '', 10);
                if (maxAttr >= 500 && maxAttr <= 1000000) vals.push(maxAttr);
                const container = input.closest('.offer-price, .form-group, .kwork-price, div');
                if (container) {
                    const text = (container.innerText || '').replace(/\\u00a0/g, ' ');
                    const capMatch = text.match(/(?:не более|до|максим[^\\d]{0,20}|предельн[^\\d]{0,20})\\s*(\\d[\\d\\s]{2,})/i);
                    if (capMatch) pushNums(capMatch[1]);
                }
            }
            const presets = document.querySelectorAll('.offer-price__item, .offer-price-preset, [data-price]');
            presets.forEach(el => {
                const dp = el.getAttribute('data-price');
                if (dp) pushNums(dp);
                else if (/₽|руб/i.test(el.textContent || '')) pushNums(el.textContent);
            });
            return vals.length ? Math.max(...vals) : null;
        }""",
        default=None,
    )
    try:
        val = int(raw) if raw is not None else None
        return val if val and 500 <= val <= 1_000_000 else None
    except (TypeError, ValueError):
        return None


def _extract_cap_price_from_errors(errors: list[str]) -> int | None:
    """Извлекает предельную сумму из текста ошибки валидации Kwork."""
    for err in errors:
        clean = str(err or "").replace("\u00a0", " ")
        if not any(k in clean.lower() for k in ("не более", "предельн", "превыша", "максим")):
            continue
        nums = [n for n in _price_numbers(clean) if 500 <= n <= 1_000_000]
        if nums:
            return max(nums)
    return None


def _ensure_required_fields(page, price: int, order_name: str) -> None:
    """Перед отправкой дозаполняет оплату/название/цену."""
    # Оплата первой: от неё зависит видимость «Название заказа»
    if page.locator(".offer-payment-type__item").count() > 0:
        _select_payment_order(page)

    if _order_name_required(page):
        _fill_order_name(page, order_name)

    price_ok = page.evaluate(
        """(price) => {
            const el = document.querySelector('#offer-custom-price');
            if (!el) return false;
            return String(el.value || '').replace(/\\D/g, '') === String(price);
        }""",
        str(int(price)),
    )
    if not price_ok:
        _fill_price(page, price)
        still = page.evaluate(
            """() => {
                const el = document.querySelector('#offer-custom-price');
                return el ? String(el.value || '').replace(/\\D/g, '') : '';
            }"""
        )
        if still != str(int(price)):
            raise RuntimeError(f"Стоимость не сохранилась в форме (сейчас {still!r}, нужно {price})")


def _verify_offer_submitted(page, project_id: int | str) -> None:
    """Подтверждает, что отклик реально ушёл; иначе бросает RuntimeError."""
    _wait_page_stable(page, timeout=12000)

    try:
        url = (page.url or "").lower()
    except Exception:
        # Страница в процессе навигации — ещё раз подождём
        _wait_page_stable(page, timeout=10000)
        try:
            url = (page.url or "").lower()
        except Exception as exc:
            raise RuntimeError(f"Не удалось проверить отклик после навигации: {exc}") from exc

    # Успех: ушли с new_offer на страницу проекта / список
    if "new_offer" not in url:
        pid = str(project_id)
        if pid in url or "projects" in url or "offer" in url or "kwork.ru" in url:
            return

    errors = _collect_form_errors(page)

    price_visible = False
    try:
        price_field = page.locator("#offer-custom-price")
        price_visible = price_field.count() > 0 and price_field.first.is_visible()
    except Exception:
        price_visible = False

    still_on_form = "new_offer" in url or price_visible

    if errors and still_on_form:
        raise RuntimeError("Форма не принята: " + "; ".join(errors[:3]))

    # Успех: текст подтверждения на странице
    success_hint = _safe_evaluate(
        page,
        """() => {
            const body = (document.body && document.body.innerText) || '';
            return /ваш отклик|предложение отправлено|вы предложили|уже откликнулись|отклик отправлен/i.test(body);
        }""",
        default=False,
    )
    if success_hint:
        return

    if "new_offer" not in url and not price_visible and not errors:
        return

    if still_on_form:
        raise RuntimeError(
            "Отклик не подтверждён: форма всё ещё открыта "
            f"(url={page.url}). Возможно, ошибка валидации или не хватило коннектов."
        )


def submit_offer(
    project_id: int | str,
    response_text: str,
    price: int,
    deadline_days: int,
    *,
    order_name: str = "",
    storage_state: dict[str, Any] | None = None,
    login: str = "",
    password: str = "",
    dry_run: bool = False,
    use_max_price: bool = False,
) -> dict[str, Any]:
    """Открывает форму отклика, заполняет поля и нажимает «Предложить».

    Reuses a warm Chromium context in-process (offer-worker) instead of
    launching a cold browser for every job.
    """
    if not price or price <= 0:
        return {
            "ok": False,
            "project_id": str(project_id),
            "error": f"Некорректная цена: {price}",
        }
    if not (response_text or "").strip():
        return {
            "ok": False,
            "project_id": str(project_id),
            "error": "Пустой текст отклика",
        }
    if not storage_state and not (login and password):
        return {
            "ok": False,
            "project_id": str(project_id),
            "error": "Нет сессии Kwork. Подключите аккаунт в Интеграциях.",
        }

    session = get_kwork_browser_session()
    page = None
    new_state: dict[str, Any] | None = None
    try:
        page = session.acquire_page(storage_state=storage_state)
        context = page.context
        _ensure_auth(page, context, login=login, password=password)
        _open_offer_form(page, project_id, context, login=login, password=password)

        offer_title = (order_name or "").strip() or f"Проект {project_id}"
        offer_title = re.sub(r"\s+", " ", offer_title)[:70]

        effective_price = int(price)
        if use_max_price:
            form_max = _detect_form_max_price(page)
            if form_max and form_max >= 500:
                effective_price = form_max

        _fill_editor(page, response_text)
        _fill_price(page, effective_price)
        _select_payment_order(page)
        _fill_order_name(page, offer_title)
        _select_deadline(page, deadline_days)
        _ensure_required_fields(page, effective_price, offer_title)

        if dry_run:
            new_state = session.storage_state()
            return {
                "ok": True,
                "dry_run": True,
                "project_id": str(project_id),
                "price": effective_price,
                "deadline_days": deadline_days,
                "url": page.url,
                "storage_state": new_state,
            }

        _click_submit(page)
        _wait_page_stable(page, timeout=10000)
        still_on_form = False
        try:
            still_on_form = "new_offer" in (page.url or "").lower()
        except Exception:
            _wait_page_stable(page, timeout=8000)
            try:
                still_on_form = "new_offer" in (page.url or "").lower()
            except Exception:
                still_on_form = False
        if still_on_form:
            retry_errors = _collect_form_errors(page)
            cap_price = _extract_cap_price_from_errors(retry_errors) if use_max_price else None
            if cap_price and cap_price != effective_price:
                effective_price = cap_price
                _fill_price(page, effective_price)
                _ensure_required_fields(page, effective_price, offer_title)
                _click_submit(page)
                _wait_page_stable(page, timeout=10000)
            else:
                need_retry = any(
                    any(k in e.lower() for k in ("назван", "стоим", "оплат", "введите", "выберите"))
                    for e in retry_errors
                )
                if need_retry:
                    _ensure_required_fields(page, effective_price, offer_title)
                    _click_submit(page)
                    _wait_page_stable(page, timeout=10000)
        _verify_offer_submitted(page, project_id)
        new_state = session.storage_state()
        return {
            "ok": True,
            "project_id": str(project_id),
            "price": effective_price,
            "deadline_days": deadline_days,
            "url": page.url,
            "storage_state": new_state,
        }
    except Exception as exc:
        if _session_should_reset(exc):
            session.reset()
        else:
            new_state = session.storage_state()
        return {
            "ok": False,
            "project_id": str(project_id),
            "error": str(exc),
            "url": getattr(page, "url", "") if page is not None else "",
            "storage_state": new_state,
        }
    finally:
        if page is not None:
            session.close_page(page)
