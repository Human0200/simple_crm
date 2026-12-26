"""Verified official public feeds, not guessed integration endpoints.

Verification on 2026-11-09: direct HTTP GET, no redirects, feedparser RSS 2.0.
FL.ru projects HTML advertises /rss/all.xml via rel=alternate.
Workspace tenders HTML links https://workspace.ru/tenders/rss/.
Availability is observational, not a guarantee of continued service.
"""
from copy import deepcopy

IT_KEYWORDS = (
    "сайт, веб, web, crm, erp, python, vue, javascript, typescript, api, "
    "интеграц, автоматизац, бот, приложени, программ, парсинг, 1с, 1c, "
    "bitrix, битрикс, mvp, n8n"
)
EXCLUDE_KEYWORDS = "вакансия, стажировка, резюме"

_PRESETS = (
    {
        "id": "fl-rss",
        "name": "FL.ru — заказы",
        "kind": "rss",
        "url": "https://www.fl.ru/rss/all.xml",
        "website": "https://www.fl.ru/projects/",
        "description": (
            "Официальная RSS-лента заказов FL.ru. Включает разные категории; "
            "релевантность IT-заказов оценивайте при квалификации."
        ),
        "access": (
            "Для чтения RSS авторизация не требуется. Отклики и доступ к "
            "отдельным заказам регулируются условиями FL.ru."
        ),
        "include_keywords": IT_KEYWORDS,
        "exclude_keywords": EXCLUDE_KEYWORDS,
        "filter_note": (
            "Рекомендуемый фильтр по любому IT-ключевому слову. "
            "Его можно изменить или очистить для полной ленты."
        ),
        "verified_at": "2026-11-09",
        "verification": {
            "http_status": 200,
            "feed_format": "rss20",
            "observed_entries": 60,
        },
    },
    {
        "id": "workspace-rss",
        "name": "Workspace — тендеры",
        "kind": "rss",
        "url": "https://workspace.ru/tenders/rss/",
        "website": "https://workspace.ru/tenders/",
        "description": (
            "Официальная RSS-лента тендеров Workspace: разработка, интеграции "
            "и другие digital-услуги."
        ),
        "access": (
            "RSS доступна без авторизации. Отклики на тендеры на площадке "
            "доступны с PRO; приватные сведения лента не раскрывает."
        ),
        "include_keywords": IT_KEYWORDS,
        "exclude_keywords": EXCLUDE_KEYWORDS,
        "filter_note": (
            "Дата RSS иногда отличается от даты в описании тендера. "
            "Актуальность и срок приёма заявок проверяйте в карточке источника."
        ),
        "verified_at": "2026-11-09",
        "verification": {
            "http_status": 200,
            "feed_format": "rss20",
            "observed_entries": 50,
        },
    },
)


def source_presets() -> list[dict]:
    """Return independent configuration records suitable for source creation."""
    return deepcopy(list(_PRESETS))
