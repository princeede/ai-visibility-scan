"""Data shapes shared by the scanner, the judge and the web page."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parent.parent
BRANDS_DIR = ROOT / "brands"
RUNS_DIR = ROOT / "runs"


class Fact(BaseModel):
    key: str
    fact: str


Stage = Literal["find", "compare", "choose", "after_sale"]

# The customer stages, in journey order, with what the shopper is trying to do at each.
# `main` is the one number that matters most at that stage.
STAGES: dict[str, dict[str, str]] = {
    "find": {"label": "Find", "goal": "Discover options, no brand in mind", "main": "mention_pct"},
    "compare": {"label": "Compare", "goal": "Weigh brands against each other", "main": "share_of_voice_pct"},
    "choose": {"label": "Choose", "goal": "Decide on price, fit and trust", "main": "accuracy_pct"},
    "after_sale": {"label": "After-sale", "goal": "Warranty, returns, servicing", "main": "accuracy_pct"},
}


class Question(BaseModel):
    stage: Stage
    q: str
    control: bool = False  # a question the planned fixes don't target: the baseline in a before/after test


class Brand(BaseModel):
    brand: str
    aliases: list[str] = []
    category: str
    market: str = ""
    source: str = ""
    domains: list[str] = []  # the brand's own websites, to tell its pages apart from third-party sources
    facts: list[Fact]
    known_competitors: list[str] = []
    questions: list[Question]

    def names(self) -> list[str]:
        return [self.brand, *self.aliases]

    def named_in(self, text: str) -> bool:
        """Does the shopper's question already name the brand? Then a mention proves nothing."""
        t = text.lower()
        return any(n.lower() in t for n in self.names())


def load_brand(slug: str) -> Brand:
    """The brand file, with price and range facts taken from the latest catalogue snapshot if there is one."""
    from . import catalogue  # local import: catalogue imports this module

    data = yaml.safe_load((BRANDS_DIR / f"{slug}.yaml").read_text())
    cfg = data.pop("catalogue", None)
    brand = Brand.model_validate(data)
    snap = catalogue.load(slug) if cfg else None
    if snap:
        replaced = set(cfg.get("replaces", []))
        brand.facts = catalogue.to_facts(snap) + [f for f in brand.facts if f.key not in replaced]
        brand.source = f"the brand's live product data, read {snap.read_at[:10]} (range, prices); {brand.source}"
    return brand


# --- What the judge returns for one answer -------------------------------------------


class Claim(BaseModel):
    claim: str = Field(description="One factual claim the answer makes about the brand, in a short sentence.")
    verdict: Literal["accurate", "wrong", "not_in_fact_sheet"] = Field(
        description="accurate = matches the fact sheet. wrong = contradicts it, or names a product the brand does not make. "
        "not_in_fact_sheet = the fact sheet does not cover it either way."
    )
    fact_key: str | None = Field(default=None, description="Key of the fact this claim was checked against, if any.")
    correction: str | None = Field(default=None, description="For wrong claims: what the fact sheet says instead.")


class Judgement(BaseModel):
    brand_mentioned: bool = Field(description="Does the answer name the brand (or one of its aliases)?")
    brand_rank: int | None = Field(
        default=None,
        description="If the answer recommends several brands, the brand's position in that list (1 = first). Null if not ranked or not mentioned.",
    )
    competitors: list[str] = Field(description="Other brands the answer names or recommends, by brand name only.")
    top_pick: str | None = Field(
        default=None,
        description="The one brand the answer recommends above the others, by brand name only. Null if it recommends none.",
    )
    claims: list[Claim] = Field(description="Factual claims about the brand. Empty if the brand is not mentioned.")
    sentiment: Literal["positive", "neutral", "negative", "not_mentioned"]
    summary: str = Field(description="One plain-English sentence a marketing director would understand.")


# --- One row of a run: a model's answer to a question, plus the judgement ------------


class Usage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0


class Citation(BaseModel):
    """A web page an assistant used when answering with web search on."""
    url: str
    title: str = ""
    domain: str = ""
    cited: bool = True  # False = retrieved by the search but not cited in the answer


class Result(BaseModel):
    model: str
    question: Question
    repeat: int = 1  # the same question is asked several times, because answers vary
    answer: str = ""
    citations: list[Citation] = []  # only filled when the scan runs with web search on
    error: str | None = None
    judgement: Judgement | None = None
    answer_usage: Usage = Usage()
    judge_usage: Usage = Usage()
