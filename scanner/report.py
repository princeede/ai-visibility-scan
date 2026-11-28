"""Build the client report: one self-contained HTML file from saved runs.

The report follows the offering: Summary (what AI says), Trace (what's wrong and where it came
from), Fix (each cause mapped to the DEPT® team that fixes it) and Prove (the fixed question
panel and today's baseline). Everything is computed from the run files; nothing is typed in by hand
except the brand file's cause-to-fix rules, site findings and limits.

Run:
  uv run brand-report brompton \
      --search runs/<grounded run>.json --memory runs/<memory run>.json \
      --example-search runs/<example grounded>.json --example-memory runs/<example memory>.json
"""

from __future__ import annotations

import argparse
import html
import json
import os
import random
import re
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

import yaml

from .models import BRANDS_DIR, ROOT, RUNS_DIR, STAGES

STAGE_LABEL = {k: v["label"] for k, v in STAGES.items()}
MODEL_SHORT = lambda m: m.split(" (")[0]  # "Claude (claude-haiku-5-5) + search" -> "Claude"
e = html.escape


# ---------- numbers --------------------------------------------------------------------

def _verdicts(rows: list[dict]) -> Counter:
    return Counter(c["verdict"] for r in rows if r["judgement"] for c in r["judgement"]["claims"])


def accuracy(rows: list[dict]) -> int | None:
    v = _verdicts(rows)
    n = v["accurate"] + v["wrong"]
    return round(100 * v["accurate"] / n) if n else None


def bootstrap(rows: list[dict], n: int = 1000, seed: int = 1) -> tuple[int, int] | None:
    """95% interval for accuracy, resampling answers (not claims), because claims in one answer move together."""
    rows = [r for r in rows if r["judgement"]]
    if not rows:
        return None
    rng, vals = random.Random(seed), []
    for _ in range(n):
        v = _verdicts([rng.choice(rows) for _ in rows])
        t = v["accurate"] + v["wrong"]
        if t:
            vals.append(v["accurate"] / t)
    vals.sort()
    return round(100 * vals[int(0.025 * len(vals))]), round(100 * vals[int(0.975 * len(vals)) - 1])


def stage_numbers(run: dict, brand: str) -> dict:
    """One headline number per stage. Choose and After-sale exclude control questions."""
    out = {}
    sc = run["scorecard"]["stages"]
    for st, info in STAGES.items():
        if st not in sc:
            continue
        main = info["main"]
        if main == "accuracy_pct":
            rows = [r for r in run["results"] if r["question"]["stage"] == st and not r["question"].get("control")]
            out[st] = {"value": accuracy(rows), "ci": bootstrap(rows), "kind": "right"}
        else:
            out[st] = {"value": sc[st]["overall"][main], "ci": tuple(sc[st]["spread"]) if sc[st]["spread"] else None,
                       "kind": "named" if main == "mention_pct" else "share"}
    return out


def per_question(run: dict, brand_names: list[str]) -> dict[str, dict]:
    d: dict[str, dict] = defaultdict(lambda: {"n": 0, "mentioned": 0, "rows": []})
    for r in run["results"]:
        if not r["judgement"]:
            continue
        q = d[r["question"]["q"]]
        q.update(stage=r["question"]["stage"], control=r["question"].get("control", False))
        q["n"] += 1
        q["mentioned"] += r["judgement"]["brand_mentioned"]
        q["rows"].append(r)
    for text, q in d.items():
        q["accuracy"] = accuracy(q["rows"])
        q["named_in_question"] = any(n.lower() in text.lower() for n in brand_names)
    return d


# ---------- trace ------------------------------------------------------------------------

def classify(claim: str, causes: list[dict]) -> dict:
    for c in causes:
        if re.search(c["match"], claim, re.I):
            return c
    return causes[-1]


def best_sentence(answer: str, claim: str) -> str:
    words = set(re.findall(r"[a-z0-9£]+", claim.lower()))
    parts = re.split(r"(?<=[.!?])\s+|\n+", answer.replace("**", ""))
    best = max(parts, key=lambda p: len(words & set(re.findall(r"[a-z0-9£]+", p.lower()))), default="")
    best = best.strip(" -*#|")
    return best if len(best) <= 240 else best[:237] + "…"


