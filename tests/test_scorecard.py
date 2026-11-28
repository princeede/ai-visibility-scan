"""Offline checks: mock answers through the rule-based judge into the scorecard. No API calls."""

import asyncio

from scanner.mock import MockJudge, mock_providers
from scanner.models import STAGES, load_brand
from scanner.scan import limit_per_stage, run_scan, scorecard


def run_mock(repeats: int = 1):
    brand = load_brand("brompton")
    results = asyncio.run(run_scan(brand, mock_providers(brand), MockJudge(brand), repeats=repeats))
    return brand, results, scorecard(brand, results)


def test_every_question_is_answered_by_every_model_every_run():
    brand, results, _ = run_mock(repeats=2)
    assert len(results) == len(brand.questions) * 2 * 2
    assert {r.repeat for r in results} == {1, 2}
    assert all(r.error is None and r.judgement for r in results)


def test_every_stage_has_four_questions_and_a_headline_in_journey_order():
    brand, _, sc = run_mock()
    assert list(sc["stages"]) == list(STAGES)
    for stage in STAGES:
        assert sum(q.stage == stage for q in brand.questions) == 4
        assert sc["stages"][stage]["headline"]


def test_stale_model_scores_worse_than_good_model():
    _, _, sc = run_mock()
    good, stale = sc["models"]["mock-good (mock)"], sc["models"]["mock-stale (mock)"]
    assert good["visibility_pct"] > stale["visibility_pct"]
    assert good["wrong"] == 0 and stale["wrong"] > 0
    assert good["accuracy_pct"] == 100


def test_stage_numbers_split_by_model():
    _, _, sc = run_mock()
    find, compare = sc["stages"]["find"]["by_model"], sc["stages"]["compare"]["by_model"]
    assert find["mock-good (mock)"]["mention_pct"] == 100
    assert find["mock-stale (mock)"]["mention_pct"] == 25
    assert compare["mock-good (mock)"]["share_of_voice_pct"] > compare["mock-stale (mock)"]["share_of_voice_pct"]
    assert compare["mock-good (mock)"]["top_pick"] > compare["mock-stale (mock)"]["top_pick"]


def test_a_mention_only_counts_as_visibility_when_the_question_does_not_name_the_brand():
    brand, _, sc = run_mock()
    # Compare has two questions that name Brompton and two that don't; only the open ones count.
    compare = sc["stages"]["compare"]["by_model"]["mock-good (mock)"]
    assert compare["answers"] == 4 and compare["open_answers"] == 2
    assert brand.named_in("Brompton or Tern?") and not brand.named_in("Tern or Dahon?")


def test_after_sale_catches_a_wrong_service_price():
    _, _, sc = run_mock()
    wrong = [w for w in sc["wrong_claims"] if w["stage"] == "after_sale"]
    assert wrong and all(w["model"] == "mock-stale (mock)" for w in wrong)


def test_wrong_claims_carry_a_correction_and_the_question():
    _, _, sc = run_mock()
    invented = [w for w in sc["wrong_claims"] if "S Line" in w["claim"]]
    assert invented and "Current range" in invented[0]["correction"]
    assert all(w["question"] for w in sc["wrong_claims"])


def test_brand_is_not_counted_as_its_own_competitor():
    _, _, sc = run_mock()
    names = [n.lower() for n, _ in sc["top_competitors"]]
    assert "brompton" not in names and "tern" in names


def test_identical_runs_give_a_zero_width_range():
    _, _, sc = run_mock(repeats=2)
    lo, hi = sc["stages"]["find"]["spread"]
    assert lo == hi == sc["stages"]["find"]["overall"]["mention_pct"]
    _, _, single = run_mock()
    assert single["stages"]["find"]["spread"] is None


def test_limit_keeps_the_first_questions_of_each_stage():
    brand = load_brand("brompton")
    limit_per_stage(brand, 1)
    assert [q.stage for q in brand.questions] == list(STAGES)


def test_catalogue_facts_from_product_data():
    from scanner.catalogue import Catalogue, Product, to_facts

    cat = Catalogue(read_at="2026-11-28T12:00:00+00:00", sitemap="x", products=[
        Product(name="A Line - 3-speed", url="https://b/p/1/a-line-23", min_price=999, max_price=999, in_stock=True),
        Product(name="T Line - 4-speed", url="https://b/p/2/t-line-urban-23", min_price=5099, max_price=5099, in_stock=True),
        Product(name="C Line - 6-speed - Reworked - Grade 4", url="https://b/p/3/c-line-6", min_price=1014, max_price=1014),
        Product(name="C Line - 4-speed", url="https://b/p/4/c-line-4-speed-uk", min_price=1449, max_price=1559, in_stock=True),
    ])
    facts = {f.key: f.fact for f in to_facts(cat)}
    assert "A Line - 3-speed at £999" in facts["cheapest_new"]
    assert "6-speed" in facts["renewed"] and "4-speed" not in facts["renewed"].split("no longer sold new")[1]
    assert "'Urban' (T Line - 4-speed)" in facts["legacy_names"]
    assert "C Line from £1,449" in facts["range_new"]


def test_report_builds_from_a_run():
    from datetime import datetime, timezone

    from scanner.report import build
    from scanner.scan import scorecard as make_scorecard

    brand, results, _ = run_mock(repeats=2)
    run = {"id": "mock", "brand": brand.brand, "created_at": datetime.now(timezone.utc).isoformat(), "repeats": 2,
           "fact_sheet": {"source": brand.source}, "scorecard": make_scorecard(brand, results),
           "results": [r.model_dump() for r in results]}
    page = build("brompton", run, run, None, None)
    for section in ('id="summary"', 'id="trace"', 'id="fix"', 'id="prove"', 'id="method"'):
        assert section in page
    assert "One source of product truth" in page and "<script>" in page


def test_app_replays_a_run_and_links_to_the_report():
    import json
    from datetime import datetime, timezone

    from scanner.app import app_data, build_app
    from scanner.scan import scorecard as make_scorecard

    brand, results, _ = run_mock(repeats=2)
    run = {"id": "mock", "brand": brand.brand, "created_at": datetime(2026, 11, 28, tzinfo=timezone.utc).isoformat(),
           "repeats": 2, "scorecard": make_scorecard(brand, results), "results": [r.model_dump() for r in results]}
    data = app_data("brompton", run, run, None, None, "report/brompton-report.html")
    assert data["date"] == "28 November 2026" and data["answers"] == {"search": len(results), "memory": len(results)}
    assert len(data["questions"]) == len(brand.questions) and data["domain"] == "brompton.com"
    # Per-question counts add back up to the run's own totals.
    assert sum(c["n"] for q in data["questions"] for c in q["m"]["search"].values()) == len(results)
    page = build_app("brompton", run, run, None, None, "report/brompton-report.html")
    assert 'id="s-start"' in page and 'id="s-scan"' in page and 'id="s-insights"' in page
    assert "/ai-visibility-scan/" not in page and "report/brompton-report.html" in page
