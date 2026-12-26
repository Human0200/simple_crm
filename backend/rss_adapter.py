"""Normalize feedparser records without changing their source identity."""
import calendar
import re
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.hidden += 1
        if not self.hidden and tag in ("br", "p", "div", "li", "tr", "h1", "h2", "h3"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.hidden = max(0, self.hidden - 1)
        if not self.hidden and tag in ("p", "div", "li", "tr", "h1", "h2", "h3"):
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def plain_text(value) -> str:
    parser = _Text()
    parser.feed(str(value or ""))
    parser.close()
    text = "".join(parser.parts).replace("\xa0", " ")
    lines = [re.sub(r"[^\S\n]+", " ", line).strip() for line in text.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def normalize_entry(entry, source_url: str) -> dict:
    title = " ".join(plain_text(entry.get("title")).split())[:500] or "Без названия"
    raw = entry.get("summary") or entry.get("description")
    if not raw and entry.get("content"):
        raw = entry["content"][0].get("value")
    description = plain_text(raw) or title
    categories = list(
        dict.fromkeys(
            plain_text(tag.get("term"))
            for tag in entry.get("tags", [])
            if tag.get("term")
        )
    )
    context: list[str] = []
    if categories:
        context.append("Категории источника: " + ", ".join(categories)[:1000])
    # RSS timestamps can disagree with dates in the publication body. Preserve
    # them as source metadata; never replace ingestion time or infer freshness.
    parsed_date = entry.get("published_parsed")
    if parsed_date:
        try:
            stamp = datetime.fromtimestamp(calendar.timegm(parsed_date), timezone.utc)
            context.append("Дата публикации в RSS: " + stamp.isoformat())
        except (ValueError, OverflowError, OSError, TypeError):
            pass
    if context:
        suffix = "\n\n" + "\n".join(context)
        description = description[: 50000 - len(suffix)] + suffix
    link = str(entry.get("link") or "").strip()
    url = ""
    if link:
        try:
            candidate = urljoin(source_url, link)
            parsed = urlsplit(candidate)
            if (
                parsed.scheme in ("http", "https")
                and parsed.hostname
                and not parsed.username
                and not parsed.password
            ):
                url = candidate[:2000]
        except ValueError:
            pass
    # Existing URL-based fingerprints remain stable after this upgrade.
    external_id = str(entry.get("id") or "") if not url else None
    return {
        "title": title,
        "description": description[:50000],
        "url": url,
        "external_id": external_id or None,
    }
