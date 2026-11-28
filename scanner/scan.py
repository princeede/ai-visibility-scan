"""Run a scan: every question to every model, several times, judge every answer, roll up a scorecard."""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from datetime import datetime, timezone
from typing import Callable

from .judge import Judge
from .mock import MockJudge, mock_providers
from .models import RUNS_DIR, STAGES, Brand, Result
from .providers import PRICES, Provider, live_providers

CONCURRENCY = 6
DEFAULT_REPEATS = 3  # answers vary run to run, so each question is asked more than once

# Rough token sizes per call, used only for the up-front cost estimate.
_EST_ANSWER = (30, 900)  # short question in; answer (plus any thinking) out
_EST_JUDGE = (1200, 500)  # fact sheet + answer in; judgement out


def estimate_cost(brand: Brand, providers: list[Provider], judge_model: str, repeats: int = 1) -> float:
    n = len(brand.questions) * repeats
    total = 0.0
    for p in providers:
        pin, pout = PRICES.get(p.model, (0.0, 0.0))
        total += n * (_EST_ANSWER[0] * pin + _EST_ANSWER[1] * pout) / 1e6
    jin, jout = PRICES.get(judge_model, (0.0, 0.0))
    total += n * len(providers) * (_EST_JUDGE[0] * jin + _EST_JUDGE[1] * jout) / 1e6
    return total


def pick_providers(brand: Brand, mock: bool, grounded: bool = False) -> tuple[list[Provider], Judge | MockJudge]:
    if mock:
        return mock_providers(brand), MockJudge(brand)
    providers = live_providers(grounded)
    if len(providers) == 0:
        raise SystemExit("No API keys found. Set ANTHROPIC_API_KEY and/or OPENAI_API_KEY in .env, or use --mock.")
    return providers, Judge(brand)


def limit_per_stage(brand: Brand, n: int) -> None:
    """Keep the first n questions of each stage (a cheap smoke test that still covers every stage)."""
    kept: Counter[str] = Counter()
    questions = []
    for q in brand.questions:
        if kept[q.stage] < n:
            kept[q.stage] += 1
            questions.append(q)
    brand.questions = questions


async def run_scan(
    brand: Brand,
    providers: list[Provider],
    judge: Judge | MockJudge,
    on_progress: Callable[[int, int], None] | None = None,
    repeats: int = 1,
) -> list[Result]:
    sem = asyncio.Semaphore(CONCURRENCY)
    jobs = [(p, q, i) for i in range(1, repeats + 1) for q in brand.questions for p in providers]
    done = 0

    async def one(p: Provider, q, i: int) -> Result:
        nonlocal done
        r = Result(model=p.label, question=q, repeat=i)
        async with sem:
            try:
                r.answer, r.answer_usage, r.citations = await p.ask(q.q)
                r.judgement, r.judge_usage = await judge.judge(q.q, r.answer)
            except Exception as e:  # one failed call should not sink the whole scan
                r.error = f"{type(e).__name__}: {e}"
        done += 1
        if on_progress:
            on_progress(done, len(jobs))
        return r

    return list(await asyncio.gather(*(one(p, q, i) for p, q, i in jobs)))


def _pct(part: int, whole: int) -> int | None:
    return round(100 * part / whole) if whole else None


