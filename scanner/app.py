"""The reviewer-facing app: start a scan, watch it run, step through the findings.

One static HTML file (index.html at the repo root, served by GitHub Pages). It replays a saved
run, so it needs no keys. Everything it shows comes from the brand file and the run files, as
per-question, per-assistant counts; the page adds them up for the assistants and mode the
reviewer picks, so the numbers stay honest when they toggle an assistant off.

Built by `uv run brand-report ...` alongside the full report, which the app links to as the evidence.
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict

import yaml

from .models import BRANDS_DIR
from .report import MODEL_SHORT, best_sentence, classify, domain_share, long_date


def _per_question(run: dict, names: list[str]) -> dict[str, dict]:
    """Counts per question, per assistant: answers, mentions, top picks, claims right and wrong, rivals named."""
    own = {n.lower() for n in names}
    out: dict[str, dict] = {}
    for r in run["results"]:
        j = r["judgement"]
        if not j:
            continue
        q = r["question"]
        item = out.setdefault(q["q"], {"q": q["q"], "stage": q["stage"], "control": bool(q.get("control")),
                                       "named": any(n in q["q"].lower() for n in own), "m": {}})
        c = item["m"].setdefault(MODEL_SHORT(r["model"]), {"n": 0, "mentioned": 0, "pick": 0, "ok": 0, "bad": 0, "rivals": {}})
        verdicts = Counter(cl["verdict"] for cl in j["claims"])
        c["n"] += 1
        c["mentioned"] += int(j["brand_mentioned"])
        c["pick"] += int((j.get("top_pick") or "").strip().lower() in own)
        c["ok"] += verdicts["accurate"]
        c["bad"] += verdicts["wrong"]
        for rival in {x.strip() for x in j["competitors"] if x.strip() and x.strip().lower() not in own}:
            c["rivals"][rival] = c["rivals"].get(rival, 0) + 1
    return out


def _wrong_by_cause(run: dict, causes: list[dict]) -> dict[str, dict[str, int]]:
    out: dict[str, Counter] = defaultdict(Counter)
    for r in run["results"]:
        if r["judgement"]:
            for cl in r["judgement"]["claims"]:
                if cl["verdict"] == "wrong":
                    out[MODEL_SHORT(r["model"])][classify(cl["claim"], causes)["id"]] += 1
    return {m: dict(c) for m, c in out.items()}


def _example(cfg: dict, ex_memory: dict | None, ex_search: dict | None, cfg_brand: str = "") -> dict | None:
    if not cfg or not (ex_memory or ex_search):
        return None
    q, rx = cfg["question"], re.compile(cfg["correct_pattern"], re.I)

    def by_model(run: dict | None) -> list[dict]:
        if not run:
            return []
        rows: dict[str, list] = defaultdict(list)
        for r in run["results"]:
            if r["question"]["q"] == q and r["answer"]:
                rows[MODEL_SHORT(r["model"])].append(r)
        key = max(re.findall(r"[a-z]+", q.lower()), key=len)  # the question's key word, e.g. "cheapest"
        brand = cfg_brand.lower()

        def answer_sentence(answer: str) -> str | None:
            """The sentence that states an answer: it uses the key word, names the brand and says what it 'is'."""
            parts = [p.strip(" -*#|") for p in re.split(r"(?<=[.!?])\s+|\n+", answer.replace("**", ""))]
            for p in parts:
                low = p.lower()
                if key in low and brand in low and re.search(r"\b(is|are)\b", low) and "?" not in p:
                    return p if len(p) <= 200 else p[:197] + "…"
            return None

        out = []
        for m, rs in rows.items():
            said = next((x for x in (answer_sentence(r["answer"]) for r in rs) if x), None) or best_sentence(rs[0]["answer"], q)
            out.append({"model": m, "said": said, "ok": sum(bool(rx.search(r["answer"])) for r in rs), "runs": len(rs)})
        return out

    return {"question": q, "right": cfg["right_answer"], "memory": by_model(ex_memory), "search": by_model(ex_search)}


def app_data(slug: str, search: dict, memory: dict | None, ex_search: dict | None, ex_memory: dict | None,
             report_href: str) -> dict:
    cfg = yaml.safe_load((BRANDS_DIR / f"{slug}.yaml").read_text())
    names = [cfg["brand"], *cfg.get("aliases", [])]
    causes = cfg["causes"]
    runs = {"search": search, **({"memory": memory} if memory else {})}
    pq = {mode: _per_question(run, names) for mode, run in runs.items()}
    questions = []
    for q, item in pq["search"].items():
        questions.append({k: item[k] for k in ("q", "stage", "control", "named")}
                         | {"m": {mode: pq[mode].get(q, {}).get("m", {}) for mode in runs}})
    retired = next((c["match"] for c in causes if c["id"] == "retired_name"), None)
    own = cfg.get("domains", [])
    return {
        "brand": cfg["brand"], "market": cfg.get("market", ""), "domain": own[0] if own else "",
        "date": long_date(search["created_at"]), "repeats": search.get("repeats", 3),
        "assistants": sorted({MODEL_SHORT(r["model"]) for r in search["results"]}),
        "modes": list(runs), "answers": {mode: len(run["results"]) for mode, run in runs.items()},
        "questions": questions,
        "causes": [{"id": c["id"], "label": c["label"], "fix": c["fix"]} for c in causes],
        "wrongByCause": {mode: _wrong_by_cause(run, causes) for mode, run in runs.items()},
        "fixes": cfg.get("fixes", []),
        "siteFindings": cfg.get("site_findings", []),
        "gapBelow": cfg.get("visibility_gap_below_pct", 50),
        "oldNameSources": [list(x) for x in domain_share(search, retired, own, top=3) if x[0] not in own] if retired else [],
        "example": _example(cfg.get("report_example"), ex_memory, ex_search, cfg["brand"]),
        "reportHref": report_href,
    }


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>__BRAND__ · AI Visibility Scan</title>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Space+Grotesk:wght@500;700&family=Inter:wght@400;500;600&display=swap">
<style>
:root{--paper:#FBF6EE;--ink:#1F1B16;--muted:#6A6258;--chip:#F2EADD;--line:#E8DFD0;--tomato:#D9481E;--tomato-ink:#B83A14;--green:#1F7A55;--night:#1F1B16;--night2:#2C2620;--sand:#B9AFA2}
*{box-sizing:border-box}html,body{margin:0;height:100%}
body{background:var(--paper);color:var(--ink);font:16px/1.5 Inter,Arial,sans-serif}
h1,h2,.display{font-family:'Space Grotesk',Arial,sans-serif;letter-spacing:-.02em}
button,select,input{font:inherit}
.screen{display:none;min-height:100vh;flex-direction:column;padding:28px clamp(20px,5vw,64px)}
.screen.on{display:flex;animation:enter .5s cubic-bezier(.2,.8,.2,1) both}
@keyframes enter{from{opacity:0;transform:translateY(14px)}to{opacity:1;transform:none}}
.top{display:flex;justify-content:space-between;align-items:center;gap:16px;font-size:14px;color:var(--muted)}
.logo{font-family:'Space Grotesk',Arial,sans-serif;font-weight:700;font-size:18px;color:var(--ink)}
.center{flex:1;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:28px;text-align:center;padding:24px 0}
.hero{margin:0;font-size:clamp(40px,6.4vw,76px);line-height:1.02;max-width:980px}
.field{display:flex;align-items:center;gap:8px;background:#fff;border:2px solid var(--ink);border-radius:999px;padding:8px 8px 8px 26px;width:min(660px,100%)}
.field label{flex:1;text-align:left;font-size:12px;color:var(--muted);font-weight:600}
.field input{display:block;width:100%;border:0;background:transparent;font-weight:600;font-size:22px;color:var(--ink);outline:none;padding:2px 0}
.btn{border:0;border-radius:999px;cursor:pointer;font-weight:700;text-decoration:none;display:inline-flex;align-items:center;justify-content:center;gap:8px}
.btn.go{height:58px;padding:0 30px;background:var(--tomato);color:#fff;font-family:'Space Grotesk',Arial,sans-serif;font-size:18px}
.btn.go:hover{background:#C23E17}
.btn.ghost{height:48px;padding:0 22px;background:transparent;border:2px solid var(--ink);color:var(--ink)}
.btn.light{height:52px;padding:0 26px;background:var(--paper);color:var(--ink);font-family:'Space Grotesk',Arial,sans-serif;font-size:16px}
.btn:focus-visible,.pill:focus-visible,select:focus-visible{outline:3px solid #6B4EE6;outline-offset:2px}
.opts{display:flex;align-items:center;gap:8px;flex-wrap:wrap;justify-content:center;max-width:920px}
.sel{display:flex;align-items:center;gap:6px;background:var(--chip);border-radius:999px;padding:0 6px 0 14px;height:40px;font-size:13px;color:var(--muted);font-weight:600}
.sel select{border:0;background:transparent;font-size:14px;font-weight:600;color:var(--ink);height:40px;cursor:pointer}
.pill{height:40px;padding:0 14px;border-radius:999px;font-size:14px;font-weight:600;cursor:pointer;background:var(--ink);color:var(--paper);border:1px solid var(--ink)}
.pill[aria-pressed=false]{background:transparent;color:var(--muted);border:1px dashed #C9BEAD}
.pill:disabled{cursor:not-allowed;opacity:.6}
.divider{width:1px;height:24px;background:#DCD2C2;margin:0 4px}
.steps{display:flex;gap:12px;font-size:14px;font-weight:600;color:var(--muted);flex-wrap:wrap;justify-content:center}
.steps .arrow{color:#C9BEAD}
.note{margin:0;text-align:center;font-size:13px;color:var(--muted)}
.err{color:var(--tomato-ink);font-size:13px;font-weight:600;min-height:20px;margin:0}
#s-scan{background:var(--night);color:var(--paper)}
#s-scan .top{color:var(--sand)}#s-scan .logo{color:var(--paper)}
.ticker{position:relative;height:90px;width:100%;font-size:clamp(34px,5vw,60px);font-weight:700}
.ticker span{position:absolute;left:0;right:0;opacity:0}
.ticker span.on{animation:tick var(--d,1.6s) ease both}
@keyframes tick{0%{opacity:0;transform:translateY(14px)}15%,80%{opacity:1;transform:none}100%{opacity:0;transform:translateY(-14px)}}
.ticker span.last.on{animation:last .5s ease both}
@keyframes last{from{opacity:0;transform:translateY(14px)}to{opacity:1;transform:none}}
.bubbles{display:flex;justify-content:center;gap:16px;flex-wrap:wrap}
.bubble{max-width:300px;background:var(--night2);border-radius:20px 20px 20px 6px;padding:16px 18px;font-size:15px;line-height:1.45;text-align:left;opacity:0;transform:scale(.94) translateY(10px);transition:opacity .45s,transform .45s}
.bubble.on{opacity:1;transform:none}
.bubble .who{font-size:12px;margin-top:8px;font-weight:600}
.bad{color:#FFB59A}.good{color:#8FE3B8}
.track{height:4px;background:#3A332B;border-radius:999px;overflow:hidden}
.track i{display:block;height:4px;background:var(--tomato);transform-origin:left;transform:scaleX(0)}
.scanfoot{display:flex;justify-content:space-between;align-items:center;gap:16px;margin-top:14px;flex-wrap:wrap;font-size:13px;color:var(--sand)}
.card{flex:1;display:flex;align-items:center;gap:clamp(24px,5vw,56px);padding:24px 0}
.card .left{flex:1;display:flex;flex-direction:column;gap:16px;min-width:0}
.kicker{font-size:14px;font-weight:600;letter-spacing:.08em;text-transform:uppercase;margin:0}
.big{font-family:'Space Grotesk',Arial,sans-serif;font-size:clamp(84px,12vw,148px);line-height:.95;font-weight:700;letter-spacing:-.04em;margin:0}
.line{margin:0;font-family:'Space Grotesk',Arial,sans-serif;font-size:clamp(24px,2.8vw,34px);line-height:1.15;font-weight:700;max-width:640px}
.points{width:min(440px,100%);display:flex;flex-direction:column;gap:12px}
.point{background:#fff;border:1px solid var(--line);border-radius:16px;padding:16px 18px;font-size:15px;line-height:1.45;opacity:0;animation:enter .45s ease both}
.point small{display:block;font-size:12px;color:var(--muted);margin-top:6px;font-weight:600}
.cardwrap{flex:1;display:flex}
.cardwrap.swap{animation:swap .4s cubic-bezier(.2,.8,.2,1) both}
@keyframes swap{from{opacity:0;transform:translateX(28px)}to{opacity:1;transform:none}}
.nav{display:flex;justify-content:space-between;align-items:center;gap:12px}
.dots{display:flex;gap:8px}.dots button{width:10px;height:10px;border-radius:999px;border:0;background:#D9CFBF;padding:0;cursor:pointer;transition:width .25s,background .25s}
.dots button[aria-current=true]{width:28px;background:var(--ink)}
.modes{display:flex;background:var(--chip);border-radius:999px;padding:4px}
.modes button{border:0;background:transparent;border-radius:999px;padding:8px 14px;font-size:13px;font-weight:600;color:var(--muted);cursor:pointer}
.modes button[aria-pressed=true]{background:var(--ink);color:var(--paper)}
.ctas{display:flex;gap:12px;flex-wrap:wrap;margin-top:8px}
.btn.dark{height:52px;padding:0 24px;background:var(--ink);color:var(--paper)}
@media (max-width:760px){.divider{display:none}.card{flex-direction:column;align-items:stretch}.field{padding-left:18px}.btn.go{padding:0 22px}.top span:last-child{display:none}}
@media (prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}.point{opacity:1}}
</style></head><body>

<section class="screen on" id="s-start" aria-labelledby="h-start">
  <div class="top"><span class="logo">AI Visibility Scan</span><span>A DEPT® prototype</span></div>
  <div class="center">
    <h1 class="hero" id="h-start">What does AI tell shoppers about your brand?</h1>
    <form class="field" id="form" novalidate>
      <label>Brand website<input id="site" autocomplete="off" spellcheck="false"></label>
      <button class="btn go" type="submit">Scan</button>
    </form>
    <div class="opts" id="opts"></div>
    <p class="err" id="err" role="alert"></p>
    <div class="steps"><span>1 Ask the assistants</span><span class="arrow">→</span><span>2 Check every fact</span><span class="arrow">→</span><span>3 Get the fix plan</span></div>
  </div>
  <p class="note" id="startnote"></p>
</section>

<section class="screen" id="s-scan" aria-labelledby="h-scan">
  <div class="top"><span class="logo">AI Visibility Scan</span><span id="scanwhere"></span></div>
  <div class="center">
    <h2 class="ticker" id="h-scan" aria-live="polite"></h2>
    <div class="bubbles" id="bubbles"></div>
  </div>
  <div>
    <div class="track"><i id="bar"></i></div>
    <div class="scanfoot"><span id="scanmeta"></span><button class="btn light" id="skip" type="button">Skip to results →</button></div>
  </div>
</section>

<section class="screen" id="s-insights" aria-labelledby="h-ins">
  <div class="top"><span class="logo">AI Visibility Scan</span>
    <div class="modes" role="group" aria-label="Answer mode" id="modes"></div></div>
  <h2 id="h-ins" class="sr" style="position:absolute;left:-9999px">Findings</h2>
  <div class="cardwrap" id="cardwrap" aria-live="polite"></div>
  <div class="nav">
    <button class="btn ghost" id="back" type="button">← Back</button>
    <div class="dots" id="dots" role="tablist" aria-label="Findings"></div>
    <button class="btn go" id="next" type="button" style="height:48px;font-size:15px">Next →</button>
  </div>
</section>

<script>
const D = __DATA__;
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const reduce = matchMedia('(prefers-reduced-motion: reduce)').matches;
const MODE_LABEL = {search: 'With web search', memory: 'From memory'};
const S = {on: Object.fromEntries(D.assistants.map((a) => [a, true])), mode: D.modes[0], card: 0};

// ---------- start ----------
$('site').value = D.domain;
function renderOpts() {
  const pills = D.assistants.map((a) => `<button type="button" class="pill" data-a="${esc(a)}" aria-pressed="${S.on[a]}">${S.on[a] ? '✓' : '+'} ${esc(a)}</button>`).join('')
    + `<button type="button" class="pill" aria-pressed="false" disabled title="Needs a live scan">+ Perplexity</button>`;
  $('opts').innerHTML =
    `<label class="sel">Market <select aria-label="Market"><option>${esc(D.market)}</option><option disabled>More soon</option></select></label>`
    + `<label class="sel">Questions <select aria-label="Question set"><option>${D.questions.length} shopper questions</option></select></label>`
    + `<span class="divider" aria-hidden="true"></span>` + pills;
  $('opts').querySelectorAll('.pill[data-a]').forEach((b) => b.onclick = () => { S.on[b.dataset.a] = !S.on[b.dataset.a]; $('err').textContent = ''; renderOpts(); });
  const n = picked().length;
  $('startnote').textContent = `${n} assistant${n === 1 ? '' : 's'} · ${D.modes.map((m) => MODE_LABEL[m].toLowerCase()).join(' and ')} · this demo replays the saved ${D.brand} scan from ${D.date}`;
}
const picked = () => D.assistants.filter((a) => S.on[a]);
$('form').onsubmit = (e) => {
  e.preventDefault();
  const site = $('site').value.trim().toLowerCase().replace(/^https?:\/\//, '').replace(/^www\./, '').replace(/\/.*$/, '');
  if (!picked().length) { $('err').textContent = 'Pick at least one assistant.'; return; }
  if (site !== D.domain) { $('err').textContent = `This demo has a saved scan for ${D.domain} only. A new brand needs a brand file and a live scan.`; return; }
  startScan();
};
$('site').oninput = () => { $('err').textContent = ''; };

// ---------- scan ----------
let timers = [];
function show(id) { document.querySelectorAll('.screen').forEach((s) => s.classList.toggle('on', s.id === id)); window.scrollTo(0, 0); }
function startScan() {
  show('s-scan');
  timers.forEach(clearTimeout); timers = [];
  const as = picked();
  const total = D.modes.reduce((t, m) => t + D.questions.length * as.length * D.repeats, 0);
  $('scanwhere').textContent = `${D.domain} · ${D.market}`;
  $('scanmeta').textContent = `${D.questions.length} questions · ${as.join(', ')} · ${D.repeats} runs · ${D.modes.map((m) => MODE_LABEL[m].toLowerCase()).join(' and ')} · ${total} answers`;
  const lines = [...as.map((a) => `Asking ${a}…`), 'Checking every claim', `${total} answers checked`];
  $('h-scan').innerHTML = lines.map((l, i) => `<span class="${i === lines.length - 1 ? 'last' : ''}">${esc(l)}</span>`).join('');
  const ex = D.example ? D.example.memory.filter((x) => S.on[x.model]) : [];
  $('bubbles').innerHTML = ex.map((x) => `<div class="bubble">“${esc(x.said)}”<div class="who ${x.ok ? 'good' : 'bad'}">${esc(x.model)} · ${x.ok ? 'right' : 'wrong'}, from memory</div></div>`).join('');
  const step = reduce ? 0 : 1300, dur = step * (lines.length - 1);
  const bar = $('bar');
  bar.style.transition = 'none'; bar.style.transform = 'scaleX(0)';
  requestAnimationFrame(() => { bar.style.transition = `transform ${dur}ms linear`; bar.style.transform = 'scaleX(1)'; });
  [...$('h-scan').children].forEach((el, i) => timers.push(setTimeout(() => { el.style.setProperty('--d', (step / 1000 + .2) + 's'); el.classList.add('on'); }, i * step)));
  [...$('bubbles').children].forEach((el, i) => timers.push(setTimeout(() => el.classList.add('on'), step * (i + .6))));
  timers.push(setTimeout(() => goInsights(), dur + (reduce ? 0 : 1100)));
}
$('skip').onclick = () => { timers.forEach(clearTimeout); goInsights(); };

// ---------- numbers: add up the saved counts for the picked assistants and mode ----------
function cells(q, mode) { const m = q.m[mode] || {}; return picked().map((a) => m[a]).filter(Boolean); }
function sum(qs, mode, f) { return qs.reduce((t, q) => t + cells(q, mode).reduce((u, c) => u + f(c), 0), 0); }
const pct = (a, b) => b ? Math.round(100 * a / b) : null;
function stage(st) { return D.questions.filter((q) => q.stage === st); }
function numbers(mode) {
  const find = stage('find').filter((q) => !q.named);
  const comp = stage('compare');
  const acc = (st) => { const qs = stage(st).filter((q) => !q.control); const ok = sum(qs, mode, (c) => c.ok), bad = sum(qs, mode, (c) => c.bad); return pct(ok, ok + bad); };
  const own = sum(comp, mode, (c) => c.mentioned), rivals = sum(comp, mode, (c) => Object.values(c.rivals).reduce((x, y) => x + y, 0));
  const rivalCount = {};
  comp.forEach((q) => cells(q, mode).forEach((c) => Object.entries(c.rivals).forEach(([k, v]) => rivalCount[k] = (rivalCount[k] || 0) + v)));
  const ratio = (q) => { const n = cells(q, mode).reduce((t, c) => t + c.n, 0); return [cells(q, mode).reduce((t, c) => t + c.mentioned, 0), n]; };
  const open = D.questions.filter((q) => !q.named && !q.control);
  const gaps = open.map((q) => [q, ...ratio(q)]).filter(([, m, n]) => n && 100 * m / n < D.gapBelow).sort((a, b) => a[1] / a[2] - b[1] / b[2]);
  const best = find.filter((q) => !q.control).map((q) => [q, ...ratio(q)]).sort((a, b) => b[1] / b[2] - a[1] / a[2])[0];
  const causes = {};
  picked().forEach((a) => Object.entries((D.wrongByCause[mode] || {})[a] || {}).forEach(([k, v]) => causes[k] = (causes[k] || 0) + v));
  return {
    find: pct(sum(find, mode, (c) => c.mentioned), sum(find, mode, (c) => c.n)),
    compare: pct(own, own + rivals), pick: [sum(comp, mode, (c) => c.pick), sum(comp, mode, (c) => c.n)],
    rivals: Object.entries(rivalCount).sort((a, b) => b[1] - a[1]).slice(0, 2).map(([k]) => k),
    choose: acc('choose'), after: acc('after_sale'), gaps, best, causes,
  };
}

// ---------- insight cards ----------
function oneIn(acc) { const wrong = 100 - acc; return wrong >= 20 ? `1 in ${Math.round(100 / wrong)}` : `${acc}%`; }
function cards() {
  const N = numbers(S.mode), other = D.modes.find((m) => m !== S.mode), O = other ? numbers(other) : null;
  const where = S.mode === 'search' ? 'even when AI searches the web' : 'when AI answers from memory';
  const label = Object.fromEntries(D.causes.map((c) => [c.id, c.label]));
  const top = Object.entries(N.causes).filter(([k]) => k !== 'other').sort((a, b) => b[1] - a[1]).slice(0, 3);
  const exWrong = D.example ? D.example.memory.find((x) => !x.ok && S.on[x.model]) : null;
  const warranty = D.siteFindings.find((f) => /warrant/i.test(f.text));
  const fixCount = (fid) => fid === 'content' ? N.gaps.length : D.causes.filter((c) => c.fix === fid).reduce((t, c) => t + (N.causes[c.id] || 0), 0);
  const gapPts = N.gaps.slice(0, 2).map(([q, m, n]) => ({t: `Missing on “${q.q}”`, s: `Named in ${m} of ${n} answers`}));
  return [
    {k: '1 · Find', big: `${N.find}%`, line: `of answers name ${D.brand} when the shopper didn’t name a brand.`, tone: 'ink',
     pts: [...(N.best ? [{t: `Named in ${N.best[1]} of ${N.best[2]} answers to “${N.best[0].q}”`, s: picked().join(', ')}] : []), ...gapPts]},
    {k: '2 · Compare', big: `${N.compare}%`, line: `of brand mentions go to ${D.brand} when shoppers compare.`, tone: 'ink',
     pts: [{t: `Named most alongside: ${N.rivals.join(' and ') || 'no rivals'}`, s: 'Rivals in comparison answers'},
           {t: `Picked outright in ${N.pick[0]} of ${N.pick[1]} comparison answers`, s: 'AI rarely chooses for the shopper'}]},
    {k: '3 · Choose', big: oneIn(N.choose), line: N.choose <= 80 ? `price and model facts are wrong, ${where}.` : `of price and model facts are right, ${where}.`, tone: N.choose < 70 ? 'bad' : 'ink',
     pts: [...(top.length ? [{t: top.map(([k, v]) => `${v} × ${label[k].toLowerCase()}`).join(' · '), s: `Wrong claims, ${MODE_LABEL[S.mode].toLowerCase()}`}] : []),
           ...(exWrong ? [{t: `“${exWrong.said}”`, s: `${exWrong.model}, from memory · right answer: ${D.example.right}`}] : []),
           ...(D.oldNameSources.length && S.mode === 'search' ? [{t: `Answers naming old models often cite ${D.oldNameSources.map((x) => x[0]).join(', ')}`, s: 'Cited sites: evidence to investigate, not proof of cause'}] : [])]},
    {k: '4 · After-sale', big: `${N.after}%`, line: `of warranty and service facts are right, ${where}.`, tone: N.after >= 85 ? 'good' : 'ink',
     pts: [...(O ? [{t: `${MODE_LABEL[other]}: ${O.after}%`, s: 'Same questions, other mode'}] : []), ...(warranty ? [{t: warranty.text, s: `Found on ${D.domain}`}] : [])]},
    {k: 'The fix plan', big: `${D.fixes.length}`, line: 'fixes, each with the DEPT® team that would make it.', tone: 'ink',
     pts: D.fixes.map((f) => ({t: f.title, s: `${f.teams} · ${fixCount(f.id)} findings`})), final: true},
  ];
}
function renderCard(swap) {
  const all = cards(), c = all[S.card];
  const color = {ink: ['var(--ink)', 'var(--muted)'], bad: ['var(--tomato)', 'var(--tomato-ink)'], good: ['var(--green)', 'var(--green)']}[c.tone];
  const ctas = c.final ? `<div class="ctas"><a class="btn dark" href="${esc(D.reportHref)}#fix">See the evidence</a><button class="btn ghost" type="button" id="again">Scan again</button></div>` : '';
  $('cardwrap').innerHTML = `<div class="card"><div class="left"><p class="kicker" style="color:${color[1]}">${esc(c.k)}</p><p class="big" style="color:${color[0]}">${esc(c.big)}</p><p class="line">${esc(c.line)}</p>${ctas}</div>`
    + `<div class="points">${c.pts.map((p, i) => `<div class="point" style="animation-delay:${120 + i * 90}ms">${esc(p.t)}<small>${esc(p.s)}</small></div>`).join('')}</div></div>`;
  if (swap && !reduce) { $('cardwrap').classList.remove('swap'); void $('cardwrap').offsetWidth; $('cardwrap').classList.add('swap'); }
  $('dots').innerHTML = all.map((x, i) => `<button type="button" role="tab" aria-label="${esc(x.k)}" aria-current="${i === S.card}"></button>`).join('');
  $('dots').querySelectorAll('button').forEach((b, i) => b.onclick = () => { S.card = i; renderCard(true); });
  $('back').disabled = S.card === 0; $('back').style.visibility = S.card === 0 ? 'hidden' : 'visible';
  $('next').style.visibility = c.final ? 'hidden' : 'visible';
  const again = $('again'); if (again) again.onclick = () => { S.card = 0; show('s-start'); $('site').focus(); };
  $('modes').innerHTML = D.modes.map((m) => `<button type="button" aria-pressed="${m === S.mode}" data-m="${m}">${MODE_LABEL[m]}</button>`).join('');
  $('modes').querySelectorAll('button').forEach((b) => b.onclick = () => { S.mode = b.dataset.m; renderCard(false); });
}
function goInsights() { S.card = 0; show('s-insights'); renderCard(false); $('next').focus({preventScroll: true}); }
$('next').onclick = () => { S.card = Math.min(S.card + 1, cards().length - 1); renderCard(true); };
$('back').onclick = () => { S.card = Math.max(S.card - 1, 0); renderCard(true); };
document.addEventListener('keydown', (e) => {
  if (!$('s-insights').classList.contains('on') || /INPUT|SELECT|TEXTAREA/.test(e.target.tagName)) return;
  if (e.key === 'ArrowRight') $('next').click(); if (e.key === 'ArrowLeft' && S.card) $('back').click();
});
renderOpts();
</script></body></html>"""


def build_app(slug: str, search: dict, memory: dict | None, ex_search: dict | None, ex_memory: dict | None,
              report_href: str) -> str:
    data = app_data(slug, search, memory, ex_search, ex_memory, report_href)
    blob = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    return PAGE.replace("__BRAND__", data["brand"]).replace("__DATA__", blob)
