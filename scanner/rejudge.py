"""Re-judge a saved run against the current fact sheet, without asking the assistants again.

Use it when the fact sheet changes (a price moves, a model name turns out to be live), so old
answers are scored against today's truth. Saves a new run file; the original is kept.

Run: `uv run python -m scanner.rejudge runs/<run>.json`
"""

from __future__ import annotations

import asyncio
import json
import sys

from dotenv import load_dotenv

from .judge import Judge
from .models import Result, Usage, load_brand
from .scan import CONCURRENCY, save_run


async def rejudge(results: list[Result], judge: Judge) -> list[Result]:
    sem = asyncio.Semaphore(CONCURRENCY)

    async def one(r: Result) -> Result:
        if r.error or not r.answer:
            return r
        async with sem:
            try:
                r.judgement, r.judge_usage = await judge.judge(r.question.q, r.answer)
                r.error = None
            except Exception as e:  # keep going; the row shows the error
                r.judgement, r.judge_usage, r.error = None, Usage(), f"rejudge {type(e).__name__}: {e}"
        return r

    return list(await asyncio.gather(*(one(r) for r in results)))


def main() -> None:
    load_dotenv(".env")
    old = json.load(open(sys.argv[1]))
    slug = old["slug"].removesuffix("-rejudged")
    brand = load_brand(slug)
    results = [Result.model_validate(r) for r in old["results"]]
    judge = Judge(brand)
    results = asyncio.run(rejudge(results, judge))
    run = save_run(slug + "-rejudged", brand, results, judge.model, old.get("mock", False), old.get("grounded", False))
    run["rejudged_from"] = old["id"]
    print(f"Saved runs/{run['id']}.json (re-judged from {old['id']})")
    for st in run["scorecard"]["stages"].values():
        print(f"  {st['label']}: {st['headline']}")


if __name__ == "__main__":
    main()