def stage_stats(brand: Brand, rows: list[Result]) -> dict:
    """The numbers for a set of answers: one stage, one model, or one stage and one model."""
    own = {n.lower() for n in brand.names()}
    judged = [r for r in rows if r.judgement]
    # A mention only shows visibility when the shopper didn't name the brand first.
    open_ = [r for r in judged if not brand.named_in(r.question.q)]
    mentioned_open = [r for r in open_ if r.judgement.brand_mentioned]
    top_pick = [r for r in judged if (r.judgement.top_pick or "").strip().lower() in own]
    ranks = [r.judgement.brand_rank for r in judged if r.judgement.brand_mentioned and r.judgement.brand_rank]
    verdicts = Counter(c.verdict for r in judged for c in r.judgement.claims)
    rivals: Counter[str] = Counter()
    own_mentions = 0
    for r in judged:
        rivals.update({c.strip() for c in r.judgement.competitors if c.strip() and c.strip().lower() not in own})
        own_mentions += r.judgement.brand_mentioned
    # Share of voice: of all brand mentions in these answers, the share that were ours.
    # Each brand counts once per answer, however often it is named.
    all_mentions = own_mentions + sum(rivals.values())
    checked = verdicts["accurate"] + verdicts["wrong"]
    return {
        "answers": len(judged),
        "open_answers": len(open_),
        "mentioned_open": len(mentioned_open),
        "mention_pct": _pct(len(mentioned_open), len(open_)),
        "top_pick": len(top_pick),
        "top_pick_pct": _pct(len(top_pick), len(judged)),
        "share_of_voice_pct": _pct(own_mentions, all_mentions),
        "avg_rank": round(sum(ranks) / len(ranks), 1) if ranks else None,
        "accurate": verdicts["accurate"],
        "wrong": verdicts["wrong"],
        "not_in_fact_sheet": verdicts["not_in_fact_sheet"],
        "accuracy_pct": _pct(verdicts["accurate"], checked),
        "rivals": rivals.most_common(3),
        "errors": sum(1 for r in rows if r.error),
    }


def headline(brand: str, stage: str, s: dict) -> str:
    """One plain sentence per stage, built only from the numbers. Interpreting them is the strategist's job."""
    def pct(v: int | None) -> str:
        return "–" if v is None else f"{v}%"

    rivals = ", ".join(n for n, _ in s["rivals"][:2]) or "no one"
    if not s["answers"]:
        return "No answers judged."
    if stage == "find":
        return (f"Named in {s['mentioned_open']} of {s['open_answers']} answers where the shopper didn't name {brand} "
                f"({pct(s['mention_pct'])}). Named most instead: {rivals}.")
    if stage == "compare":
        return (f"{brand} gets {pct(s['share_of_voice_pct'])} of brand mentions and is the top pick in "
                f"{s['top_pick']} of {s['answers']} answers. Biggest rivals: {rivals}.")
    if stage == "choose":
        return (f"{pct(s['accuracy_pct'])} of checked price and range claims right, {s['wrong']} wrong. "
                f"Picked as the one to buy in {s['top_pick']} of {s['answers']} answers.")
    return (f"{pct(s['accuracy_pct'])} of checked claims right: {s['accurate']} right, {s['wrong']} wrong, "
            f"{s['not_in_fact_sheet']} not covered by the fact sheet.")


def stage_scorecard(brand: Brand, results: list[Result]) -> dict:
    models = list(dict.fromkeys(r.model for r in results))
    repeats = sorted({r.repeat for r in results})
    out = {}
    for stage, info in STAGES.items():
        rows = [r for r in results if r.question.stage == stage]
        if not rows:
            continue
        overall = stage_stats(brand, rows)
        # The main number for each repeat run. Answers vary, so the page shows a range, not one number.
        per_run = [stage_stats(brand, [r for r in rows if r.repeat == i])[info["main"]] for i in repeats]
        per_run = [v for v in per_run if v is not None]
        out[stage] = {
            **info,
            "overall": overall,
            "by_model": {m: stage_stats(brand, [r for r in rows if r.model == m]) for m in models},
            "spread": [min(per_run), max(per_run)] if len(per_run) > 1 else None,
            "headline": headline(brand.brand, stage, overall),
        }
    return out


