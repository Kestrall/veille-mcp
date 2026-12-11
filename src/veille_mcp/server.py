"""Serveur MCP de veille Data, IA et cloud."""

from __future__ import annotations

import argparse
import json
import os
from datetime import datetime

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import BaseModel

from .edition import Veille
from .edition import from_env as veille_from_env
from .feeds import Article, FeedStore, Source, filter_articles, load_sources, search_articles
from .llm import Ollama, build_prompt

READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=True)
INSTRUCTIONS = (
    "Veille technologique (IA, techno, RGPD, AI Act, data, cloud) à partir de flux RSS choisis. "
    "Utilise latest_news pour l'actualité récente, search_news pour un sujet précis, "
    "et digest pour obtenir une synthèse rédigée par un LLM local. "
    "Cite toujours les liens des articles dans tes réponses."
)
EDITION_INSTRUCTIONS = (
    " Des éditions quotidiennes déjà triées, résumées en français et classées par thème (IA, techno, RGPD, "
    "AI Act…) sont disponibles : veille_du_jour pour la dernière, recherche_veille pour chercher dans les "
    "éditions passées."
)


class SourceOut(BaseModel):
    name: str
    category: str
    url: str


class ArticleOut(BaseModel):
    source: str
    category: str
    title: str
    url: str
    published: datetime | None
    summary: str

    @classmethod
    def of(cls, article: Article) -> ArticleOut:
        return cls(**article.__dict__)


class VeilleItem(BaseModel):
    titre: str
    resume: str
    pourquoi: str
    theme: str
    importance: int
    source: str
    url: str
    published: str | None
    edition: str | None = None


class EditionOut(BaseModel):
    id: str
    synthese: list[str]
    articles: list[VeilleItem]


class ThemeOut(BaseModel):
    id: str
    nom: str
    description: str


class NewsResult(BaseModel):
    count: int
    articles: list[ArticleOut]
    unavailable_sources: dict[str, str] = {}


def _cap(limit: int, maximum: int = 100) -> int:
    return max(1, min(limit, maximum))


def _item(row: dict) -> VeilleItem:
    return VeilleItem(**{k: row.get(k) for k in VeilleItem.model_fields})


def create_server(store: FeedStore, llm: Ollama | None = None, veille: Veille | None = None) -> MCPServer:
    instructions = INSTRUCTIONS + (EDITION_INSTRUCTIONS if veille else "")
    mcp = MCPServer("veille-mcp", instructions=instructions, version="0.2.0")

    @mcp.tool(annotations=READ_ONLY)
    def list_sources(category: str | None = None) -> list[SourceOut]:
        """Liste les flux suivis. category : identifiant de thème (ia, techno, rgpd, aiact, data, cloud…)."""
        return [
            SourceOut(name=s.name, category=s.category, url=s.url)
            for s in store.sources
            if not category or s.category == category.lower()
        ]

    @mcp.tool(annotations=READ_ONLY)
    async def latest_news(
        hours: int = 24,
        category: str | None = None,
        source: str | None = None,
        limit: int = 20,
        refresh: bool = False,
    ) -> NewsResult:
        """Articles publiés ces dernières heures, du plus récent au plus ancien.

        category : identifiant de thème (ia, techno, rgpd, aiact, data, cloud…).
        source : nom (ou partie du nom) d'un flux, ex. "OVHcloud".
        """
        articles = filter_articles(await store.articles(refresh), hours=hours, category=category, source=source)
        return NewsResult(
            count=len(articles),
            articles=[ArticleOut.of(a) for a in articles[: _cap(limit)]],
            unavailable_sources=store.errors,
        )

    @mcp.tool(annotations=READ_ONLY)
    async def search_news(query: str, hours: int = 168, category: str | None = None, limit: int = 15) -> NewsResult:
        """Recherche par mots-clés dans les titres et résumés (fenêtre par défaut : 7 jours)."""
        recent = filter_articles(await store.articles(), hours=hours, category=category)
        found = search_articles(recent, query)
        return NewsResult(count=len(found), articles=[ArticleOut.of(a) for a in found[: _cap(limit)]])

    @mcp.tool(annotations=READ_ONLY)
    async def digest(
        hours: int = 24,
        category: str | None = None,
        focus: str | None = None,
        language: str = "fr",
        limit: int = 12,
    ) -> str:
        """Synthèse rédigée par le LLM local (Ollama) des articles récents.

        focus : angle de lecture facultatif, ex. "concurrence des clouds européens".
        La génération peut prendre plusieurs minutes sur CPU.
        """
        if llm is None:
            return "Aucun LLM configuré (variable OLLAMA_URL)."
        articles = filter_articles(await store.articles(), hours=hours, category=category)
        if focus:
            articles = search_articles(articles, focus) or articles
        articles = articles[: _cap(limit, 30)]
        if not articles:
            return f"Aucun article sur les {hours} dernières heures."
        summary = await llm.generate(build_prompt(articles, focus, language))
        sources = "\n".join(f"[{i}] {a.title} : {a.url}" for i, a in enumerate(articles, 1))
        return f"{summary}\n\nSources :\n{sources}"

    @mcp.resource("veille://sources", mime_type="application/json")
    def sources_resource() -> str:
        """Configuration des flux suivis."""
        return json.dumps([s.__dict__ for s in store.sources], ensure_ascii=False, indent=2)

    @mcp.prompt()
    def competitive_watch(competitor: str, days: int = 7) -> str:
        """Prépare une note de veille concurrentielle sur un acteur (AWS, Scaleway, Google Cloud…)."""
        return (
            f"Avec les outils de veille, cherche ce qu'a annoncé {competitor} ces {days} derniers jours "
            f"(search_news avec hours={days * 24}), puis rédige une note courte : annonces, "
            "positionnement Data et IA, et points d'attention pour OVHcloud. Cite les liens."
        )

    if veille:
        _add_edition_tools(mcp, veille)
    return mcp