def wrong_claims(run: dict, causes: list[dict]) -> list[dict]:
    out = []
    for r in run["results"]:
        if not r["judgement"]:
            continue
        cited = sorted({c["domain"] for c in r.get("citations", []) if c.get("cited") and c.get("domain")})
        for c in r["judgement"]["claims"]:
            if c["verdict"] != "wrong":
                continue
            cause = classify(c["claim"], causes)
            out.append({"model": MODEL_SHORT(r["model"]), "stage": r["question"]["stage"], "q": r["question"]["q"],
                        "run": r["repeat"], "claim": c["claim"], "correction": c.get("correction") or "",
                        "said": best_sentence(r["answer"], c["claim"]), "cited": cited, "cause": cause["id"]})
    return out


def is_own(domain: str, own: list[str]) -> bool:
    return any(domain == o or domain.endswith("." + o) for o in own)


def domain_share(run: dict, pattern: str, own: list[str], top: int = 5) -> list[tuple[str, int, int]]:
    """For each cited site (5+ answers): answers citing it, and how many of those match `pattern`
    (e.g. old model names). The brand's own site is always shown, for comparison."""
    cites: Counter[str] = Counter()
    hits: Counter[str] = Counter()
    rx = re.compile(pattern, re.I)
    for r in run["results"]:
        doms = {c["domain"] for c in r.get("citations", []) if c.get("cited") and c.get("domain")}
        doms = {own[0] if is_own(d, own) else d for d in doms}
        cites.update(doms)
        if rx.search(r["answer"] or ""):
            hits.update(doms)
    rows = sorted(((d, hits[d], n) for d, n in cites.items() if n >= 5 and hits[d] and d not in own),
                  key=lambda x: -x[1] / x[2])[:top]
    if own and own[0] in cites:
        rows.append((own[0], hits[own[0]], cites[own[0]]))
    return rows


# ---------- html -------------------------------------------------------------------------