def source_stats(brand: Brand, results: list[Result]) -> dict | None:
    """For grounded runs: which sites the answers cite, and whether citing the brand's own site
    goes with more accurate answers. This is the evidence that fixing sources fixes answers."""
    rows = [r for r in results if r.judgement and r.citations]
    if not rows:
        return None
    own = tuple(d.lower() for d in brand.domains)

    def is_own(d: str) -> bool:
        return bool(own) and (d in own or d.endswith(tuple("." + o for o in own)))

    domains: Counter[str] = Counter()
    wrong_by_domain: Counter[str] = Counter()
    for r in rows:
        cited = {c.domain for c in r.citations if c.cited and c.domain}
        domains.update(cited)
        if any(c.verdict == "wrong" for c in r.judgement.claims):
            wrong_by_domain.update(cited)

    def acc(group: list[Result]) -> dict:
        v = Counter(c.verdict for r in group for c in r.judgement.claims)
        return {"answers": len(group), "accurate": v["accurate"], "wrong": v["wrong"],
                "accuracy_pct": _pct(v["accurate"], v["accurate"] + v["wrong"])}

    with_own = [r for r in rows if any(c.cited and is_own(c.domain) for c in r.citations)]
    without_own = [r for r in rows if r not in with_own]
    return {
        "answers_with_citations": len(rows),
        "top_domains": domains.most_common(15),
        "domains_in_wrong_answers": wrong_by_domain.most_common(10),
        "cites_own_site": acc(with_own),
        "no_own_site": acc(without_own),
        "own_site_cited_pct": _pct(len(with_own), len(rows)),
    }


def scorecard(brand: Brand, results: list[Result]) -> dict:
    """Per-stage and per-model numbers, plus the lists the page shows: wrong claims and competitors."""
    own = {n.lower() for n in brand.names()}
    per_model: dict[str, dict] = {}
    wrong: list[dict] = []
    all_competitors: Counter[str] = Counter()
    own_open_mentions = 0

    for model in dict.fromkeys(r.model for r in results):
        rows = [r for r in results if r.model == model]
        s = stage_stats(brand, rows)
        open_ = [r for r in rows if r.judgement and not brand.named_in(r.question.q)]
        ranks = [r.judgement.brand_rank for r in open_ if r.judgement.brand_mentioned and r.judgement.brand_rank]
        # "Who gets recommended" counts open questions only, where the shopper didn't name the brand.
        competitors = Counter(c.strip() for r in open_ for c in r.judgement.competitors if c.strip().lower() not in own)
        all_competitors.update(competitors)
        own_open_mentions += s["mentioned_open"]
        for r in rows:
            for c in (r.judgement.claims if r.judgement else []):
                if c.verdict == "wrong":
                    wrong.append({"model": model, "stage": r.question.stage, "question": r.question.q,
                                  "claim": c.claim, "correction": c.correction})

        per_model[model] = {
            "visibility_pct": s["mention_pct"],
            "mentioned": s["mentioned_open"],
            "open_answers": s["open_answers"],
            "first_place": sum(1 for x in ranks if x == 1),
            "accuracy_pct": s["accuracy_pct"],
            "accurate": s["accurate"],
            "wrong": s["wrong"],
            "not_in_fact_sheet": s["not_in_fact_sheet"],
            "top_competitors": competitors.most_common(5),
            "errors": s["errors"],
            "cost_usd": round(sum(r.answer_usage.cost_usd + r.judge_usage.cost_usd for r in rows), 5),
        }

    return {
        "stages": stage_scorecard(brand, results),
        "sources": source_stats(brand, results),
        "models": per_model,
        "wrong_claims": wrong,
        "own_open_mentions": own_open_mentions,
        "top_competitors": all_competitors.most_common(8),
        "total_cost_usd": round(sum(m["cost_usd"] for m in per_model.values()), 5),
    }


def save_run(slug: str, brand: Brand, results: list[Result], judge_model: str, mock: bool, grounded: bool = False) -> dict:
    now = datetime.now(timezone.utc)
    run = {
        "id": f"{slug}-{now:%Y%m%d-%H%M%S}" + ("-mock" if mock else "") + ("-grounded" if grounded else ""),
        "brand": brand.brand,
        "slug": slug,
        "created_at": now.isoformat(timespec="seconds"),
        "mock": mock,
        "grounded": grounded,
        "judge_model": judge_model,
        "repeats": max((r.repeat for r in results), default=1),
        "fact_sheet": {"source": brand.source, "facts": [f.model_dump() for f in brand.facts]},
        "scorecard": scorecard(brand, results),
        "results": [r.model_dump() for r in results],
    }
    RUNS_DIR.mkdir(exist_ok=True)
    (RUNS_DIR / f"{run['id']}.json").write_text(json.dumps(run, indent=2, ensure_ascii=False))
    return run
