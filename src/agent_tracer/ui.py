"""The viewer: every run in a folder of run files and spools, and each run's timeline, on localhost.

    agent-tracer ui [--runs DIR] [--host 127.0.0.1] [--port 8040]

    /                  the runs index: status, start, duration, model calls, tokens, cost and why each run ended
    /costs             cost added up by customer, by user or by day, with run counts and tokens
    /run/{trace id}    one run's timeline (the Chart Recorder page), updating while the run is written
    /api/runs          the index as JSON; ?status=stopped&q=search narrows it
    /api/costs         the breakdown as JSON; ?by=customer|user|day|repo|branch, and ?status= and ?q= as for /api/runs
    /api/run/{trace}   one run's view as JSON
    /healthz           {"status": "ok", ...}

The folder is read again (only what was appended) at most twice a second, when
a page asks. The viewer calls no model and needs no key. There is no login:
keep it on localhost, or reach it through `ssh -L`.
"""

from __future__ import annotations

import html
import json
import os
import threading
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from . import __version__
from .runfiles import Folder
from .runview import STALE_AFTER, STATUSES, RunNotFound, summaries, view_of
from .spend import BY
from .sums import add_up
from .timeline import WEB, page

INDEX = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light">
<title>Runs · agent-tracer</title>
<link rel="icon" href="data:,">
<link rel="stylesheet" href="{static}fonts.css">
<link rel="stylesheet" href="{static}tokens.css">
<link rel="stylesheet" href="{static}runs.css">{head}
</head>
<body>
{band}<header class="runline" aria-label="viewer">
  <span>{home} · runs in <code class="num where">{where}</code></span>
  <nav class="pages" aria-label="pages">{about}<a href="{runs}" aria-current="page">runs</a><a href="{costs}">costs</a></nav>
  <span class="viewer-note">this viewer reads run files and calls no model</span>
</header>
<p class="verdict" role="status" aria-live="polite"></p>
<nav class="filters" aria-label="filter runs">
  <div class="statuses" role="group" aria-label="status"></div>
  <label class="search"><span>search</span> <input id="q" type="search" placeholder="agent, run id, model, reason, customer:acme" autocomplete="off" spellcheck="false"></label>
</nav>
<main class="sheet">
  <table class="runs">
    <caption class="sr">Runs, newest first. Each run id opens its timeline.</caption>
    <thead><tr>
      <th class="l" scope="col">status</th><th class="l" scope="col">run</th><th class="l" scope="col">agent</th><th class="l" scope="col">for</th><th class="l model" scope="col">model</th>
      <th class="l" scope="col">started</th><th scope="col">took</th><th scope="col">calls</th><th scope="col">in</th><th scope="col">out</th>
      <th scope="col">$ / limit</th><th class="l" scope="col">end</th>
    </tr></thead>
    <tbody></tbody>
  </table>
  <section class="empty" hidden></section>
</main>
<footer class="foot">
  <span class="source num"></span>
  <span class="keys"><kbd>/</kbd> search <kbd>J</kbd><kbd>K</kbd> move <kbd>Enter</kbd> open <kbd>1</kbd>–<kbd>6</kbd> status</span>
</footer>
<script>window.INDEX = {data}; window.STATUSES = {statuses};{replay}</script>
<script src="{static}runs.js"></script>
</body>
</html>
"""

COSTS = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light">
<title>Costs · agent-tracer</title>
<link rel="icon" href="data:,">
<link rel="stylesheet" href="{static}fonts.css">
<link rel="stylesheet" href="{static}tokens.css">
<link rel="stylesheet" href="{static}runs.css">{head}
</head>
<body>
{band}<header class="runline" aria-label="viewer">
  <span>{home} · costs of the runs in <code class="num where">{where}</code></span>
  <nav class="pages" aria-label="pages">{about}<a href="{runs}">runs</a><a href="{costs}" aria-current="page">costs</a></nav>
  <span class="viewer-note">this viewer reads run files and calls no model</span>
</header>
<p class="verdict" role="status" aria-live="polite"></p>
<nav class="filters" aria-label="group and filter">
  <div class="by statuses" role="group" aria-label="add up by"></div>
  <div class="statuses status-filter" role="group" aria-label="status"></div>
  <label class="search"><span>search</span> <input id="q" type="search" placeholder="customer:acme day:2026-11-26 words" autocomplete="off" spellcheck="false"></label>
</nav>
<main class="sheet">
  <table class="runs costs">
    <caption class="sr">Cost added up per group. Each name opens the runs index filtered to that group.</caption>
    <thead><tr>
      <th class="l c-key" scope="col">customer</th><th scope="col">runs</th><th scope="col">stopped</th><th scope="col">calls</th><th scope="col">in</th><th scope="col">out</th>
      <th scope="col">$</th><th class="l c-share" scope="col">share</th><th class="l c-others" scope="col">users</th>
    </tr></thead>
    <tbody></tbody>
    <tfoot></tfoot>
  </table>
  <section class="empty" hidden></section>
  <section class="limits" aria-label="shared limits" hidden></section>
  <section class="plan" aria-label="plan usage" hidden></section>
</main>
<footer class="foot">
  <span class="source num"></span>
  <span class="keys">days are UTC · <kbd>/</kbd> search <kbd>C</kbd><kbd>U</kbd><kbd>D</kbd><kbd>R</kbd><kbd>B</kbd> customer, user, day, repo, branch</span>
</footer>
<script>window.COSTS = {data}; window.STATUSES = {statuses};{replay}</script>
<script src="{static}costs.js"></script>
</body>
</html>
"""

