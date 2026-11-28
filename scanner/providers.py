"""One small class per LLM provider. Each takes a question and returns (answer, usage, citations).

Answers are asked the way a shopper would ask: no system prompt.

Two modes:
- **Memory** (default): no web search. Measures what each model "knows" from training.
- **Grounded** (`grounded=True`): the provider's own web search tool is on, set to the UK, and
  the pages each answer used are returned as citations. This is closer to what shoppers see in
  the ChatGPT, Gemini and Claude apps, and it shows *which sources* drive a right or wrong answer.

Tool names and response fields were checked against the installed SDKs on 28 Nov 2026
(anthropic 2.10, openai 3.55, google-genai 3.5).
"""

from __future__ import annotations

import os
from urllib.parse import urlparse

from .models import Citation, Usage

# USD per million tokens (input, output). Anthropic prices from the Claude API docs;
# OpenAI and Gemini are approximate, so check their pricing pages before quoting a number.
# Web search is billed separately per search by every provider and is NOT included here.
PRICES: dict[str, tuple[float, float]] = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-opus-5-5": (4.00, 20.00),
    "gpt-5-mini": (0.25, 2.00),
    "gpt-5": (1.25, 10.00),
    "gemini-2.5-flash": (0.30, 2.50),
    "gemini-3.8-flash": (0.75, 3.75),  # Google AI Studio pricing, read 28 Nov 2026; rises to 1.50/7.50 on 1 Jan 2027
}

UK = {"type": "approximate", "country": "GB", "city": "London", "timezone": "Europe/London"}


def cost(model: str, input_tokens: int, output_tokens: int) -> float:
    price_in, price_out = PRICES.get(model, (0.0, 0.0))
    return (input_tokens * price_in + output_tokens * price_out) / 1_000_000


def usage(model: str, input_tokens: int | None, output_tokens: int | None) -> Usage:
    i, o = input_tokens or 0, output_tokens or 0
    return Usage(input_tokens=i, output_tokens=o, cost_usd=cost(model, i, o))


def _domain(url: str, fallback: str = "") -> str:
    host = urlparse(url).netloc.lower()
    host = host[4:] if host.startswith("www.") else host
    # Gemini returns redirect URLs (vertexaisearch...); its title is the site's domain.
    return fallback.lower() if "vertexaisearch" in host or not host else host


def _dedupe(cites: list[Citation]) -> list[Citation]:
    """One entry per URL; cited wins over merely retrieved."""
    out: dict[str, Citation] = {}
    for c in cites:
        if c.url not in out or (c.cited and not out[c.url].cited):
            out[c.url] = c
    return list(out.values())


Answer = tuple[str, Usage, list[Citation]]


class Provider:
    label: str  # shown on the scorecard, e.g. "Claude (claude-haiku-5-5)"
    model: str
    grounded: bool = False

    async def ask(self, question: str) -> Answer:
        raise NotImplementedError


class ClaudeProvider(Provider):
    # Newest web search version first; fall back if this model doesn't accept it.
    SEARCH_TOOLS = ["web_search_20260209", "web_search_20250305"]

    def __init__(self, model: str, grounded: bool = False):
        import anthropic

        self.model, self.grounded = model, grounded
        self.label = f"Claude ({model})" + (" + search" if grounded else "")
        self.client = anthropic.AsyncAnthropic()
        self._tool = self.SEARCH_TOOLS[0]

    async def ask(self, question: str) -> Answer:
        import anthropic

        messages: list = [{"role": "user", "content": question}]
        kwargs: dict = {}
        if self.grounded:
            kwargs["tools"] = [{"type": self._tool, "name": "web_search", "max_uses": 5, "user_location": UK}]
        try:
            resp = await self.client.messages.create(model=self.model, max_tokens=8000, messages=messages, **kwargs)
        except anthropic.BadRequestError:
            if not self.grounded or self._tool == self.SEARCH_TOOLS[-1]:
                raise
            self._tool = self.SEARCH_TOOLS[-1]
            return await self.ask(question)
        # A server-tool turn can pause; send it back to let it finish.
        content, u_in, u_out = list(resp.content), resp.usage.input_tokens, resp.usage.output_tokens
        for _ in range(3):
            if resp.stop_reason != "pause_turn":
                break
            messages = [messages[0], {"role": "assistant", "content": resp.content}]
            resp = await self.client.messages.create(model=self.model, max_tokens=8000, messages=messages, **kwargs)
            content += resp.content
            u_in, u_out = u_in + resp.usage.input_tokens, u_out + resp.usage.output_tokens
        if resp.stop_reason == "refusal":
            raise RuntimeError("model declined to answer")

        text, cites = "", []
        for b in content:
            if b.type == "text":
                text += b.text
                for c in getattr(b, "citations", None) or []:
                    if getattr(c, "type", "") == "web_search_result_location":
                        cites.append(Citation(url=c.url, title=c.title or "", domain=_domain(c.url), cited=True))
            elif b.type == "web_search_tool_result" and isinstance(b.content, list):
                for r in b.content:
                    cites.append(Citation(url=r.url, title=r.title, domain=_domain(r.url), cited=False))
        return text, usage(self.model, u_in, u_out), _dedupe(cites)


