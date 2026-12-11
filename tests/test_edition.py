import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from mcp import Client
from starlette.testclient import TestClient

from veille_mcp.edition import (
    ConfigFile,
    EditionStore,
    Enricher,
    Veille,
    default_config,
    merge_results,
    select_candidates,
    validate_config,
)
from veille_mcp.edition import from_env as edition_from_env
from veille_mcp.feeds import Article, FeedStore, Source
from veille_mcp.server import create_server

NOW = datetime.now(UTC)
RSS = """<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>
<item><title>La CNIL sanctionne un éditeur d'IA</title><link>https://e.com/cnil</link>
<pubDate>{d}</pubDate><description>Amende RGPD de 5 M€</description></item>
<item><title>Promo sur les écouteurs</title><link>https://e.com/promo</link>
<pubDate>{d}</pubDate><description>-30 %</description></item>
</channel></rss>""".format(d=(NOW - timedelta(hours=1)).strftime("%a, %d %b %Y %H:%M:%S +0000"))


def art(title, url, source="S", cat="ia", hours=1, summary=""):
    return Article(source, cat, title, url, NOW - timedelta(hours=hours), summary)


def cfg_with(**kw):
    cfg = default_config()
    cfg.update(kw)
    return validate_config(cfg)


def test_validate_rejects_bad_url_and_unknown_theme():
    cfg = default_config()
    with pytest.raises(ValueError):
        validate_config(dict(cfg, sources=[{"name": "x", "url": "file:///etc/passwd", "category": "ia"}]))
    with pytest.raises(ValueError):
        validate_config(dict(cfg, sources=[{"name": "x", "url": "https://e.com", "category": "inconnu"}]))
    ok = validate_config(dict(cfg, planning={"heures": ["7:30", "08:00", "25:00"], "jours": [0, 9]}))
    assert ok["planning"] == {"heures": ["08:00"], "jours": [0]}


def test_select_prefers_keywords_caps_per_source_and_skips_seen():
    cfg = cfg_with(par_source=2, max_articles=10)
    articles = [
        art("Recette de cuisine", "u1"),
        art("La CNIL publie ses recommandations RGPD", "u2", cat="rgpd"),
        art("Nouveau modèle LLM", "u3"),
        art("Encore un LLM", "u4"),
        art("Vieux", "u5", hours=100),
        art("Déjà vu LLM", "u6"),
    ]
    kept = select_candidates(articles, cfg, NOW - timedelta(hours=26), seen={"u6"})
    urls = [a.url for a in kept]
    assert urls[0] == "u2"
    assert "u5" not in urls and "u6" not in urls
    assert len(urls) == 2  # plafond de 2 articles par source


def test_merge_skips_missing_and_applies_importance_min():
    cfg = cfg_with(importance_min=3)
    arts = [art("a", "u0"), art("b", "u1"), art("c", "u2")]
    res = [
        {"id": "0", "garder": True, "theme": "rgpd", "titre": "A", "resume": "r", "pourquoi": "p", "importance": 4},
        {"id": "1", "garder": True, "theme": "zzz", "titre": "B", "resume": "r", "pourquoi": "", "importance": 2},
    ]
    items = merge_results(arts, res, cfg)
    assert [i["url"] for i in items] == ["u0", "u1"]  # u2 sans résultat : repris au prochain passage
    assert items[0]["garde"] == 1 and items[0]["theme"] == "rgpd"
    assert items[1]["garde"] == 0 and items[1]["theme"] == "ia"  # thème inconnu : celui de la source


@pytest.fixture
def veille(tmp_path):
    calls = {"claude": 0, "telegram": []}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "feed.test":
            return httpx.Response(200, text=RSS)
        if request.url.path == "/veille":
            calls["claude"] += 1
            body = json.loads(request.content)
            res = [
                {
                    "id": a["id"],
                    "garder": "CNIL" in a["titre"],
                    "theme": "rgpd",
                    "titre": a["titre"],
                    "resume": "Résumé.",
                    "pourquoi": "Parce que.",
                    "importance": 4,
                }
                for a in body["articles"]
            ]
            return httpx.Response(200, json={"resultats": res, "synthese": ["La CNIL frappe fort."]})
        if request.url.host == "api.telegram.org":
            calls["telegram"].append(json.loads(request.content)["text"])
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    config = ConfigFile(tmp_path / "config.json")
    config.save(dict(default_config(), sources=[{"name": "Test", "url": "https://feed.test/rss", "category": "rgpd"}]))
    v = Veille(
        config,
        EditionStore(tmp_path / "v.db"),
        Enricher(None, "http://claude.test", "tok", transport),
        "bot",
        "42",
        feed_transport=transport,
    )
    import veille_mcp.edition as edition

    original = edition.send_telegram
    edition.send_telegram = lambda token, chat, text: original(token, chat, text, transport)
    yield v, calls
    edition.send_telegram = original