def _add_edition_tools(mcp: MCPServer, veille: Veille) -> None:
    from .web import add_routes

    @mcp.tool(annotations=READ_ONLY)
    def themes() -> list[ThemeOut]:
        """Thèmes suivis par la veille (identifiants utilisables dans les autres outils)."""
        return [
            ThemeOut(id=t["id"], nom=t["nom"], description=t["description"]) for t in veille.config.load()["themes"]
        ]

    @mcp.tool(annotations=READ_ONLY)
    def veille_du_jour(edition: str | None = None, theme: str | None = None, importance_min: int = 1) -> EditionOut:
        """Dernière édition de la veille (ou celle dont on donne l'id) : synthèse et articles résumés en français.

        theme : identifiant d'un thème (voir l'outil themes), ex. "rgpd" ou "aiact".
        importance_min : de 1 (tout) à 5 (seulement l'essentiel).
        """
        ed = veille.store.edition(edition)
        if not ed:
            return EditionOut(id="", synthese=["Aucune édition pour l'instant."], articles=[])
        rows = [
            r
            for r in ed["articles"]
            if (not theme or r["theme"] == theme.lower()) and r["importance"] >= importance_min
        ]
        return EditionOut(id=ed["id"], synthese=ed["synthese"], articles=[_item(r) for r in rows])

    @mcp.tool(annotations=READ_ONLY)
    def recherche_veille(query: str, jours: int = 30, theme: str | None = None, limit: int = 20) -> list[VeilleItem]:
        """Recherche par mots-clés dans les éditions passées (titres et résumés en français)."""
        return [_item(r) for r in veille.store.search(query, jours, theme and theme.lower(), _cap(limit))]

    add_routes(mcp, veille)


def main() -> None:
    parser = argparse.ArgumentParser(description="Serveur MCP de veille Data, IA et cloud")
    parser.add_argument("--transport", choices=["stdio", "streamable-http"], default="stdio")
    parser.add_argument("--host", default=os.getenv("VEILLE_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("VEILLE_PORT", "8000")))
    args = parser.parse_args()

    store = FeedStore(load_sources(os.getenv("VEILLE_SOURCES")), ttl=float(os.getenv("VEILLE_CACHE_TTL", "900")))
    ollama_url = os.getenv("OLLAMA_URL")
    llm = Ollama(ollama_url, os.getenv("OLLAMA_MODEL", "qwen3:8b")) if ollama_url else None
    # Éditions, tableau de bord et planification : activés quand un dossier de données est configuré
    veille = veille_from_env() if os.getenv("VEILLE_DATA") and args.transport != "stdio" else None
    if veille:

        def use_sources(cfg: dict) -> None:
            store.sources = [Source(**s) for s in cfg["sources"]]
            store._fetched_at = 0.0  # force la relecture avec les nouveaux flux

        use_sources(veille.config.load())
        veille.on_config_change = use_sources
        veille.start_scheduler()
    server = create_server(store, llm, veille)

    if args.transport == "stdio":
        server.run()
        return
    allowed = [h.strip() for h in os.getenv("VEILLE_ALLOWED_HOSTS", "").split(",") if h.strip()]
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=bool(allowed),
        allowed_hosts=allowed,
        allowed_origins=[f"http://{h}" for h in allowed],
    )
    server.run("streamable-http", host=args.host, port=args.port, transport_security=security)


if __name__ == "__main__":
    main()
