"""The timeline page: one run on a strip chart, with its ledger and a drawer for the selected step.

`write_page` makes a single self-contained HTML file (styles, script and data
inline; only the B612 fonts come from Google Fonts, with system fallbacks).
The viewer (agent_tracer.ui) serves the same page for every run in a folder,
with its own copy of the fonts, updating while a run is still being written.
`app` is the earlier one-run server, kept for code that uses it.
"""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any

from .runview import RunView, build

WEB = Path(__file__).with_name("web")

PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
{fonts}
<style>{css}</style>{head}
</head>
<body>
{band}<header class="runline" aria-label="run summary"></header>
<p class="verdict" role="status"></p>
<main class="desk">
  <section class="strip" aria-label="strip chart: steps on a time scale, with cumulative cost against the limit" tabindex="0">
    <div class="strip-inner">
      <div class="scale"><div class="corner">step</div><svg aria-hidden="true"></svg></div>
      <div class="body"><div class="names"></div><svg class="track" role="img" aria-label="model calls as filled bars, tool calls as outlined bars, cost as a line"></svg></div>
    </div>
  </section>
  <section class="ledger" aria-label="ledger">
    <table>
      <thead><tr><th>step</th><th class="l">kind</th><th class="l">model / tool</th><th>in</th><th>out</th><th>ms</th><th>$</th><th>Σ$</th></tr></thead>
      <tbody></tbody>
    </table>
  </section>
</main>
<section class="drawer" aria-label="selected step"></section>
<footer class="foot">
  <label>With a limit of $ <input id="limit" inputmode="decimal" placeholder="1.00" aria-describedby="would"></label> <output id="would"></output>
  <span>As a test case: <code id="case">{case}</code> <button id="copy" type="button">copy</button></span>
  <span class="keys"><kbd>W</kbd><kbd>S</kbd> zoom <kbd>A</kbd><kbd>D</kbd> pan <kbd>,</kbd><kbd>.</kbd> step <kbd>F</kbd> fit <kbd>Q</kbd> drawer</span>
</footer>
<script>window.RUN = {data}; window.LIVE = {live};{served}</script>
<script>{js}</script>
</body>
</html>
"""


GOOGLE_FONTS = ('<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>\n'
                '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=B612:wght@400;700&family=B612+Mono&display=swap">')


def page(view: RunView, *, live: bool = False, runfile: str = "run.jsonl", served: dict[str, Any] | None = None, head: str = "",
         band: str = "") -> str:
    """The timeline page. `served` is set by the viewer: {"api": url of this run's JSON, "index": url of the runs
    index, "static": url of the stylesheets and fonts}. Without it the page stands alone (fonts from Google Fonts,
    with system fallbacks). A static replay (agent_tracer.replay) adds `head` (its stylesheet), `band` (the line
    saying the run is recorded) and served["replay"]."""
    data = view.to_json().replace("</", "<\\/")  # the JSON cannot close the script element
    case = f"tg import-otel {runfile} --case {view.agent}-{(view.run_id or view.trace_id)[:8]} --cases cases/"
    fonts = f'<link rel="stylesheet" href="{html.escape(served["static"])}fonts.css">' if served else GOOGLE_FONTS
    extra = f" window.SERVED = {json.dumps(served)};".replace("</", "<\\/") if served else ""
    return PAGE.format(
        title=html.escape(f"{view.agent} · run {view.run_id or view.trace_id[:16]}"),
        fonts=fonts,
        css=(WEB / "tokens.css").read_text(encoding="utf-8") + (WEB / "recorder.css").read_text(encoding="utf-8"),
        js=(WEB / "recorder.js").read_text(encoding="utf-8"),
        data=data, live=json.dumps(live), case=html.escape(case), served=extra, head=head, band=band,
    )


def write_page(view: RunView, out: str | Path, runfile: str = "run.jsonl") -> Path:
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(page(view, runfile=runfile), encoding="utf-8")
    return out


def app(runfile: str | Path, run: str | None = None):
    from fastapi import FastAPI, Query
    from fastapi.responses import HTMLResponse, Response

    api = FastAPI(title="agent-tracer timeline")

    @api.get("/", response_class=HTMLResponse)
    def index(run_id: str | None = Query(None, alias="run")) -> str:
        return page(build(runfile, run_id or run), live=True, runfile=str(runfile))

    @api.get("/api/run")
    def current(run_id: str | None = Query(None, alias="run")) -> Response:
        return Response(build(runfile, run_id or run).to_json(), media_type="application/json")

    return api


def serve(runfile: str | Path, run: str | None = None, port: int = 8040) -> None:
    """The viewer (agent_tracer.ui) over this file or folder, opening at `run`."""
    from .ui import serve as viewer

    viewer(runfile, port=port, open_run=run)
