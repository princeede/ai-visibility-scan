"""Command line: `uv run brand-scan brompton` (live) or `uv run brand-scan brompton --mock`."""

from __future__ import annotations

import argparse
import asyncio
import sys

from dotenv import load_dotenv

from .models import load_brand
from .scan import DEFAULT_REPEATS, estimate_cost, limit_per_stage, pick_providers, run_scan, save_run


def main() -> None:
    load_dotenv()
    ap = argparse.ArgumentParser(description="Ask LLMs about a brand and score the answers against its fact sheet.")
    ap.add_argument("brand", help="slug of a file in brands/, e.g. brompton")
    ap.add_argument("--mock", action="store_true", help="canned answers, no API calls, no cost")
    ap.add_argument("--limit", type=int, help="only ask the first N questions of each stage (cheap smoke test)")
    ap.add_argument("--repeats", type=int, default=DEFAULT_REPEATS,
                    help=f"ask each question N times, because answers vary (default {DEFAULT_REPEATS})")
    ap.add_argument("--yes", "-y", action="store_true", help="skip the cost confirmation")
    ap.add_argument("--questions", help="YAML file with a `questions:` list to use instead of the brand file's")
    ap.add_argument("--grounded", action="store_true",
                    help="turn on each provider's web search (UK) and record the pages each answer cites")
    args = ap.parse_args()

    brand = load_brand(args.brand)
    if args.questions:
        import yaml

        from .models import Question

        brand.questions = [Question.model_validate(q) for q in yaml.safe_load(open(args.questions))["questions"]]
    if args.limit:
        limit_per_stage(brand, args.limit)
    providers, judge = pick_providers(brand, args.mock, args.grounded)

    print(f"Brand: {brand.brand}  |  {len(brand.questions)} questions  x  {len(providers)} models  x  {args.repeats} repeats")
    for p in providers:
        print(f"  - {p.label}")
    print(f"Judge: {judge.model}")
    if not args.mock:
        est = estimate_cost(brand, providers, judge.model, args.repeats)
        print(f"Estimated cost: about ${est:.3f} (unknown models count as $0"
              + ("; web search fees are extra, billed per search by each provider" if args.grounded else "") + ")")
        if not args.yes and input("Run it? [y/N] ").strip().lower() != "y":
            sys.exit("Cancelled.")

    def progress(done: int, total: int) -> None:
        print(f"\r  {done}/{total} answers judged", end="", flush=True)

    results = asyncio.run(run_scan(brand, providers, judge, progress, args.repeats))
    print()
    run = save_run(args.brand, brand, results, judge.model, args.mock, args.grounded)

    sc = run["scorecard"]
    print("\nBy customer stage")
    for st in sc["stages"].values():
        lo, hi = st["spread"] or (None, None)
        spread = "" if lo is None else "  (same in every run)" if lo == hi else f"  (range {lo}–{hi}% across runs)"
        print(f"  {st['label']}: {st['headline']}{spread}")
    if sc.get("sources"):
        src = sc["sources"]
        print(f"\nSources cited ({src['answers_with_citations']} answers with citations)")
        print("  Top sites: " + ", ".join(f"{d} ({n})" for d, n in src["top_domains"][:8]))
        a, b = src["cites_own_site"], src["no_own_site"]
        print(f"  Answers citing the brand's own site: {a['accuracy_pct']}% of claims right ({a['answers']} answers)")
        print(f"  Answers not citing it:              {b['accuracy_pct']}% of claims right ({b['answers']} answers)")
    for model, m in sc["models"].items():
        print(f"\n{model}")
        print(f"  Mentioned in {m['mentioned']}/{m['open_answers']} open answers ({m['visibility_pct']}%), first {m['first_place']} times")
        print(f"  Claims: {m['accurate']} accurate, {m['wrong']} wrong, {m['not_in_fact_sheet']} not in fact sheet")
        print(f"  Recommended instead: {', '.join(f'{n} ({c})' for n, c in m['top_competitors']) or 'none'}")
        if m["errors"]:
            print(f"  Errors: {m['errors']} (see the run file)")
    print(f"\nTotal cost: ${sc['total_cost_usd']:.4f}")
    print(f"Saved runs/{run['id']}.json. See it with: uv run uvicorn scanner.web:app --reload")


if __name__ == "__main__":
    main()
