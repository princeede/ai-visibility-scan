"""Demo page. `uv run uvicorn scanner.web:app --reload`, then open http://127.0.0.1:8000"""

from __future__ import annotations

import asyncio
import json

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from .models import BRANDS_DIR, ROOT, RUNS_DIR, load_brand
from .scan import DEFAULT_REPEATS, estimate_cost, pick_providers, run_scan, save_run

load_dotenv()
app = FastAPI(title="Brand scanner")

# One scan at a time is plenty for a demo.
job: dict = {"running": False, "done": 0, "total": 0, "run_id": None, "error": None}
_tasks: set[asyncio.Task] = set()


@app.get("/")
def index() -> FileResponse:
    return FileResponse(ROOT / "static" / "index.html")


@app.get("/api/brands")
def brands() -> list[str]:
    return sorted(p.stem for p in BRANDS_DIR.glob("*.yaml"))


@app.get("/api/runs")
def runs() -> list[dict]:
    out = []
    for path in sorted(RUNS_DIR.glob("*.json"), reverse=True):
        run = json.loads(path.read_text())
        out.append({k: run[k] for k in ("id", "brand", "created_at", "mock")})
    return out


@app.get("/api/runs/{run_id}")
def run(run_id: str) -> dict:
    path = RUNS_DIR / f"{run_id}.json"
    if not path.is_file() or path.parent != RUNS_DIR:
        raise HTTPException(404, "run not found")
    return json.loads(path.read_text())


@app.get("/api/estimate")
def estimate(brand: str) -> dict:
    b = load_brand(brand)
    try:
        providers, judge = pick_providers(b, mock=False)
    except SystemExit as e:
        return {"ok": False, "message": str(e)}
    cost = estimate_cost(b, providers, judge.model, DEFAULT_REPEATS)
    return {"ok": True, "models": [p.label for p in providers], "repeats": DEFAULT_REPEATS, "cost_usd": cost}


class ScanRequest(BaseModel):
    brand: str
    mock: bool = False
    repeats: int = DEFAULT_REPEATS


@app.post("/api/scan")
async def start_scan(req: ScanRequest) -> dict:
    if job["running"]:
        raise HTTPException(409, "a scan is already running")
    b = load_brand(req.brand)
    try:
        providers, judge = pick_providers(b, req.mock)
    except SystemExit as e:
        raise HTTPException(400, str(e))
    job.update(running=True, done=0, total=len(b.questions) * len(providers) * req.repeats, run_id=None, error=None)

    async def go() -> None:
        try:
            results = await run_scan(b, providers, judge, lambda d, t: job.update(done=d, total=t), req.repeats)
            job["run_id"] = save_run(req.brand, b, results, judge.model, req.mock)["id"]
        except Exception as e:
            job["error"] = f"{type(e).__name__}: {e}"
        finally:
            job["running"] = False

    task = asyncio.create_task(go())
    _tasks.add(task)  # keep a reference so the task is not garbage-collected mid-scan
    task.add_done_callback(_tasks.discard)
    return job


@app.get("/api/scan")
def scan_status() -> dict:
    return job
