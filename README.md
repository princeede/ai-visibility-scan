# Brand scanner: AI Visibility Scan prototype

What do ChatGPT, Claude and Gemini tell shoppers about a brand, what do they get wrong, and where does the wrong information come from? This is the working prototype behind the AI Visibility Scan offering:

1. **Scan.** Ask each assistant the questions real shoppers ask, 3 times each, from memory and with web search on. The questions are grouped by customer stage: find, compare, choose, after-sale.
2. **Trace.** An AI judge checks every claim against the brand's own facts. Prices and models are read live from the brand's product pages, so the truth is current. Each wrong claim is kept with the sites the assistant cited.
3. **Fix.** Simple rules in the brand file sort each wrong claim into a cause and map it to a fix and the team that owns it.
4. **Prove.** A fixed question panel, with control questions the fixes don't target, gives a baseline to re-scan against.

The example brand is Brompton. The prototype isn't affiliated with Brompton.

## See the result (no keys needed)

**Start here:** https://princeede.github.io/ai-visibility-scan/ is a small app: pick the assistants, press Scan, watch it replay the saved Brompton scan from 28 November 2026 (720 answers, no sign-in or API keys), then step through the findings and the fix plan.

The full report, with the evidence behind every finding: https://princeede.github.io/ai-visibility-scan/report/brompton-report.html, or open [report/brompton-report.html](report/brompton-report.html) locally. Both pages are static files built from the saved runs in `runs/` by `uv run brand-report` (the app is `scanner/app.py`). The app adds up per-question, per-assistant counts in the browser, so toggling an assistant or the mode changes the numbers honestly.

## Run it

You need [uv](https://docs.astral.sh/uv/).

```bash
uv sync
cp .env.example .env        # add ANTHROPIC_API_KEY, OPENAI_API_KEY, GEMINI_API_KEY (missing keys are skipped)
uv run pytest               # offline tests, no API calls
uv run brand-scan brompton --mock   # offline demo run: canned answers, rule-based judge, no cost
```

The full pipeline, as used for the report:

```bash
uv run brand-catalogue brompton                     # read every bike's name, price and stock from brompton.com
uv run brand-scan brompton --questions brands/brompton.panel.yaml --grounded   # 40 questions, web search on
uv run brand-scan brompton --questions brands/brompton.panel.yaml              # same, from memory
uv run brand-report brompton --search runs/<grounded>.json --memory runs/<memory>.json \
    --example-search runs/<example grounded>.json --example-memory runs/<example memory>.json
```

Every live command prints a cost estimate and asks before spending anything. The full scan (720 answers) cost $4.11 in AI fees on 28 Nov 2026. Web search fees are billed per search and aren't included.

Other tools:

- `uv run python -m scanner.rejudge runs/<run>.json`: re-score saved answers against today's fact sheet, without asking the assistants again.
- `uv run python -m scanner.reliability runs/<a>.json runs/<b>.json`: how consistent the judge is across two scoring passes. Writes `runs/reliability.json`, which the report shows.
- `uv run uvicorn scanner.web:app --reload`: the older run browser, at http://127.0.0.1:8000.

## The brand file

`brands/brompton.yaml` holds everything brand-specific. A new client is a new file:

- **`catalogue`:** where to read live prices and models (a product sitemap, and which URLs are bikes). Prices and the current range then come from the brand's own product data at scan time.
- **`facts`:** the hand-checked facts the catalogue can't give (warranty, returns, servicing, specs), each dated.
- **`domains`:** the brand's own sites, to tell its pages apart from third-party sources.
- **`questions`:** a short demo set. The 40-question UK panel is in `brands/brompton.panel.yaml`, collected from Google UK autocomplete, brompton.com FAQs, Trustpilot and UK cycling forums.
- **`causes` and `fixes`:** readable rules that sort a wrong claim into a cause and map it to a fix and the team that owns it.
- **`site_findings`, `limits`, `report_example`:** what the report shows about the brand's own site, the method's limits, and the worked example.

## How it works

```
brand file ─► catalogue.py ─► providers.py ─► judge.py ─► scan.py ─► runs/<id>.json ─► report.py ─► report/<brand>-report.html
 facts,        live prices     ask each AI,   Claude checks  scores per     one file        Summary · Trace ·
 questions,    and models      3 runs, memory  every claim,   stage, sources  per run         Fix · Prove
 rules                         or web search   typed JSON     cited
```

- **Ask.** No system prompt, the way a shopper types it. In grounded mode each provider's own web search tool is on, set to the UK, and the cited pages are saved:
  - Anthropic `web_search`
  - OpenAI `web_search` with `user_location` (it defaults to the US otherwise)
  - Gemini `google_search`
- **Judge.** Claude reads the fact sheet, the question and the answer, then returns a typed `Judgement` through structured outputs. Every claim is marked `accurate`, `wrong` or `not_in_fact_sheet`. Claims the sheet doesn't cover are never counted as wrong.
- **Stage numbers:**
  - Find: how often the brand is named when the shopper didn't name it.
  - Compare: share of brand mentions.
  - Choose and After-sale: share of claims right, with control questions excluded.
- **Ranges.** Accuracy is shown with a 95% bootstrap interval over answers. Mentions are shown with the range across runs.

## Known limits

- **3 runs per question.** Published guidance recommends 7 or more, so treat stage numbers as ranges.
- **APIs, not apps.** Answers come from the assistants' APIs (Claude Haiku 5.5, gpt-5-mini, Gemini 3.8 Flash), not the consumer apps, which add memory and personalisation.
- **The judge is an LLM.** Judge consistency (the same answers scored twice) was 100% on mentions and 85% on "contains a wrong claim". That is agreement with itself, not accuracy against a human. So accuracy is reported as a range, and a strategist reviews every wrong claim. Next: a hand-labelled golden set, checked in CI, as I've done before for a support agent's evals.
- **Claude judges Claude's answers.** That risks self-preference bias. Next: a judge from a different provider, or two judges that must agree.
- **Search fees** aren't included in the cost shown.
