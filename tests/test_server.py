import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from mcp import Client

from veille_mcp.feeds import Article, FeedStore, Source
from veille_mcp.llm import Ollama, build_prompt
from veille_mcp.server import create_server

NOW = datetime.now(UTC)
ARTICLES = [
    Article(
        "OVHcloud", "cloud", "OVHcloud lance AI Endpoints", "https://e.com/1", NOW - timedelta(hours=2), "LLM"
    ),
    Article(
        "Hugging Face", "ia", "Nouveau modèle open source", "https://e.com/2", NOW - timedelta(hours=5), ""
    ),
    Article("AWS", "cloud", "Bedrock change ses prix", "https://e.com/3", NOW - timedelta(days=3), ""),
]


class FakeStore(FeedStore):
    def __init__(self) -> None:
        super().__init__([Source("OVHcloud", "https://e.com/rss", "cloud")])

    async def articles(self, refresh: bool = False) -> list[Article]:
        return list(ARTICLES)


class FakeLLM:
    model = "fake"

    def __init__(self) -> None:
        self.prompts: list[str] = []

    async def generate(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return "Synthèse factice [1]"


@pytest.fixture
def llm():
    return FakeLLM()


def connect(llm=None):
    return Client(create_server(FakeStore(), llm))


async def test_lists_tools_resource_and_prompt():
    async with connect() as client:
        tools = {t.name for t in (await client.list_tools()).tools}
        prompts = {p.name for p in (await client.list_prompts()).prompts}
        resource = await client.read_resource("veille://sources")
    assert tools == {"list_sources", "latest_news", "search_news", "digest"}
    assert prompts == {"competitive_watch"}
    assert "OVHcloud" in resource.contents[0].text


async def test_latest_news_filters_by_hours_and_category():
    async with connect() as client:
        result = await client.call_tool("latest_news", {"hours": 24, "category": "cloud"})
    data = result.structured_content
    assert data["count"] == 1
    assert data["articles"][0]["url"] == "https://e.com/1"


async def test_search_news():
    async with connect() as client:
        result = await client.call_tool("search_news", {"query": "bedrock"})
    assert [a["url"] for a in result.structured_content["articles"]] == ["https://e.com/3"]


async def test_digest_uses_llm_and_appends_sources(llm):
    async with connect(llm) as client:
        result = await client.call_tool("digest", {"hours": 24, "focus": "OVHcloud"})
    text = result.content[0].text
    assert text.startswith("Synthèse factice")
    assert "[1] OVHcloud lance AI Endpoints : https://e.com/1" in text
    assert "Angle de lecture demandé : OVHcloud" in llm.prompts[0]


async def test_digest_without_llm():
    async with connect() as client:
        result = await client.call_tool("digest", {})
    assert "Aucun LLM" in result.content[0].text


def test_build_prompt_numbers_articles():
    prompt = build_prompt(ARTICLES[:2], language="en")
    assert "en English" in prompt
    assert "[1] OVHcloud lance AI Endpoints (OVHcloud," in prompt
    assert "[2] Nouveau modèle open source" in prompt


async def test_ollama_generate_sends_non_streaming_request():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"response": "  Bonjour  "})

    llm = Ollama("http://ollama:11434/", "qwen3:8b", transport=httpx.MockTransport(handler))
    assert await llm.generate("Salut") == "Bonjour"
    assert seen["url"] == "http://ollama:11434/api/generate"
    assert seen["body"]["stream"] is False and seen["body"]["model"] == "qwen3:8b"
