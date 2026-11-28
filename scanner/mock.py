"""Offline mode: canned answers and a rule-based judge, so the pipeline and page can be
tested with no API keys and no cost. Every mock run is labelled MOCK on the page.
The answers are made up for testing; they are not what any real model said."""

from __future__ import annotations

import re

from .models import Brand, Claim, Judgement, Usage
from .providers import Provider

# Two pretend models: one that knows the brand well, one that is out of date.
# One answer per question in brands/brompton.yaml, in order: find, compare, choose, after-sale (4 each).
_GOOD = [
    # find
    "For London commuting, a Brompton is the usual pick: it folds in under 20 seconds and fits on trains. Tern is a good alternative.",
    "Brompton is the classic choice for train commuters. The C Line starts from £1,449. Dahon is cheaper if budget matters.",
    "The Brompton T Line is the lightest Brompton ever made, from 7.45 kg. Hummingbird also makes very light folders.",
    "Yes, for 5 miles an e-folder helps. Brompton Electric and Gocycle are both good.",
    # compare
    "Brompton, Tern and Birdy are the brands most UK riders rate.",
    "Tern is generally better built than Dahon. If you can stretch, Brompton folds smaller than both.",
    "For a train commute, Brompton wins: its fold is smaller and quicker. Tern rides better on longer trips.",
    "A Brompton costs more than a Dahon, from £999 for the A Line, but folds smaller and holds its value.",
    # choose
    "Yes, if you fold it every day. A Brompton is well built and has a 7-year frame warranty once registered.",
    "A new Brompton costs from £999 for the A Line up to £5,099 for the T Line.",
    "The cheapest new Brompton is the A Line at £999.",
    "The C Line is the classic steel bike from £1,449, the P Line is lighter from £2,599, and the T Line is titanium from £5,099.",
    # after-sale
    "Brompton gives a 7-year frame warranty if you register the bike, and 2 years if you don't.",
    "Yes. Brompton has a 28-day satisfaction guarantee with a full refund.",
    "Any authorised Brompton retailer can service it, or use Brompton's Premium Service, a £275 mail-in service.",
    "Non-wearing parts have 2 years, or 3 if the bike is registered. Tyres, brake pads and cables aren't covered.",
]
_STALE = [
    # find
    "Tern and Dahon are the most popular choices; Brompton is good but pricey.",
    "I'd look at a Tern Verge or a Dahon Mariner. Carrera is a budget option.",
    "Hummingbird makes the lightest folding bike. Tern is also light.",
    "Gocycle and Tern make good electric folders.",
    # compare
    "Tern, Dahon and Brompton are worth the money.",
    "Tern is the better brand overall; Dahon is cheaper.",
    "Tern suits most commuters better; Brompton is more compact but costs more.",
    "Dahon gives you more bike for the money. A Brompton starts around £850 for the C Line.",
    # choose
    "It's pricey. A Tern gives similar quality for less.",
    "Brompton prices start around £850 for the C Line, and the titanium S Line costs about £3,000.",
    "The cheapest new Brompton is the C Line at around £850.",
    "The C Line is the entry model, the P Line is the titanium version and the T Line is the touring bike. The M Line is also popular.",
    # after-sale
    "Brompton offers a 2-year warranty on the frame.",
    "No, Brompton doesn't take bikes back once they've been ridden.",
    "Only Brompton's London factory services the bikes, for about £150.",
    "Everything on a Brompton is covered for 2 years.",
]


class MockProvider(Provider):
    def __init__(self, name: str, answers: dict[str, str]):
        self.model = name
        self.label = f"{name} (mock)"
        self.answers = answers

    async def ask(self, question: str) -> tuple[str, Usage, list]:
        return self.answers.get(question, "I'm not sure."), Usage(), []


def mock_providers(brand: Brand) -> list[Provider]:
    """Canned answers line up with the questions in brands/brompton.yaml, in order."""
    def answers(canned: list[str]) -> dict[str, str]:
        return {q.q: canned[i % len(canned)] for i, q in enumerate(brand.questions)}

    return [MockProvider("mock-good", answers(_GOOD)), MockProvider("mock-stale", answers(_STALE))]


_MONEY = re.compile(r"£\s?([\d,]+)")
_LINE = re.compile(r"\b([A-Z]) Line\b")


class MockJudge:
    """Rule-based stand-in for the LLM judge: string matching on names, prices and model lines."""

    model = "rule-based (mock)"

    def __init__(self, brand: Brand):
        self.brand = brand
        facts = " ".join(f.fact for f in brand.facts)
        self.known_prices = {m.replace(",", "") for m in _MONEY.findall(facts)}
        self.known_lines = set(_LINE.findall(facts))

    async def judge(self, question: str, answer: str) -> tuple[Judgement, Usage]:
        text = answer.lower()
        mentioned = any(n.lower() in text for n in self.brand.names())
        competitors = [c for c in self.brand.known_competitors if c.lower() in text]
        order = sorted([self.brand.brand, *competitors], key=lambda n: text.find(n.lower()) if n.lower() in text else 10**6)
        rank = order.index(self.brand.brand) + 1 if mentioned and len(order) > 1 else None
        named = [n for n in order if n.lower() in text]
        top_pick = named[0] if named else None  # crude: the first brand the answer names

        claims: list[Claim] = []
        if mentioned:
            for price in _MONEY.findall(answer):
                ok = price.replace(",", "") in self.known_prices
                claims.append(Claim(claim=f"Price £{price}", verdict="accurate" if ok else "wrong",
                                    correction=None if ok else "Fact sheet prices: " + ", ".join(f"£{int(p):,}" for p in sorted(self.known_prices, key=int))))
            for line in sorted(set(_LINE.findall(answer))):
                if line not in self.known_lines:
                    claims.append(Claim(claim=f"{line} Line is a current model", verdict="wrong",
                                        correction="Current range: " + ", ".join(f"{l} Line" for l in sorted(self.known_lines))))
        sentiment = "positive" if mentioned else "not_mentioned"
        summary = ("Mentions " + self.brand.brand if mentioned else "Does not mention " + self.brand.brand) + (
            f"; also names {', '.join(competitors)}." if competitors else ".")
        return Judgement(brand_mentioned=mentioned, brand_rank=rank, competitors=competitors, top_pick=top_pick,
                         claims=claims, sentiment=sentiment, summary=summary), Usage()