CSS = """
:root{--ink:#1A2233;--paper:#FAF8F4;--cool:#EEF2F6;--card:#fff;--muted:#4A5366;--line:#DCD8CF;--bad:#B93D12;--badbar:#E8774A;--badsoft:#FCE9E0;--good:#0F7558;--goodbar:#2BA57E;--goodsoft:#E2F4EC;--dept:#5141B8;--deptsoft:#ECEAFB;--warn:#8A4B06;--warnsoft:#FDF1DC}
*{box-sizing:border-box}[hidden]{display:none!important}body{margin:0;background:var(--paper);color:var(--ink);font:16px/1.55 Inter,Arial,sans-serif}
h1,h2,h3{font-family:'Space Grotesk',Arial,sans-serif;margin:0 0 .4em;line-height:1.15}h1{font-size:34px}h2{font-size:26px}h3{font-size:18px}
header{background:var(--ink);color:#F4F2EC;padding:28px 40px}header p{margin:4px 0 0;color:#C9CFDB}
nav{position:sticky;top:0;z-index:5;background:var(--paper);border-bottom:1px solid var(--line);padding:10px 40px;display:flex;gap:8px;flex-wrap:wrap}
nav a{color:var(--ink);text-decoration:none;font-weight:600;padding:6px 14px;border-radius:999px;border:1px solid var(--line);background:#fff}nav a:hover{border-color:var(--dept)}
main{max-width:1180px;margin:0 auto;padding:8px 40px 60px}section{padding:36px 0;border-bottom:1px solid var(--line);scroll-margin-top:64px}
.eyebrow{font-size:13px;font-weight:600;letter-spacing:.08em;text-transform:uppercase;color:var(--dept);margin:0 0 6px}
.lede{color:var(--muted);max-width:820px;margin:0 0 20px}
.grid{display:grid;gap:14px}.g4{grid-template-columns:repeat(4,minmax(0,1fr))}.g3{grid-template-columns:repeat(3,minmax(0,1fr))}.g2{grid-template-columns:repeat(2,minmax(0,1fr))}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px 18px}
.card.bad{background:var(--badsoft);border:2px solid var(--bad)}.card.good{background:var(--goodsoft);border-color:var(--goodbar)}.card.dept{background:var(--deptsoft);border-color:#C9C3F2}.card.warn{background:var(--warnsoft);border-color:#F0C77E}
.step{font-size:13px;font-weight:600;color:var(--muted);margin:0}.num{font-family:'Space Grotesk',Arial,sans-serif;font-size:44px;font-weight:700;line-height:1.05;margin:4px 0}
.small{font-size:14px;color:var(--muted);margin:0}.ci{font-size:13px;color:var(--muted)}
.tog{display:inline-flex;border:1px solid var(--line);border-radius:999px;overflow:hidden;margin:0 0 14px;background:#fff}.tog button{border:0;background:none;padding:7px 16px;font:600 14px Inter,Arial,sans-serif;cursor:pointer;color:var(--muted)}.tog button.on{background:var(--ink);color:#fff}
.bar{display:flex;align-items:center;gap:10px;margin:6px 0}.bar .l{width:210px;font-size:14px;color:var(--muted)}.bar .t{flex:1;height:14px;background:#E6E2DA;border-radius:0 6px 6px 0;overflow:hidden}.bar .f{height:14px;background:var(--badbar)}.bar .f.good{background:var(--goodbar)}.bar .v{width:90px;text-align:right;font-weight:600;font-size:14px}
table{width:100%;border-collapse:collapse;font-size:14px}th,td{text-align:left;padding:7px 8px;border-bottom:1px solid var(--line);vertical-align:top}th{font-size:13px;color:var(--muted)}
.pill{display:inline-block;font-size:12px;font-weight:600;padding:2px 9px;border-radius:999px;background:var(--cool);color:var(--muted)}.pill.bad{background:var(--badsoft);color:var(--bad)}.pill.good{background:var(--goodsoft);color:var(--good)}.pill.dept{background:var(--deptsoft);color:var(--dept)}
.claim{border-left:4px solid var(--bad);padding:6px 0 6px 12px;margin:10px 0}.claim .said{font-style:italic}.claim .fact{color:var(--good);font-size:14px}.claim .meta{font-size:12px;color:var(--muted)}
details{margin:8px 0}summary{cursor:pointer;font-weight:600;color:var(--dept)}
.ans{display:flex;gap:10px;align-items:baseline;padding:6px 0;border-top:1px solid var(--line);font-size:14px}.ans b{width:80px;flex:none}.ans i{flex:1}
footer{max-width:1180px;margin:0 auto;padding:20px 40px 60px;color:var(--muted);font-size:13px}
@media (max-width:900px){.g4,.g3{grid-template-columns:repeat(2,minmax(0,1fr))}.g2{grid-template-columns:1fr}}
"""

JS = """
function mode(m){document.querySelectorAll('[data-mode]').forEach(el=>el.hidden=el.dataset.mode!==m);
document.querySelectorAll('.tog button').forEach(b=>b.classList.toggle('on',b.dataset.m===m));}
mode('search');
"""


def pct(v) -> str:
    return "–" if v is None else f"{v}%"


def stage_cards(nums: dict, mode: str) -> str:
    labels = {"named": "named when the shopper didn't name a brand", "share": "of brand mentions in comparisons",
              "right": "of claims right (control questions excluded)"}
    cards = []
    for i, (st, n) in enumerate(nums.items(), 1):
        weak = n["kind"] == "right" and n["value"] is not None and n["value"] < 70
        good = n["kind"] == "right" and n["value"] is not None and n["value"] >= 85
        cls = "bad" if weak else "good" if good else ""
        ci = f"<p class='ci'>range {n['ci'][0]}–{n['ci'][1]}%</p>" if n["ci"] and n["ci"][0] != n["ci"][1] else "<p class='ci'>same in every run</p>" if n["ci"] else ""
        cards.append(f"<div class='card {cls}'><p class='step'>{i} · {e(STAGE_LABEL[st])}</p><p class='num'>{pct(n['value'])}</p>"
                     f"<p class='small'>{labels[n['kind']]}</p>{ci}</div>")
    return f"<div class='grid g4' data-mode='{mode}'>{''.join(cards)}</div>"


