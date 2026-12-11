"""Synthèse des articles par un LLM local servi par Ollama."""

from __future__ import annotations

import httpx

from .feeds import Article

LANGUAGES = {"fr": "français", "en": "English"}


def build_prompt(articles: list[Article], focus: str | None = None, language: str = "fr") -> str:
    lines = []
    for i, a in enumerate(articles, 1):
        date = a.published.strftime("%Y-%m-%d") if a.published else "date inconnue"
        lines.append(f"[{i}] {a.title} ({a.source}, {date})\n{a.summary}")
    angle = f" Angle de lecture demandé : {focus}." if focus else ""
    return (
        "Tu es un analyste en veille technologique Data, IA et cloud."
        f"{angle}\n"
        f"Rédige en {LANGUAGES.get(language, language)} une synthèse courte des articles ci-dessous :\n"
        "1. Les 3 à 5 faits marquants, chacun en une phrase, avec le numéro de l'article entre crochets.\n"
        "2. Les tendances qui se dégagent.\n"
        "3. Ce que cela implique pour un fournisseur cloud européen.\n"
        "N'invente rien : appuie-toi uniquement sur les articles.\n\n" + "\n\n".join(lines)
    )


class Ollama:
    def __init__(
        self,
        base_url: str,
        model: str,
        timeout: float = 600,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.transport = transport
        self.model = model
        self.timeout = timeout

    async def generate(self, prompt: str, fmt: dict | None = None) -> str:
        """fmt : schéma JSON facultatif, Ollama contraint alors la réponse à ce format."""
        payload = {
            "model": self.model,
            "prompt": prompt,
            "stream": False,
            "think": False,
            "options": {"temperature": 0.3},
        }
        if fmt:
            payload["format"] = fmt
        async with httpx.AsyncClient(timeout=self.timeout, transport=self.transport) as client:
            response = await client.post(f"{self.base_url}/api/generate", json=payload)
            response.raise_for_status()
            return response.json()["response"].strip()
