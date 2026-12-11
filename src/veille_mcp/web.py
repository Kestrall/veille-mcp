"""Tableau de bord de la veille (tuiles) et API de réglages, servis par le même processus que le serveur MCP."""

from __future__ import annotations

import json
from importlib import resources

from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response

from .edition import Veille

MAX_BODY = 200_000


def add_routes(mcp, veille: Veille) -> None:
    page = resources.files("veille_mcp").joinpath("dashboard.html").read_text(encoding="utf-8")

    @mcp.custom_route("/", methods=["GET"], include_in_schema=False)
    async def index(request: Request) -> Response:
        return HTMLResponse(page, headers={"Cache-Control": "no-cache"})

    @mcp.custom_route("/api/editions", methods=["GET"], include_in_schema=False)
    async def editions(request: Request) -> Response:
        return JSONResponse(veille.store.editions())

    @mcp.custom_route("/api/edition", methods=["GET"], include_in_schema=False)
    async def edition(request: Request) -> Response:
        ed = veille.store.edition(request.query_params.get("id"))
        return JSONResponse(ed) if ed else JSONResponse({"erreur": "aucune édition"}, status_code=404)

    @mcp.custom_route("/api/etat", methods=["GET"], include_in_schema=False)
    async def etat(request: Request) -> Response:
        return JSONResponse(
            dict(
                veille.etat,
                telegram=veille.telegram_ok,
                claude=veille.enricher.claude_ok,
                ollama=veille.enricher.ollama is not None,
            )
        )

    @mcp.custom_route("/api/config", methods=["GET", "PUT"], include_in_schema=False)
    async def config(request: Request) -> Response:
        if request.method == "GET":
            return JSONResponse(veille.config.load())
        body = await request.body()
        if len(body) > MAX_BODY:
            return JSONResponse({"erreur": "trop gros"}, status_code=413)
        try:
            return JSONResponse(veille.save_config(json.loads(body)))
        except (ValueError, TypeError, AttributeError) as e:
            return JSONResponse({"erreur": str(e)}, status_code=400)

    @mcp.custom_route("/api/run", methods=["POST"], include_in_schema=False)
    async def run(request: Request) -> Response:
        started = veille.start_run()
        return JSONResponse({"lance": started}, status_code=202 if started else 409)