def example_block(ex_memory: dict | None, ex_search: dict | None, cfg: dict) -> str:
    if not cfg or not (ex_memory or ex_search):
        return ""
    q, rx = cfg["question"], re.compile(cfg["correct_pattern"], re.I)

    def rows(run: dict | None, mode: str) -> str:
        if not run:
            return f"<div data-mode='{mode}'><p class='small'>Not run in this mode.</p></div>"
        by_model: dict[str, list] = defaultdict(list)
        for r in run["results"]:
            if r["question"]["q"] == q and r["answer"]:
                by_model[MODEL_SHORT(r["model"])].append(r)
        out = []
        for m, rs in by_model.items():
            right = sum(bool(rx.search(r["answer"])) for r in rs)
            first = best_sentence(rs[0]["answer"], "cheapest new " + q)
            tone = "good" if right == len(rs) else "bad" if right == 0 else ""
            out.append(f"<div class='ans'><b>{e(m)}</b><i>“{e(first)}”</i><span class='pill {tone}'>{cfg['correct_label']} in {right} of {len(rs)} runs</span></div>")
        return f"<div data-mode='{mode}'>{''.join(out)}</div>"

    return (f"<div class='card' style='margin-top:16px'><p class='step'>Worked example</p><h3>“{e(q)}”</h3>"
            f"<p class='small'>Right answer: {e(cfg['right_answer'])}</p>{rows(ex_memory, 'memory')}{rows(ex_search, 'search')}</div>")


