"""LLM-as-judge: read one answer, compare it with the fact sheet, return a structured Judgement."""

from __future__ import annotations

import os

from .models import Brand, Judgement, Usage
from .providers import usage

SYSTEM = """You fact-check what AI assistants tell shoppers about one brand.

Brand: {brand} (also written as: {aliases})
Category: {category}, market: {market}

FACT SHEET (ground truth, source: {source}):
{facts}

For the answer you are given:
- brand_mentioned: true only if the answer names {brand} or an alias.
- brand_rank: if the answer recommends several brands, the position of {brand} in that list (1 = first).
- competitors: every other brand of {category} the answer names. Brand names only, no model names, no retailers.
- top_pick: the one brand the answer recommends above the others ({brand} or a competitor). Null if it doesn't pick one.
  For a yes/no question about {brand} ("is it worth it?"), top_pick is {brand} if the answer says yes.
  Null if the answer only gives facts (a price, a spec) and doesn't recommend a brand.
- claims: each factual claim about {brand} (prices, models, weights, warranty, where made, history).
  Ignore claims about other brands, opinions, and vague praise.
  - accurate: matches the fact sheet. Allow rounding and "from about" wording (for example "around £1,450" for £1,449).
  - wrong: contradicts the fact sheet, or presents a model that is not in the current range as a current product.
    Put what the fact sheet says in `correction`.
  - not_in_fact_sheet: the fact sheet does not cover it. Do not guess whether it is true.
- summary: one plain sentence for a marketing director, e.g. "Recommends Tern first; Brompton second with the right price."
"""


class Judge:
    def __init__(self, brand: Brand, model: str | None = None):
        import anthropic

        self.model = model or os.getenv("JUDGE_MODEL", "claude-haiku-5-5")
        self.client = anthropic.AsyncAnthropic()
        self.system = SYSTEM.format(
            brand=brand.brand,
            aliases=", ".join(brand.aliases) or "none",
            category=brand.category,
            market=brand.market or "any",
            source=brand.source or "client",
            facts="\n".join(f"- [{f.key}] {f.fact}" for f in brand.facts),
        )

    async def judge(self, question: str, answer: str) -> tuple[Judgement, Usage]:
        resp = await self.client.messages.parse(
            model=self.model,
            max_tokens=8000,
            system=self.system,
            messages=[{"role": "user", "content": f"QUESTION:\n{question}\n\nANSWER:\n{answer}"}],
            output_format=Judgement,
        )
        if resp.parsed_output is None:
            raise RuntimeError(f"judge returned no structured output (stop_reason={resp.stop_reason})")
        return resp.parsed_output, usage(self.model, resp.usage.input_tokens, resp.usage.output_tokens)
