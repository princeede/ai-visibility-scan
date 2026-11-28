"""Read the brand's live product catalogue and turn it into fact-sheet lines.

Prices and model names change (new model years, promotions, refurbished stock), so a fact sheet
typed in by hand goes stale within days. This reads every bike in the brand's product sitemap,
takes name, price and stock from each page's own schema.org JSON-LD, and writes a dated snapshot
next to the brand file. `load_brand` then uses it in place of the hand-written price facts.

Run: `uv run brand-catalogue brompton`
"""

from __future__ import annotations

import json
import re
import sys
import time
import urllib.request
from datetime import datetime, timezone

from pydantic import BaseModel

from .models import BRANDS_DIR, Fact

UA = "Mozilla/5.0 (compatible; brand-scanner/0.1; catalogue check)"


class Product(BaseModel):
    name: str
    url: str
    min_price: float | None = None
    max_price: float | None = None
    in_stock: bool = False


class Catalogue(BaseModel):
    read_at: str
    sitemap: str
    products: list[Product]


def _get(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    return urllib.request.urlopen(req, timeout=20).read().decode("utf-8", "ignore")


def fetch(sitemap: str, include: str, exclude: str, name_pattern: str, pause: float = 0.4) -> Catalogue:
    urls = re.findall(r"<loc>([^<]+)</loc>", _get(sitemap))
    inc, exc, name_ok = re.compile(include, re.I), re.compile(exclude, re.I), re.compile(name_pattern)
    products = []
    for u in urls:
        if not inc.search(u) or exc.search(u):
            continue
        html = _get(u)
        for m in re.finditer(r"<script[^>]*ld\+json[^>]*>(.*?)</script>", html, re.S):
            d = json.loads(m.group(1))
            name = (d.get("name") or "").strip()
            if not name_ok.search(name):
                continue
            offers = [v["offers"] for v in d.get("hasVariant", [d]) if v.get("offers")]
            prices = sorted(float(o["price"]) for o in offers if "price" in o)
            products.append(Product(
                name=re.sub(r"\s+", " ", name), url=u,
                min_price=prices[0] if prices else None, max_price=prices[-1] if prices else None,
                in_stock=any(o.get("availability", "").endswith("InStock") for o in offers),
            ))
        time.sleep(pause)
    return Catalogue(read_at=datetime.now(timezone.utc).isoformat(timespec="seconds"), sitemap=sitemap, products=products)


def _gbp(v: float | None) -> str:
    return "?" if v is None else f"£{v:,.0f}"


def _family(name: str) -> str:
    """'Electric P Line with Advance Roller Frame - e-Motiq system - 4-speed' -> 'Electric P Line'."""
    m = re.match(r"(Electric )?([A-Z]) Line", name)
    return m.group(0) if m else name.split(" - ")[0]


def _spec(name: str) -> str:
    """The variant part of the name: gear count, roller frame, renewed grade."""
    parts = [p.strip() for p in name.split(" - ")[1:] if "e-Motiq" not in p]
    extra = " with roller frame" if "Roller Frame" in name else ""
    return (", ".join(parts) or "standard") + extra


def to_facts(cat: Catalogue) -> list[Fact]:
    """Plain fact-sheet lines the judge can check claims against."""
    day = cat.read_at[:10]
    is_used = re.compile(r"Renewed|Reworked", re.I)
    new = [p for p in cat.products if not is_used.search(p.name) and p.min_price]
    used = [p for p in cat.products if is_used.search(p.name) and p.min_price]

    families: dict[str, list[Product]] = {}
    for p in new:
        families.setdefault(_family(p.name), []).append(p)

    facts = []
    order = sorted(families, key=lambda f: min(p.min_price for p in families[f]))
    summary = "; ".join(f"{f} from {_gbp(min(p.min_price for p in families[f]))}" for f in order)
    facts.append(Fact(key="range_new", fact=f"New bikes sold on brompton.com on {day}: {summary}. "
                                             "These are the new bikes with a price on brompton.com that day."))
    cheapest = min(new, key=lambda p: p.min_price)
    facts.append(Fact(key="cheapest_new", fact=f"The cheapest new Brompton is the {cheapest.name} at {_gbp(cheapest.min_price)}."))
    for f in order:
        variants = sorted(families[f], key=lambda p: p.min_price)
        detail = "; ".join(
            f"{_spec(p.name)} {_gbp(p.min_price)}" + (f"–{_gbp(p.max_price)}" if p.max_price and p.max_price != p.min_price else "")
            for p in variants
        )
        facts.append(Fact(key=f"line_{f.lower().replace(' ', '_')}", fact=f"{f} (new) on {day}: {detail}."))
    if used:
        cheapest_used = min(used, key=lambda p: p.min_price)
        def gears(ps: list[Product]) -> set[str]:
            return {m.group(0) for p in ps for m in [re.search(r"\d+-speed", p.name)] if m}
        old_gears = sorted(gears(used) - gears(new), key=lambda g: int(g.split("-")[0]))
        facts.append(Fact(key="renewed", fact=(
            f"Brompton also sells refurbished bikes ('Renewed' and 'Reworked') on brompton.com, from {_gbp(cheapest_used.min_price)} "
            f"({cheapest_used.name})."
            + (f" They include gearings no longer sold new: {', '.join(old_gears)}. A claim about a {' or '.join(old_gears)} "
               "Brompton is only wrong if it presents it as a current new bike." if old_gears else ""))))
    # Old spec names that survive in the brand's own URLs (e.g. /t-line-urban-23 is now "T Line - 4-speed").
    legacy = []
    for p in new:
        slug = p.url.rstrip("/").rsplit("/", 1)[-1]
        for word in ("urban", "explore", "one", "utility"):
            if re.search(rf"\b{word}\b", slug.replace("-", " ")) and word not in p.name.lower():
                legacy.append(f"'{word.title()}' ({p.name})")
    if legacy:
        facts.append(Fact(key="legacy_names", fact=(
            "Older spec names still appear in some brompton.com product URLs: " + "; ".join(legacy) +
            ". A claim using one of these older names for that bike is not wrong.")))
    return facts


def path_for(slug: str):
    return BRANDS_DIR / f"{slug}.catalogue.json"


def load(slug: str) -> Catalogue | None:
    p = path_for(slug)
    return Catalogue.model_validate_json(p.read_text()) if p.exists() else None


def main() -> None:
    import yaml

    slug = sys.argv[1] if len(sys.argv) > 1 else "brompton"
    cfg = yaml.safe_load((BRANDS_DIR / f"{slug}.yaml").read_text()).get("catalogue")
    if not cfg:
        sys.exit(f"brands/{slug}.yaml has no `catalogue:` section.")
    cat = fetch(cfg["sitemap"], cfg["include"], cfg["exclude"], cfg["name_pattern"])
    path_for(slug).write_text(cat.model_dump_json(indent=1))
    print(f"{len(cat.products)} products read at {cat.read_at}; saved {path_for(slug).name}\n")
    for f in to_facts(cat):
        print(f"- [{f.key}] {f.fact}")