def build(slug: str, search: dict, memory: dict | None, ex_search: dict | None, ex_memory: dict | None) -> str:
    cfg = yaml.safe_load((BRANDS_DIR / f"{slug}.yaml").read_text())
    brand, own = cfg["brand"], cfg.get("domains", [])
    names = [brand, *cfg.get("aliases", [])]
    causes, fixes = cfg["causes"], {f["id"]: f for f in cfg["fixes"]}
    rel_path = RUNS_DIR / "reliability.json"
    rel = json.loads(rel_path.read_text()) if rel_path.exists() else None

    nums_s = stage_numbers(search, brand)
    nums_m = stage_numbers(memory, brand) if memory else None
    pq_s = per_question(search, names)
    pq_m = per_question(memory, names) if memory else {}
    wrong = wrong_claims(search, causes)
    by_cause = Counter(w["cause"] for w in wrong)
    gaps = [(q, d) for q, d in pq_s.items() if not d["named_in_question"] and not d["control"] and d["n"]
            and 100 * d["mentioned"] / d["n"] < cfg.get("visibility_gap_below_pct", 50)]
    retired = next(c for c in causes if c["id"] == "retired_name")["match"]
    shares = domain_share(search, retired, own)
    src = search["scorecard"].get("sources") or {}
    n_answers = len(search["results"]) + (len(memory["results"]) if memory else 0)
    cost = search["scorecard"]["total_cost_usd"] + (memory["scorecard"]["total_cost_usd"] if memory else 0)
    models = sorted({MODEL_SHORT(r["model"]) for r in search["results"]})
    n_q = len(pq_s)

    # Summary
    weakest = min((s for s in nums_s if nums_s[s]["kind"] == "right"), key=lambda s: nums_s[s]["value"] or 101)
    summary = f"""
<section id="summary"><p class="eyebrow">1 · Summary</p>
<h2>AI finds {e(brand)}, then gets the buying facts wrong</h2>
<p class="lede">{n_q} questions real UK shoppers ask, put to {', '.join(models)}, {search.get('repeats', 3)} times each, with web search on and from memory: {n_answers} answers, each claim checked against {e(brand)}'s own facts read live on {search['created_at'][:10]}. The weakest stage is <b>{e(STAGE_LABEL[weakest])}</b>, where {100 - (nums_s[weakest]['value'] or 0)}% of claims are wrong even with web search.</p>
<div class="tog"><button data-m="search" onclick="mode('search')">AI with web search</button><button data-m="memory" onclick="mode('memory')">AI from memory</button></div>
{stage_cards(nums_s, 'search')}{stage_cards(nums_m, 'memory') if nums_m else "<div data-mode='memory'><p class='small'>No memory run.</p></div>"}
{example_block(ex_memory, ex_search, cfg.get('report_example'))}
</section>"""

    # Trace
    cause_label = {c["id"]: c["label"] for c in causes}
    groups = []
    for c in causes:  # the brand file's order: clearest causes first, the catch-all last
        cid, n = c["id"], by_cause.get(c["id"], 0)
        if not n:
            continue
        rx = re.compile(c["match"], re.I)
        # Show first the claims whose quoted sentence visibly contains the error.
        items = sorted((w for w in wrong if w["cause"] == cid), key=lambda w: not rx.search(w["said"]))
        def claim_html(w):
            cited = ", ".join(w["cited"]) if w["cited"] else "no sites cited"
            return (f"<div class='claim'><div class='said'>{e(w['model'])}: “{e(w['said'])}”</div>"
                    f"<div class='fact'>Fact: {e(w['correction'])}</div>"
                    f"<div class='meta'>{e(STAGE_LABEL[w['stage']])} · “{e(w['q'])}” · run {w['run']} · cited: {e(cited)}</div></div>")
        if cid == "other":  # the catch-all is where the judge is weakest: collapsed, for review by hand
            groups.append(f"<div class='card'><h3>{e(cause_label[cid])} <span class='pill'>{n}</span></h3>"
                          f"<p class='small'>Claims that fit no rule above. This is where the AI judge is least reliable, so a strategist checks these by hand before any reach a client or trigger a fix.</p>"
                          f"<details><summary>Show all {n}</summary>{''.join(claim_html(w) for w in items)}</details></div>")
            continue
        head, rest = items[:3], items[3:]
        more = f"<details><summary>All {len(items)} claims</summary>{''.join(claim_html(w) for w in rest)}</details>" if rest else ""
        groups.append(f"<div class='card'><h3>{e(cause_label[cid])} <span class='pill bad'>{n}</span></h3>{''.join(claim_html(w) for w in head)}{more}</div>")
    share_bars = "".join(
        f"<div class='bar'><span class='l'>{e(d)}</span><span class='t'><span class='f {'good' if d in own else ''}' style='width:{round(100*h/n)}%;display:block'></span></span><span class='v'>{round(100*h/n)}% <span class='ci'>({h}/{n})</span></span></div>"
        for d, h, n in shares)
    acc_rows = ""
    for st in ("choose", "after_sale"):
        rows = [r for r in search["results"] if r["judgement"] and r["question"]["stage"] == st]
        w = [r for r in rows if any(c.get("cited") and is_own(c.get("domain", ""), own) for c in r.get("citations", []))]
        wo = [r for r in rows if r not in w]
        acc_rows += f"<tr><td>{e(STAGE_LABEL[st])}</td><td>{pct(accuracy(w))} <span class='ci'>({len(w)} answers)</span></td><td>{pct(accuracy(wo))} <span class='ci'>({len(wo)} answers)</span></td></tr>"
    top = ", ".join(f"{d} ({n})" for d, n in (src.get("top_domains") or [])[:8])
    trace = f"""
<section id="trace"><p class="eyebrow">2 · Trace</p>
<h2>What's wrong, and where it came from</h2>
<p class="lede">{len(wrong)} wrong claims in the web-search answers, sorted by cause with simple rules in the brand file. Each shows what the assistant said, the fact it got wrong, and the sites it cited.</p>
<div class="grid g2">
<div class="card"><h3>Where old model names come from</h3><p class="small">Of answers citing each site, the share that names a model {e(brand)} no longer sells new. Second-hand sites come up on used-bike questions, where old models are expected.</p>{share_bars}</div>
<div class="card"><h3>Citing {e(brand)}'s own site goes with better answers</h3><table><tr><th>Stage</th><th>Cites {e(own[0] if own else 'brand site')}</th><th>Doesn't</th></tr>{acc_rows}</table>
<p class="small" style="margin-top:10px">Most cited sites: {e(top)}. A correlation across different answers, not a controlled test: the Prove section is the test.</p></div>
</div>
<div class="grid g2" style="margin-top:14px">{''.join(groups)}</div>
</section>"""

    # Fix
    fix_cards = []
    for fid, f in fixes.items():
        triggered = Counter(w["cause"] for w in wrong if next(c for c in causes if c["id"] == w["cause"])["fix"] == fid)
        why = [f"{n} × {e(cause_label[c])}" for c, n in triggered.most_common()]
        why += [e(s["text"]) for s in cfg.get("site_findings", []) if s["fix"] == fid]
        if fid == "content":
            why += [f"Named in only {d['mentioned']} of {d['n']} answers: “{e(q)}”" for q, d in sorted(gaps, key=lambda x: x[1]["mentioned"] / x[1]["n"])]
        evidence = "".join(f"<li>{w}</li>" for w in why) or "<li>Nothing triggered this fix in this scan.</li>"
        fix_cards.append(f"<div class='card dept'><h3>{e(f['title'])}</h3><p class='small'>{e(f['what'])}</p><p><span class='pill dept'>{e(f['teams'])}</span></p>"
                         f"<p class='step' style='margin-top:8px'>Why, from this scan</p><ul class='small' style='margin:4px 0 0;padding-left:18px'>{evidence}</ul></div>")
    fix = f"""
<section id="fix"><p class="eyebrow">3 · Fix</p>
<h2>Four fixes, and the teams that would make them</h2>
<p class="lede">Each cause found in the trace maps to one fix in the brand file. A DEPT® strategist reviews the list, checks every wrong claim, and agrees the actions with the client.</p>
<div class="grid g2">{''.join(fix_cards)}</div>
</section>"""

    # Prove
    prow = []
    control_tag = " <span class='pill'>control</span>"
    for q, d in sorted(pq_s.items(), key=lambda x: (list(STAGES).index(x[1]["stage"]), x[1]["control"])):
        m = pq_m.get(q, {})
        prow.append(f"<tr><td>{e(STAGE_LABEL[d['stage']])}</td><td>{e(q)}{control_tag if d['control'] else ''}</td>"
                    f"<td>{d['mentioned']}/{d['n']}</td><td>{pct(d['accuracy'])}</td><td>{pct(m.get('accuracy'))}</td></tr>")
    rel_html = ""
    if rel:
        rel_html = (f"<div class='card'><h3>Checking the checker</h3><p class='small'>The same {rel['answers']} answers scored twice by the AI judge:</p>"
                    f"<div class='bar'><span class='l'>Brand mentioned</span><span class='t'><span class='f good' style='width:{rel['brand_mentioned']['agreement_pct']}%;display:block'></span></span><span class='v'>{rel['brand_mentioned']['agreement_pct']}%</span></div>"
                    f"<div class='bar'><span class='l'>Top pick</span><span class='t'><span class='f good' style='width:{rel['top_pick_is_brand']['agreement_pct']}%;display:block'></span></span><span class='v'>{rel['top_pick_is_brand']['agreement_pct']}%</span></div>"
                    f"<div class='bar'><span class='l'>Contains a wrong claim</span><span class='t'><span class='f' style='width:{rel['has_wrong_claim']['agreement_pct']}%;display:block;background:#E9A23B'></span></span><span class='v'>{rel['has_wrong_claim']['agreement_pct']}%</span></div>"
                    f"<p class='small'>So mentions are reported as they are; accuracy is shown as a range, and a strategist reviews every wrong claim.</p></div>")
    controls = sum(d["control"] for d in pq_s.values())
    prove = f"""
<section id="prove"><p class="eyebrow">4 · Prove</p>
<h2>Same questions after the fixes, against questions we didn't touch</h2>
<p class="lede">The {n_q} questions stay fixed so re-scans compare like with like. {controls} are controls the fixes don't target. Re-scan at 2, 4 and 8 weeks: if the fixed questions improve and the controls don't, the fix gets the credit, not a model update.</p>
<div class="grid g3">
<div class="card"><h3>Baseline today</h3><p class="small">The table below is the starting point for every question, per mode.</p></div>
<div class="card"><h3>What counts as success</h3><p class="small">Accuracy on targeted Choose and After-sale questions rises beyond the controls; more answers cite {e(own[0] if own else 'the brand site')} or an updated partner page; named wrong claims stop appearing.</p></div>
{rel_html}
</div>
<details style="margin-top:16px" open><summary>The {n_q}-question panel and today's baseline</summary>
<table><tr><th>Stage</th><th>Question</th><th>{e(brand)} named</th><th>Claims right, with search</th><th>From memory</th></tr>{''.join(prow)}</table></details>
</section>"""

    limits = "".join(f"<li>{e(x)}</li>" for x in cfg.get("limits", []))
    method = f"""
<section id="method"><p class="eyebrow">Method and limits</p><h2>How this was made, and what it can't tell you</h2>
<ul class="lede">{limits}</ul>
<p class="small">Runs: {e(search['id'])}{', ' + e(memory['id']) if memory else ''}. AI fees for these runs: ${cost:.2f}. Facts: {e(search['fact_sheet']['source'])}.</p>
</section>"""

    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{e(brand)} AI Visibility Report</title>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Space+Grotesk:wght@500;700&family=Inter:wght@400;600&display=swap">
