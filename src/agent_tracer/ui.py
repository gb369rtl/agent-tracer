"""The viewer: every run in a folder of run files and spools, and each run's timeline, on localhost.

    agent-tracer ui [--runs DIR] [--host 127.0.0.1] [--port 8040]

    /                  the runs index: status, start, duration, model calls, tokens, cost and why each run ended
    /run/{trace id}    one run's timeline (the Chart Recorder page), updating while the run is written
    /api/runs          the index as JSON; ?status=stopped&q=search narrows it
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
from .timeline import WEB, page

INDEX = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light">
<title>Runs · agent-tracer</title>
<link rel="icon" href="data:,">
<link rel="stylesheet" href="static/fonts.css">
<link rel="stylesheet" href="static/tokens.css">
<link rel="stylesheet" href="static/runs.css">
</head>
<body>
<header class="runline" aria-label="viewer">
  <span><b>agent-tracer</b> · runs in <code class="num where">{where}</code></span>
  <span class="viewer-note">this viewer reads run files and calls no model</span>
</header>
<p class="verdict" role="status" aria-live="polite"></p>
<nav class="filters" aria-label="filter runs">
  <div class="statuses" role="group" aria-label="status"></div>
  <label class="search"><span>search</span> <input id="q" type="search" placeholder="agent, run id, model, reason" autocomplete="off" spellcheck="false"></label>
</nav>
<main class="sheet">
  <table class="runs">
    <caption class="sr">Runs, newest first. Each run id opens its timeline.</caption>
    <thead><tr>
      <th class="l" scope="col">status</th><th class="l" scope="col">run</th><th class="l" scope="col">agent</th><th class="l model" scope="col">model</th>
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
<script>window.INDEX = {data}; window.STATUSES = {statuses};</script>
<script src="static/runs.js"></script>
</body>
</html>
"""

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

    def __init__(self, runs: str | Path, interval: float = 0.5, stale_after: float = STALE_AFTER):
        self.folder = Folder(runs)
        self.interval, self.stale_after = interval, stale_after
        self._last = 0.0
        self._lock = threading.Lock()

    def refresh(self) -> None:
        with self._lock:
            if time.monotonic() - self._last < self.interval:
                return
            self.folder.refresh()
            self._last = time.monotonic()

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


def create_app(runs: str | Path, *, interval: float = 0.5, stale_after: float = STALE_AFTER):
    from fastapi import FastAPI, HTTPException, Query
    from fastapi.responses import HTMLResponse, JSONResponse, Response
    from fastapi.staticfiles import StaticFiles

    viewer = Viewer(runs, interval, stale_after)
    api = FastAPI(title="agent-tracer viewer", version=__version__, docs_url=None, redoc_url=None)
    api.state.viewer = viewer
    api.mount("/static", StaticFiles(directory=WEB), name="static")

    @api.get("/", response_class=HTMLResponse)
    def index() -> str:
        data = json.dumps(viewer.index()).replace("</", "<\\/")
        return INDEX.format(where=html.escape(str(viewer.folder.path)), data=data, statuses=json.dumps(STATUSES))

    @api.get("/api/runs")
    def runs_json(status: str | None = Query(None, description=f"one of {', '.join(STATUSES)}"),
                  q: str | None = Query(None, description="words that must all appear in the run id, agent, model or reason")):
        if status and status not in STATUSES:
            raise HTTPException(400, f"status is one of {', '.join(STATUSES)}")
        return viewer.index(status, q)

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