# What the viewer fills in around the two pages. A static replay (agent_tracer.replay) fills them otherwise:
# links to .html files, a band saying the runs are recorded, and window.REPLAY for the scripts.
SERVED_PAGE = {"static": "static/", "runs": "./", "costs": "costs", "home": "<b>agent-tracer</b>", "about": "", "head": "", "band": "",
               "replay": ""}

NOT_FOUND = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>No such run · agent-tracer</title><link rel="icon" href="data:,">
<link rel="stylesheet" href="{static}fonts.css"><link rel="stylesheet" href="{static}tokens.css"><link rel="stylesheet" href="{static}runs.css">
</head><body>
<header class="runline"><a class="back" href="{index}">&larr; all runs</a></header>
<main class="sheet"><section class="empty"><h1>No run {run} in {where}</h1>
<p>It may have been removed, or its file replaced (running the demo again replaces its runs). The index lists every run there is now.</p>
<p><a href="{index}">Back to all runs</a></p></section></main>
</body></html>
"""


class Viewer:
    """The folder behind the pages, read again at most every `interval` seconds."""

    def __init__(self, runs: str | Path, interval: float = 0.5, stale_after: float = STALE_AFTER, budgets: str | Path | None = None):
        self.folder = Folder(runs)
        runs = Path(runs)
        self.budgets = Path(budgets) if budgets else Path(os.environ.get("AGENT_TRACER_BUDGETS") or (runs if runs.is_dir() else runs.parent) / "budgets.sqlite")
        self.interval, self.stale_after = interval, stale_after
        self._last = 0.0
        self._lock = threading.Lock()

    def refresh(self) -> None:
        with self._lock:
            if time.monotonic() - self._last < self.interval:
                return
            self.folder.refresh()
            self._last = time.monotonic()

    def costs(self, by: str = "customer", status: str | None = None, q: str | None = None) -> dict[str, Any]:
        """The runs that pass the filters, added up per customer, user or day."""
        from . import planuse, spend

        self.refresh()
        runs = summaries(self.folder, stale_after=self.stale_after)
        shown = [r for r in runs if (not status or r.status == status) and (not q or r.matches(q))]
        groups = spend.breakdown(shown, by)
        path = self.folder.path
        return {
            "version": self.folder.version, "now_ns": time.time_ns(), "where": str(path), "exists": path.exists(),
            "files": len(self.folder.files()), "spans": len(self.folder.spans), "by": by, "status": status or "", "q": q or "",
            "counts": {s: sum(r.status == s for r in runs) for s in STATUSES}, "total": len(runs), "shown": len(shown),
            "stand_in": sum(r.stand_in for r in shown), "cost": round(add_up(g.cost for g in groups), 8),
            "unknown_cost_runs": sum(g.unknown_cost_runs for g in groups), "days": sorted({r.day for r in shown}),
            "groups": spend.as_dicts(groups), "limits": self.limits(), "budgets": str(self.budgets),
            "plan": planuse.explain(shown, self.folder.traces()),
        }

    def limits(self) -> list[dict[str, Any]]:
        """The shared budgets' current day (or month): every ledger with a limit, and the one for everything."""
        from .shared import read_ledgers

        return current_limits(read_ledgers(self.budgets))

    def index(self, status: str | None = None, q: str | None = None) -> dict[str, Any]:
        self.refresh()
        runs = summaries(self.folder, stale_after=self.stale_after)
        counts = {s: sum(r.status == s for r in runs) for s in STATUSES}
        shown = [r for r in runs if (not status or r.status == status) and (not q or r.matches(q))]
        path = self.folder.path
        return {
            "version": self.folder.version, "now_ns": time.time_ns(), "where": str(path), "exists": path.exists(),
            "files": len(self.folder.files()), "spans": len(self.folder.spans), "unreadable": self.folder.bad_lines,
            "counts": counts, "total": len(runs), "stand_in": sum(r.stand_in for r in runs),
            "runs": [asdict(r) for r in reversed(shown)],  # newest first
        }


def current_limits(ledgers: list) -> list[dict[str, Any]]:
    """Of the shared budgets' ledgers, the newest day's (and month's) that have a limit, and the one for everything."""
    latest = {len(r.period): r.period for r in sorted(ledgers, key=lambda r: r.period)}  # the newest day, and the newest month
    return [{**asdict(r), "left": r.left} for r in ledgers if r.period in latest.values() and (r.limit_usd is not None or r.scope == "all")]


