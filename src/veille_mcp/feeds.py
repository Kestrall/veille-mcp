"""Collecte et filtrage des flux RSS/Atom."""

from __future__ import annotations

import asyncio
import calendar
import html
import json
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from importlib import resources
from pathlib import Path

import feedparser
import httpx

USER_AGENT = "veille-mcp/0.1 (+https://github.com/Kestrall/veille-mcp)"
_TAGS = re.compile(r"<[^>]+>")
_SPACES = re.compile(r"\s+")
_WORDS = re.compile(r"[\w-]+", re.UNICODE)


@dataclass(frozen=True)
class Source:
    name: str
    url: str
    category: str


@dataclass(frozen=True)
class Article:
    source: str
    category: str
    title: str
    url: str
    published: datetime | None
    summary: str


def load_sources(path: str | Path | None = None) -> list[Source]:
    """Charge les sources depuis un fichier JSON, ou la liste fournie avec le paquet."""
    if path:
        raw = Path(path).read_text(encoding="utf-8")
    else:
        raw = resources.files("veille_mcp").joinpath("sources.json").read_text(encoding="utf-8")
    return [Source(**item) for item in json.loads(raw)]


def clean_text(value: str, max_len: int = 400) -> str:
    text = _SPACES.sub(" ", html.unescape(_TAGS.sub(" ", value or ""))).strip()
    return text if len(text) <= max_len else text[: max_len - 1].rstrip() + "…"


def _entry_date(entry) -> datetime | None:
    for key in ("published_parsed", "updated_parsed"):
        parsed = entry.get(key)
        if parsed:
            return datetime.fromtimestamp(calendar.timegm(parsed), tz=UTC)
    return None


def parse_feed(content: bytes | str, source: Source) -> list[Article]:
    feed = feedparser.parse(content)
    articles = []
    for entry in feed.entries:
        title = clean_text(entry.get("title", ""), 200)
        link = entry.get("link", "")
        if not title or not link:
            continue
        articles.append(
            Article(
                source=source.name,
                category=source.category,
                title=title,
                url=link,
                published=_entry_date(entry),
                summary=clean_text(entry.get("summary", "")),
            )
        )
    return articles


async def fetch_source(client: httpx.AsyncClient, source: Source) -> list[Article]:
    response = await client.get(source.url)
    response.raise_for_status()
    return parse_feed(response.content, source)


def filter_articles(
    articles: list[Article],
    *,
    hours: int | None = None,
    category: str | None = None,
    source: str | None = None,
    now: datetime | None = None,
) -> list[Article]:
    """Filtre par fraîcheur, catégorie et source, puis trie du plus récent au plus ancien."""
    now = now or datetime.now(UTC)
    since = now - timedelta(hours=hours) if hours else None
    kept = []
    for article in articles:
        if category and article.category.lower() != category.lower():
            continue
        if source and source.lower() not in article.source.lower():
            continue
        if since and (article.published is None or article.published < since):
            continue
        kept.append(article)
    oldest = datetime.min.replace(tzinfo=UTC)
    return sorted(kept, key=lambda a: a.published or oldest, reverse=True)


def search_articles(articles: list[Article], query: str) -> list[Article]:
    """Classe les articles selon le nombre de mots de la requête trouvés (titre compté double)."""
    terms = {t.lower() for t in _WORDS.findall(query) if len(t) > 1}
    if not terms:
        return []
    scored = []
    for article in articles:
        title = article.title.lower()
        body = article.summary.lower()
        score = sum(2 * (t in title) + (t in body) for t in terms)
        if score:
            scored.append((score, article))
    oldest = datetime.min.replace(tzinfo=UTC)
    scored.sort(key=lambda pair: (pair[0], pair[1].published or oldest), reverse=True)
    return [article for _, article in scored]


class FeedStore:
    """Récupère toutes les sources en parallèle et garde le résultat en cache quelques minutes."""

    def __init__(
        self,
        sources: list[Source],
        ttl: float = 900,
        timeout: float = 15,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.sources = sources
        self.transport = transport
        self.ttl = ttl
        self.timeout = timeout
        self._articles: list[Article] = []
        self._errors: dict[str, str] = {}
        self._fetched_at = 0.0
        self._lock = asyncio.Lock()

    @property
    def errors(self) -> dict[str, str]:
        return dict(self._errors)

    async def articles(self, refresh: bool = False) -> list[Article]:
        async with self._lock:
            if refresh or not self._fetched_at or time.monotonic() - self._fetched_at > self.ttl:
                await self._refresh()
            return list(self._articles)

    async def _refresh(self) -> None:
        async with httpx.AsyncClient(
            timeout=self.timeout,
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT},
            transport=self.transport,
        ) as client:
            results = await asyncio.gather(
                *(fetch_source(client, s) for s in self.sources), return_exceptions=True
            )
        articles: list[Article] = []
        errors: dict[str, str] = {}
        for source, result in zip(self.sources, results, strict=True):
            if isinstance(result, BaseException):
                errors[source.name] = f"{type(result).__name__}: {result}"[:200]
            else:
                articles.extend(result)
        self._articles, self._errors = articles, errors
        self._fetched_at = time.monotonic()