<style>{CSS}</style></head><body>
<header><p style="color:#B9B2F0;font-weight:600;letter-spacing:.08em;text-transform:uppercase;font-size:13px;margin:0">DEPT® prototype · AI Visibility Scan</p>
<h1>{e(brand)} AI Visibility Report</h1><p>Scanned {e(search['created_at'][:10])} · {', '.join(models)} · {n_q} UK shopper questions · not affiliated with {e(brand)}</p></header>
<nav><a href="#summary">1 · Summary</a><a href="#trace">2 · Trace</a><a href="#fix">3 · Fix</a><a href="#prove">4 · Prove</a><a href="#method">Method and limits</a></nav>
<main>{summary}{trace}{fix}{prove}{method}</main>
<footer>Built by the brand-scanner prototype on {date.today().isoformat()}. Every number on this page is computed from the run files listed above.</footer>
<script>{JS}</script></body></html>"""


LANDING_CSS = """
.btn{display:inline-block;font:600 16px Inter,Arial,sans-serif;padding:12px 22px;border-radius:999px;text-decoration:none;cursor:pointer;border:1px solid var(--ink)}
.btn.primary{background:var(--ink);color:#fff}.btn.primary:hover{background:#2C3850}
.btn.secondary{background:#fff;color:var(--ink);border-color:var(--line)}.btn.secondary:hover{border-color:var(--dept)}
.btn:focus-visible{outline:3px solid var(--dept);outline-offset:2px}
.actions{display:flex;gap:12px;flex-wrap:wrap;align-items:center;margin-top:14px}
.cfg .card p.v{font-family:'Space Grotesk',Arial,sans-serif;font-size:22px;font-weight:700;margin:4px 0 2px}
#done h3:focus{outline:none}
@media (max-width:600px){header,main,footer{padding-left:20px;padding-right:20px}.g3{grid-template-columns:1fr}.btn{width:100%;text-align:center}}
"""


def long_date(iso: str) -> str:
    d = date.fromisoformat(iso[:10])
    return f"{d.day} {d.strftime('%B %Y')}"


def build_landing(slug: str, search: dict, memory: dict | None, report_href: str) -> str:
    """The reviewer's entry page: the scan setup at a glance, a replay of the saved run, and the way into the report.
    Every figure comes from the brand file and the run files."""
    cfg = yaml.safe_load((BRANDS_DIR / f"{slug}.yaml").read_text())
    brand, market = cfg["brand"], cfg.get("market", "")
    questions = {r["question"]["q"]: r["question"]["stage"] for r in search["results"]}
    per_stage = Counter(questions.values())
    models = sorted({MODEL_SHORT(r["model"]) for r in search["results"]})
    n_search, n_memory = len(search["results"]), len(memory["results"]) if memory else 0
    when = long_date(search["created_at"])
    stages = ", ".join(f"{per_stage[s]} {STAGE_LABEL[s].lower()}" for s in STAGES if per_stage[s])
    modes = "With web search" + (" and from memory" if memory else "")
    cards = [
        ("Brand", brand, "Example client"),
        ("Market", market or "Not set", "Prices in pounds, UK rivals"),
        ("Shopper prompts", f"{len(questions)} questions", stages),
        ("Assistants", ", ".join(models), "Through their official APIs"),
        ("Modes", f"{2 if memory else 1} modes", modes + ": what AI finds now, and what it learned in training"),
        ("Runs", f"{search.get('repeats', 3)} per prompt", "Because answers vary from run to run"),
    ]
    card_html = "".join(f"<div class='card'><p class='step'>{e(k)}</p><p class='v'>{e(v)}</p><p class='small'>{e(sub)}</p></div>"
                        for k, v, sub in cards)
    href = e(report_href)
    memory_part = f", {n_memory} from memory" if memory else ""
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{e(brand)} AI Visibility Scan</title>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Space+Grotesk:wght@500;700&family=Inter:wght@400;600&display=swap">
<style>{CSS}{LANDING_CSS}</style></head><body>
<header><p style="color:#B9B2F0;font-weight:600;letter-spacing:.08em;text-transform:uppercase;font-size:13px;margin:0">DEPT® prototype · AI Visibility Scan</p>
<h1>Run a scan: {e(brand)}</h1><p>What ChatGPT, Claude and Gemini tell UK shoppers about a brand, what they get wrong, and how to fix it. Not affiliated with {e(brand)}.</p></header>
<main>
<section style="border-bottom:0">
<p class="eyebrow">1 · Scan setup</p>
<h2>What goes into the scan</h2>
<p class="lede">These inputs are fixed for this demo. For a new client, they come from one brand file: its facts, rivals and the questions its shoppers ask.</p>
<div class="grid g3 cfg">{card_html}</div>

<div class="card dept" style="margin-top:20px" id="start">
<p class="eyebrow" style="margin-bottom:4px">2 · Replay</p>
<h3>Replay the saved {e(brand)} scan</h3>
<p class="small">This uses saved results from {e(when)}, so it needs no sign-in and no API keys. A live scan runs from the command line.</p>
<div class="actions">
<button type="button" class="btn primary" id="replay" aria-controls="done" aria-expanded="false">Replay {e(brand)} scan</button>
<a class="btn secondary" href="{href}">Open existing report</a>
</div>
</div>

<div class="card good" style="margin-top:14px" id="done" hidden role="status">
<p class="eyebrow" style="margin-bottom:4px;color:var(--good)">3 · Results</p>
<h3 tabindex="-1">Scan complete</h3>
<p class="small">Run date: {e(when)} · {n_search + n_memory} answers: {n_search} with web search{memory_part}.</p>
<div class="actions"><a class="btn primary" href="{href}#summary">Open report</a></div>
</div>
</section>
</main>
<footer>Code, data and method: <a href="https://github.com/princeede/ai-visibility-scan" style="color:var(--dept)">github.com/princeede/ai-visibility-scan</a></footer>
<script>
document.getElementById('replay').addEventListener('click', function () {{
  var done = document.getElementById('done');
  done.hidden = false;
  this.setAttribute('aria-expanded', 'true');
  done.querySelector('h3').focus();
}});
</script></body></html>"""


def main() -> None:
    ap = argparse.ArgumentParser(description="Write the client report as one self-contained HTML file.")
    ap.add_argument("brand")
    ap.add_argument("--search", required=True, help="run file with web search on")
    ap.add_argument("--memory", help="run file from memory (no web search)")
    ap.add_argument("--example-search", help="run with the worked-example question, web search on")
    ap.add_argument("--example-memory", help="run with the worked-example question, from memory")
    ap.add_argument("--out", default=None)
    ap.add_argument("--landing", default=str(ROOT / "index.html"),
                    help="where to write the reviewer's entry page (default: index.html at the repo root); 'none' to skip")
    a = ap.parse_args()
    load = lambda p: json.load(open(p)) if p else None
    search, memory = load(a.search), load(a.memory)
    page = build(a.brand, search, memory, load(a.example_search), load(a.example_memory))
    out = Path(a.out or ROOT / "report" / f"{a.brand}-report.html")
    out.parent.mkdir(exist_ok=True)
    out.write_text(page)
    print(f"Wrote {out} ({len(page) // 1024} KB)")
    if a.landing != "none":
        landing = Path(a.landing)
        href = Path(os.path.relpath(out.resolve(), landing.resolve().parent)).as_posix()  # project-relative, works under any Pages path
        landing.write_text(build_landing(a.brand, search, memory, href))
        print(f"Wrote {landing} (links to {href})")


if __name__ == "__main__":
    main()
