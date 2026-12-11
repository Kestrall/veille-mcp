from datetime import UTC, datetime
from pathlib import Path

import httpx

from veille_mcp.feeds import (
    FeedStore,
    Source,
    clean_text,
    filter_articles,
    load_sources,
    parse_feed,
    search_articles,
)

FIXTURE = (Path(__file__).parent / "fixtures" / "sample.xml").read_bytes()
SOURCE = Source("Sample", "https://example.com/feed", "ia")
NOW = datetime(2026, 10, 15, 12, 0, tzinfo=UTC)


def test_clean_text_strips_html_and_truncates():
    assert clean_text("<p>Un &amp; <b>deux</b></p>") == "Un & deux"
    assert clean_text("a" * 50, max_len=10) == "a" * 9 + "…"


def test_parse_feed_skips_entries_without_title():
    articles = parse_feed(FIXTURE, SOURCE)
    assert [a.url for a in articles] == [
        "https://example.com/mistral",
        "https://example.com/ovh",
        "https://example.com/old",
    ]
    assert articles[0].summary == "Un LLM européen de 24B paramètres."
    assert articles[0].published == datetime(2026, 10, 14, 8, 0, tzinfo=UTC)


def test_filter_by_hours_sorts_newest_first():
    articles = filter_articles(parse_feed(FIXTURE, SOURCE), hours=48, now=NOW)
    assert [a.url for a in articles] == ["https://example.com/ovh", "https://example.com/mistral"]


def test_filter_by_category_and_source():
    articles = parse_feed(FIXTURE, SOURCE)
    assert filter_articles(articles, category="cloud") == []
    assert len(filter_articles(articles, category="IA", source="samp")) == 3


def test_search_ranks_title_matches_first():
    articles = parse_feed(FIXTURE, SOURCE)
    found = search_articles(articles, "open source modèle")
    assert found[0].url == "https://example.com/mistral"
    assert {a.url for a in found} == {"https://example.com/mistral", "https://example.com/ovh"}
    assert search_articles(articles, "a") == []


def test_default_sources_are_valid():
    sources = load_sources()
    assert len(sources) >= 10
    assert {s.category for s in sources} == {"ia", "data", "cloud", "techno", "rgpd", "aiact"}
    assert all(s.url.startswith("https://") for s in sources)


async def test_store_collects_errors_and_caches():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.host)
        if request.url.host == "down.example":
            return httpx.Response(503)
        return httpx.Response(200, content=FIXTURE)

    store = FeedStore(
        [SOURCE, Source("Down", "https://down.example/rss", "cloud")],
        transport=httpx.MockTransport(handler),
    )
    articles = await store.articles()
    assert len(articles) == 3
    assert "Down" in store.errors
    await store.articles()
    assert len(calls) == 2  # deuxième appel servi par le cache
    await store.articles(refresh=True)
    assert len(calls) == 4
