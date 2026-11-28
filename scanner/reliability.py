"""How consistent is the AI judge? Compare two judge passes over the same answers.

Run: `uv run python -m scanner.reliability runs/<pass1>.json runs/<pass2>.json`
Writes runs/reliability.json, which the report reads.
"""

from __future__ import annotations

import json
import sys
from datetime import date

from .models import RUNS_DIR


def kappa(x: list[bool], y: list[bool]) -> tuple[float, float]:
    """Percent agreement and Cohen's kappa for two yes/no ratings of the same items."""
    n = len(x)
    agree = sum(a == b for a, b in zip(x, y)) / n
    p1, p2 = sum(x) / n, sum(y) / n
    chance = p1 * p2 + (1 - p1) * (1 - p2)
    return agree, (agree - chance) / (1 - chance) if chance < 1 else 1.0


def compare(a: dict, b: dict) -> dict:
    pairs = [(r["judgement"], s["judgement"]) for r, s in zip(a["results"], b["results"]) if r["judgement"] and s["judgement"]]
    checks = {
        "brand_mentioned": lambda j: j["brand_mentioned"],
        "has_wrong_claim": lambda j: any(c["verdict"] == "wrong" for c in j["claims"]),
        "top_pick_is_brand": lambda j: (j["top_pick"] or "").lower() == a["brand"].lower(),
    }
    out = {"answers": len(pairs), "runs": [a["id"], b["id"]], "date": date.today().isoformat()}
    for name, f in checks.items():
        agree, k = kappa([bool(f(p)) for p, _ in pairs], [bool(f(q)) for _, q in pairs])
        out[name] = {"agreement_pct": round(100 * agree), "kappa": round(k, 2)}
    return out


def main() -> None:
    a, b = (json.load(open(p)) for p in sys.argv[1:3])
    out = compare(a, b)
    (RUNS_DIR / "reliability.json").write_text(json.dumps(out, indent=2))
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