def create_app(runs: str | Path, *, interval: float = 0.5, stale_after: float = STALE_AFTER, budgets: str | Path | None = None):
    from fastapi import FastAPI, HTTPException, Query
    from fastapi.responses import HTMLResponse, JSONResponse, Response
    from fastapi.staticfiles import StaticFiles

    viewer = Viewer(runs, interval, stale_after, budgets)
    api = FastAPI(title="agent-tracer viewer", version=__version__, docs_url=None, redoc_url=None)
    api.state.viewer = viewer
    api.mount("/static", StaticFiles(directory=WEB), name="static")

    @api.get("/", response_class=HTMLResponse)
    def index() -> str:
        data = json.dumps(viewer.index()).replace("</", "<\\/")
        return INDEX.format(where=html.escape(str(viewer.folder.path)), data=data, statuses=json.dumps(STATUSES), **SERVED_PAGE)

    @api.get("/api/runs")
    def runs_json(status: str | None = Query(None, description=f"one of {', '.join(STATUSES)}"),
                  q: str | None = Query(None, description="words that must all appear in the run id, agent, model or reason")):
        if status and status not in STATUSES:
            raise HTTPException(400, f"status is one of {', '.join(STATUSES)}")
        return viewer.index(status, q)

    def _by(by: str) -> str:
        if by not in BY:
            raise HTTPException(400, f"by is one of {', '.join(BY)}")
        return by

    @api.get("/costs", response_class=HTMLResponse)
    def costs_page(by: str = Query("customer"), status: str | None = Query(None), q: str | None = Query(None)) -> str:
        by = by if by in BY else "customer"
        status = status if status in STATUSES else None
        data = json.dumps(viewer.costs(by, status, q)).replace("</", "<\\/")
        return COSTS.format(where=html.escape(str(viewer.folder.path)), data=data, statuses=json.dumps(STATUSES), **SERVED_PAGE)

    @api.get("/api/costs")
    def costs_json(by: str = Query("customer", description="customer, user, day (UTC), repo or branch"),
                   status: str | None = Query(None, description=f"one of {', '.join(STATUSES)}"),
                   q: str | None = Query(None, description="as for /api/runs; also customer:X user:X tag:X day:YYYY-MM-DD")):
        if status and status not in STATUSES:
            raise HTTPException(400, f"status is one of {', '.join(STATUSES)}")
        return viewer.costs(_by(by), status, q)

    def _view(trace_id: str):
        viewer.refresh()
        return view_of(viewer.folder, trace=trace_id.lower(), stale_after=viewer.stale_after)

    @api.get("/run/{trace_id}", response_class=HTMLResponse)
    def run_page(trace_id: str):
        try:
            view = _view(trace_id)
        except RunNotFound:
            return HTMLResponse(NOT_FOUND.format(static="../static/", index="../", run=html.escape(trace_id[:32]),
                                                 where=html.escape(str(viewer.folder.path))), status_code=404)
        served = {"api": f"../api/run/{view.trace_id}", "index": "../", "static": "../static/"}
        runfile = viewer.folder.file_of(view.trace_id) or viewer.folder.path
        return page(view, live=not view.finished, runfile=str(runfile), served=served)

    @api.get("/api/run/{trace_id}")
    def run_json(trace_id: str):
        try:
            return Response(_view(trace_id).to_json(), media_type="application/json")
        except RunNotFound:
            return JSONResponse({"error": f"no run {trace_id[:32]} in {viewer.folder.path}"}, status_code=404)

    @api.get("/healthz")
    def healthz():
        viewer.refresh()
        return {"status": "ok", "version": __version__, "runs_dir": str(viewer.folder.path), "exists": viewer.folder.path.exists(),
                "runs": len(viewer.folder.traces()), "files": len(viewer.folder.files()),
                "model": "none: the viewer reads run files and calls no model"}

    return api


def serve(runs: str | Path, host: str = "127.0.0.1", port: int = 8040, open_run: str | None = None) -> None:
    import uvicorn

    runs = Path(runs)
    url = f"http://{'127.0.0.1' if host in ('0.0.0.0', '::') else host}:{port}/"
    if open_run:
        try:
            folder = Folder(runs)
            folder.refresh()
            url += f"run/{view_of(folder, open_run).trace_id}"
        except RunNotFound as exc:
            print(f"agent-tracer: {exc}; opening the index instead")
    where = runs.resolve() if runs.exists() else f"{runs} (does not exist yet)"
    print(f"agent-tracer viewer on {url}  (runs in {where}; Ctrl+C to stop)", flush=True)
    if host not in ("127.0.0.1", "localhost", "::1"):
        print(f"listening on {host}: anyone who can reach port {port} can read every run. There is no login.", flush=True)
    uvicorn.run(create_app(runs), host=host, port=port, log_level=os.environ.get("AGENT_TRACER_LOG_LEVEL", "warning"))