class OpenAIProvider(Provider):
    def __init__(self, model: str, grounded: bool = False):
        from openai import AsyncOpenAI

        self.model, self.grounded = model, grounded
        self.label = f"ChatGPT ({model})" + (" + search" if grounded else "")
        self.client = AsyncOpenAI()

    async def ask(self, question: str) -> Answer:
        kwargs: dict = {}
        if self.grounded:
            # Without user_location OpenAI's search defaults to the United States.
            kwargs = {"tools": [{"type": "web_search", "user_location": UK}],
                      "include": ["web_search_call.action.sources"]}
        resp = await self.client.responses.create(model=self.model, input=question, **kwargs)
        cites = []
        for item in resp.output or []:
            if item.type == "message":
                for part in item.content or []:
                    for a in getattr(part, "annotations", None) or []:
                        if getattr(a, "type", "") == "url_citation":
                            cites.append(Citation(url=a.url, title=a.title or "", domain=_domain(a.url), cited=True))
            elif item.type == "web_search_call":
                for s in getattr(getattr(item, "action", None), "sources", None) or []:
                    url = getattr(s, "url", None)
                    if url:
                        cites.append(Citation(url=url, domain=_domain(url), cited=False))
        u = resp.usage
        return resp.output_text, usage(self.model, getattr(u, "input_tokens", 0), getattr(u, "output_tokens", 0)), _dedupe(cites)


class GeminiProvider(Provider):
    def __init__(self, model: str, grounded: bool = False):
        from google import genai

        self.model, self.grounded = model, grounded
        self.label = f"Gemini ({model})" + (" + search" if grounded else "")
        self.client = genai.Client()  # reads GEMINI_API_KEY or GOOGLE_API_KEY

    async def ask(self, question: str) -> Answer:
        from google.genai import types

        config = types.GenerateContentConfig(tools=[types.Tool(google_search=types.GoogleSearch())]) if self.grounded else None
        resp = await self.client.aio.models.generate_content(model=self.model, contents=question, config=config)
        cites = []
        for cand in resp.candidates or []:
            gm = getattr(cand, "grounding_metadata", None)
            for ch in (getattr(gm, "grounding_chunks", None) or []):
                web = getattr(ch, "web", None)
                if web and web.uri:
                    cites.append(Citation(url=web.uri, title=web.title or "", domain=_domain(web.uri, web.title or ""), cited=True))
        m = resp.usage_metadata
        out = (getattr(m, "candidates_token_count", 0) or 0) + (getattr(m, "thoughts_token_count", 0) or 0)
        return resp.text or "", usage(self.model, getattr(m, "prompt_token_count", 0), out), _dedupe(cites)


def live_providers(grounded: bool = False) -> list[Provider]:
    """Every provider that has an API key set. Missing keys are skipped, not errors."""
    providers: list[Provider] = []
    if os.getenv("ANTHROPIC_API_KEY"):
        providers.append(ClaudeProvider(os.getenv("CLAUDE_MODEL", "claude-haiku-5-5"), grounded))
    if os.getenv("OPENAI_API_KEY"):
        providers.append(OpenAIProvider(os.getenv("OPENAI_MODEL", "gpt-5-mini"), grounded))
    if os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"):
        providers.append(GeminiProvider(os.getenv("GEMINI_MODEL", "gemini-3.8-flash"), grounded))
    return providers