async def test_run_builds_edition_notifies_and_dedups(veille):
    v, calls = veille
    result = await v.run()
    assert result["nb"] == 1 and result["candidats"] == 2 and result["moteur"] == "claude"
    ed = v.store.edition()
    assert [a["titre"] for a in ed["articles"]] == ["La CNIL sanctionne un éditeur d'IA"]
    assert ed["synthese"] == ["La CNIL frappe fort."]
    assert "RGPD 1" in calls["telegram"][0] and "https://veille.kaeli.cz" in calls["telegram"][0]
    second = await v.run()  # mêmes articles : rien de neuf, pas de notification
    assert second["candidats"] == 0 and calls["claude"] == 1 and len(calls["telegram"]) == 1


async def test_mcp_tools_and_http_api(veille):
    v, _ = veille
    await v.run()
    server = create_server(FeedStore([Source("Test", "https://feed.test/rss", "rgpd")]), None, v)
    async with Client(server) as client:
        tools = {t.name for t in (await client.list_tools()).tools}
        assert {"veille_du_jour", "recherche_veille", "themes"} <= tools
        out = await client.call_tool("veille_du_jour", {"theme": "rgpd"})
        assert out.structured_content["articles"][0]["importance"] == 4
        found = await client.call_tool("recherche_veille", {"query": "cnil"})
        assert len(found.structured_content["result"]) == 1
    http = TestClient(server.streamable_http_app())
    assert "Réglages" in http.get("/").text
    assert http.get("/api/editions").json()[0]["nb"] == 1
    bad = http.put("/api/config", content=json.dumps({"sources": [{"name": "x", "url": "ftp://x", "category": "ia"}]}))
    assert bad.status_code == 400
    good = http.put("/api/config", content=json.dumps(dict(v.config.load(), importance_min=5)))
    assert good.json()["importance_min"] == 5


class FakeOllama:
    def __init__(self) -> None:
        self.calls = 0

    async def generate(self, prompt: str, fmt: dict | None = None) -> str:
        self.calls += 1
        if "synthese" in (fmt or {}).get("properties", {}):
            return json.dumps({"synthese": ["Résumé local."]})
        ids = [json.loads(line)["id"] for line in prompt.splitlines() if line.startswith('{"id"')]
        return json.dumps(
            {
                "resultats": [
                    {
                        "id": i,
                        "garder": True,
                        "theme": "ia",
                        "titre": "T",
                        "resume": "R",
                        "pourquoi": "P",
                        "importance": 3,
                    }
                    for i in ids
                ]
            }
        )


async def test_enricher_falls_back_to_ollama_when_claude_fails():
    failing = httpx.MockTransport(lambda request: httpx.Response(429, json={"erreur": "limite"}))
    ollama = FakeOllama()
    enricher = Enricher(ollama, "http://claude.test", "tok", failing)
    arts = [art(f"Article {i}", f"u{i}") for i in range(8)]
    results, synth, moteur = await enricher.run(arts, cfg_with(moteur="auto"))
    assert moteur == "ollama" and len(results) == 8 and synth == ["Résumé local."]
    assert ollama.calls == 3  # 2 lots de 6 maximum, puis la synthèse
    with pytest.raises(httpx.HTTPStatusError):
        await enricher.run(arts, cfg_with(moteur="claude"))
    with pytest.raises(RuntimeError):
        await Enricher(None).run(arts, cfg_with())


def test_config_file_defaults_and_from_env(tmp_path, monkeypatch):
    assert ConfigFile(tmp_path / "absent.json").load()["moteur"] == "auto"
    monkeypatch.setenv("VEILLE_DATA", str(tmp_path))
    monkeypatch.setenv("OLLAMA_URL", "http://ollama.test")
    v = edition_from_env()
    assert v.enricher.ollama is not None and not v.enricher.claude_ok and not v.telegram_ok


async def test_http_api_misc(veille):
    v, _ = veille
    server = create_server(FeedStore([]), None, v)
    http = TestClient(server.streamable_http_app())
    assert http.get("/api/edition").status_code == 404  # aucune édition encore
    assert http.get("/api/etat").json()["claude"] is True
    assert http.get("/api/config").json()["themes"]
    assert http.put("/api/config", content=b"x" * 300_000).status_code == 413
    assert http.put("/api/config", content=b"[]").status_code == 400
    await v.run()
    ed_id = http.get("/api/editions").json()[0]["id"]
    assert http.get("/api/edition", params={"id": ed_id}).json()["articles"]
    assert v.store.search("cnil", theme="ia") == []
