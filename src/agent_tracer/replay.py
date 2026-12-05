"""The replay: the viewer's pages as a static site, built from recorded runs, for GitHub Pages (no server, no key).

    agent-tracer replay                     build the site from replay/data into _site/
    agent-tracer replay --record-demo       regenerate replay/data/demo: the folder `agent-tracer demo` writes,
                                            recorded on a fixed clock, so running it again gives the same runs

replay/data/real/   runs against real models, as `agent-tracer demo --model provider:model` wrote them
replay/data/demo/   the offline demo's runs (stand-in model), gzipped, and its shared budgets as budgets.json

The pages are the viewer's own: the runs index and the costs page from ui.py's templates and scripts, and each
run on the timeline page, with their data embedded as the viewer embeds it. Where the viewer would ask the
server again (the costs page grouped another way, or filtered by status), the replay reads a static JSON file
written beside the pages; the costs page's free-text search needs the viewer and is switched off. Nothing is
read again, so nothing is live, and every page says so in a band at the top. Runs on real models come first,
under their own heading, and are marked as real; every run of the demo is marked as the stand-in model's.

The landing page (index.html) is live: the viewer itself, running in the visitor's browser. It holds the same
three pages as templates, and web/live.js mounts them over trace files the visitor opens (read by web/traces.js,
which computes what runview.py and spend.py compute), or over the recordings copied to sample/. Nothing is
uploaded. Every page carries a Content-Security-Policy that allows scripts, styles and fonts from the site only
(the replay pages' inline scripts by their hashes), and no request to any other site.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import html
import json
import random
import re
import shutil
import tempfile
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

from .runfiles import Folder
from .runview import STATUSES, RunSummary, RunView, summaries, view_of
from .spend import BY, as_dicts, breakdown
from .sums import add_up

REPO = "https://github.com/gb369rtl/agent-tracer"
QUICK_START = REPO + "#quick-start"
DATA = Path("replay/data")
MARKER = ".agent-tracer-replay"  # in a folder this module built, so a rebuild may empty it

# the demo's clock: it starts here and moves only when the stand-in model or a tool "takes" time
DEMO_CLOCK = datetime(2026, 11, 28, 9, 0, tzinfo=UTC)
ID_SEED = 20261128  # trace and span ids
INSTANCE_ID = "00000000-0000-4000-8000-000000000000"  # the SDK's service.instance.id is random per process

NAMES = {"claude-opus-5-5": "Claude Opus 5.5", "claude-sonnet-5-5": "Claude Sonnet 5.5", "claude-haiku-5-5": "Claude Haiku 5.5",
         "claude-opus-5": "Claude Opus 5", "gemini-3-flash-preview": "Gemini 3 Flash preview"}

# real runs whose cost was priced a second time, by a separate proxy with its own copy of the prices (RESULTS.md section 4)
CHECKED = {"29bb391d04894740", "ad11c33a2c074206"}
RESULTS = REPO + "/blob/main/RESULTS.md"

# what each of the demo's notable runs shows, for the landing page; its figures come from the run itself
DEMO_NOTES = {
    "loop": "The agent kept getting the same search result: the guard blocked the call once, then stopped the run.",
    "spend": "Each turn pulled a long document into the context: at the dollar limit the guard moved the run to Haiku 5.5, then stopped it.",
    "quota": "Stopped by a limit shared by every run for one customer, not by its own.",
    "live": "Read one more document every turn until its dollar limit. In the demo it is written live, over about a minute.",
    "hidden": "Priced as Gemini 3 Flash preview, whose totals hold tokens no usage field explains: the cost is a lower bound.",
    "overloaded": "The provider failed at the third model call.",
}

# The commit "Use it in your agent" installs, on github.com/gb369rtl/agent-tracer. It is not on PyPI (the name
# agent-tracer there is another project's). tests/test_live.py checks the README pins the same one, and that it exists.
PIN = "53bf80f76bb846f97e6f3d18771c52aa86ff97e4"
INSTALL = f'pip install "agent-tracer @ git+{REPO}@{PIN}"'

# "Use it in your agent", as the README has it; tests/test_replay.py holds the two equal, and tests/test_readme.py runs it
SNIPPET = '''import agent_tracer as at

@at.traced_model(provider="anthropic")                      # the function that calls the model
def ask(messages, model="claude-opus-5-5", max_tokens=1024):
    return client.messages.create(model=model, messages=messages, max_tokens=max_tokens)

with at.run("support-agent", budget=at.Budget(usd=2.00)):   # one run, with a dollar limit
    answer = agent.handle(question)                         # every ask() inside is a span with tokens and cost
'''


def model_name(model: str) -> str:
    plain = model.rsplit(":", 1)[-1]
    return NAMES.get(plain, plain)


# ---- the Content-Security-Policy on every page -----------------------------------------------------
CSP = ("default-src 'none'; script-src 'self'{scripts}; style-src 'self'{styles}; font-src 'self'; img-src 'self' data:; "
       "connect-src 'self'; base-uri 'none'; form-action 'none'")


def _sha256(text: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode("utf-8")).digest()).decode("ascii") + "'"


def with_csp(page: str) -> str:
    """The page with its Content-Security-Policy first in <head>: the site's own scripts, styles and fonts, and each
    inline script and style element by its hash; no request to any other site, no inline style attribute."""
    scripts = "".join(" " + _sha256(s) for s in re.findall(r"<script>(.*?)</script>", page, re.S))
    styles = "".join(" " + _sha256(s) for s in re.findall(r"<style>(.*?)</style>", page, re.S))
    meta = f'<meta http-equiv="Content-Security-Policy" content="{CSP.format(scripts=scripts, styles=styles)}">'
    head, sep, rest = page.partition('<meta charset="utf-8">')
    if not sep:
        raise ValueError("a page with no <meta charset> to put its policy after")
    return f"{head}{sep}\n{meta}{rest}"


def _and(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1] if items else ""


def _usd(x: float | None) -> str:
    return "?" if x is None else f"${x:.2f}" if x >= 1 else f"${x:.4f}"


def _limit(x: float) -> str:
    return f"${x:.2f}" if x >= 0.1 or x == 0 else f"${float(f'{x:.2g}')}"  # as the viewer writes a limit


# ---- recording the demo on a fixed clock ----------------------------------------------
class _Clock:
    def __init__(self, start: datetime):
        self.ns = int(start.timestamp()) * 1_000_000_000

    def time_ns(self) -> int:
        return self.ns

    def time(self) -> float:
        return self.ns / 1e9

    def sleep(self, seconds: float) -> None:
        self.ns += max(0, round(seconds * 1e9))


@contextmanager
def fixed_clock(start: datetime = DEMO_CLOCK) -> Iterator[_Clock]:
    """While inside: span times, the demo's simulated latency, the shared budget's day and the spool's file name follow
    a clock that starts at `start` and moves only when something sleeps (which returns at once); ids come from a
    seeded generator. Everything is put back on the way out."""
    import opentelemetry.sdk.trace as otel_trace

    from . import demo, shared, spool
    from .sample import agent as sample
    from .sample import runaways

    clock = _Clock(start)
    fake_time = SimpleNamespace(**{name: getattr(time, name) for name in dir(time) if not name.startswith("_")})
    fake_time.time_ns, fake_time.time, fake_time.sleep = clock.time_ns, clock.time, clock.sleep

    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):  # type: ignore[override]
            return datetime.fromtimestamp(clock.ns / 1e9, tz)

    patches = [(otel_trace, "time_ns", clock.time_ns), (runaways, "time", fake_time), (demo, "time", fake_time),
               (shared, "time", fake_time), (shared, "datetime", FixedDatetime), (spool, "time", fake_time)]
    saved = [(module, name, getattr(module, name)) for module, name, _ in patches]
    tools, state = dict(sample.IMPL), random.getstate()
    try:
        for module, name, value in patches:
            setattr(module, name, value)
        sample.IMPL.update(lookup_order=sample.lookup_order, search=sample.search)  # demo() makes them slow; start from the plain ones
        random.seed(ID_SEED)  # the SDK draws trace and span ids from the random module
        yield clock
    finally:
        for module, name, value in saved:
            setattr(module, name, value)
        sample.IMPL.clear()
        sample.IMPL.update(tools)
        random.setstate(state)


_INSTANCE = re.compile(r'("service\.instance\.id",\s*"value":\s*\{"stringValue":\s*")[0-9a-f-]{36}(")')
_SEGMENT = re.compile(r"^(spool-\d+)-\d+(\.jsonl)$")


def record_demo(out: str | Path = DATA / "demo", start: datetime = DEMO_CLOCK) -> list[Path]:
    """Fill a folder as `agent-tracer demo --live` does, on a fixed clock, and keep it in `out`: each run file gzipped,
    and the shared budgets' ledgers as budgets.json. The same call gives the same files."""
    from .demo import fill
    from .shared import read_ledgers

    out = Path(out)
    with tempfile.TemporaryDirectory() as tmp:
        runs = Path(tmp) / "runs"
        with fixed_clock(start):
            fill(runs, realistic=True, live=True)
        ledgers = read_ledgers(runs / "budgets.sqlite")
        for old in [*out.rglob("*.jsonl.gz"), out / "budgets.json"] if out.exists() else []:
            old.unlink(missing_ok=True)
        written = []
        for path in sorted(runs.rglob("*.jsonl")):
            text = _INSTANCE.sub(lambda m: m.group(1) + INSTANCE_ID + m.group(2), path.read_text(encoding="utf-8"))
            rel = path.relative_to(runs)
            dest = out / rel.parent / (_SEGMENT.sub(r"\1-0\2", rel.name) + ".gz")  # a spool segment's name ends in its process id
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(gzip.compress(text.encode("utf-8"), compresslevel=9, mtime=0))
            written.append(dest)
        budgets = out / "budgets.json"
        budgets.write_text(json.dumps([asdict(r) for r in ledgers], indent=1) + "\n", encoding="utf-8")
        written.append(budgets)
    return written


# ---- reading the recordings --------------------------------------------------------------
@dataclass
class Recorded:
    """One folder of recordings: its runs, and how to name a run's file on its timeline page."""

    kind: str  # real | stand_in
    folder: Folder
    shown_as: str  # the folder as a reader would have it: "replay/data/real", or "runs" for the demo's
    runs: list[RunSummary]

    def runfile(self, trace_id: str) -> str:
        found = self.folder.file_of(trace_id)
        return f"{self.shown_as}/{found.relative_to(self.folder.path).as_posix()}" if found else self.shown_as


def _unpack(source: Path, dest: Path) -> Path:
    """A copy of a recordings folder with its .jsonl.gz files unzipped, for the folder reader."""
    for path in sorted(source.rglob("*")):
        rel = path.relative_to(source)
        if path.name.endswith(".jsonl.gz"):
            target = dest / rel.parent / path.name[:-3]
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(gzip.decompress(path.read_bytes()))
        elif path.suffix == ".jsonl":
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
    return dest


def _load(folder: Path, kind: str, shown_as: str) -> Recorded:
    f = Folder(folder)
    f.refresh()
    if f.bad_lines:
        raise ValueError(f"unreadable lines in {shown_as}: {f.bad_lines}")
    return Recorded(kind, f, shown_as, [])


def _summarize(recorded: Recorded, now_ns: int) -> None:
    """The runs as the index lists them, as of `now_ns` (the end of the recording, so a rebuild says the same)."""
    recorded.runs = summaries(recorded.folder, now_ns=now_ns)
    wrong = [r.run_id or r.trace_id for r in recorded.runs if r.stand_in != (recorded.kind == "stand_in")]
    if wrong:  # a replay must never call a stand-in run real, or a real run a stand-in
        raise ValueError(f"{recorded.shown_as} holds {'real' if recorded.kind == 'stand_in' else 'stand-in'} runs: {', '.join(wrong)}")


def _slim(view: RunView) -> RunView:
    """The timeline's drawer shows each model call's last input message (and how many there were), so only that one
    is kept; the rest of the conversation, sent again on every call, would make a long run's page megabytes."""
    for row in view.rows:
        messages = row.content.get("gen_ai.input.messages")
        if isinstance(messages, list) and len(messages) > 1:
            row.content["gen_ai.input.messages"] = [None] * (len(messages) - 1) + [messages[-1]]
    return view


# ---- the pages ---------------------------------------------------------------------------------
def _band(text: str, home: str = "./") -> str:
    """The slim band at the top of every replay page: what was recorded, and that this is a replay."""
    return (f'<p class="replay-band" role="note"><span>{html.escape(text)}</span> '
            f'<a href="{home}#try">Try it live</a> <a href="{html.escape(QUICK_START)}">Run it yourself</a></p>\n')


def _markup(page: str) -> str:
    """A page's body without its scripts: one of the views the in-browser viewer mounts."""
    body = page.split("<body>\n", 1)[1]
    return body[: body.index("<script")].rstrip()


MISSING = """<header class="runline" aria-label="viewer"><a class="back" href="#runs">&larr; all runs</a></header>
<main class="sheet"><section class="empty"><h1 class="missing-what">No such run</h1>
<p>The link names a run that is not in the files open now.</p>
<p><a href="#runs">Back to all runs</a></p></section></main>"""


def live_views() -> dict[str, str]:
    """The viewer's three pages, and a missing run, as the in-browser viewer mounts them: the markup of ui.INDEX,
    ui.COSTS and the timeline page, with links to #runs and #costs, which live.js points at the files open."""
    from . import ui
    from .timeline import PAGE

    pages = {**ui.SERVED_PAGE, "runs": "#runs", "costs": "#costs", "about": '<a href="#try">about</a>',
             "home": '<a class="home" href="#try"><b>agent-tracer</b></a>'}
    blank = {"where": "", "data": "null", "statuses": "[]"}
    timeline = PAGE.format(title="", fonts="", css="", head="", band="", case="", data="null", live="false", served="", js="")
    return {"runs": _markup(ui.INDEX.format(**blank, **pages)), "costs": _markup(ui.COSTS.format(**blank, **pages)),
            "run": _markup(timeline), "missing": MISSING}


def _models(runs: list[RunSummary]) -> list[str]:
    return list(dict.fromkeys(model_name(m) for r in runs for m in r.models))


def run_label(r: RunSummary, demo_day: str) -> str:
    """The band on one run's page: when it was recorded, on what, and that it is a replay."""
    models = _and([model_name(m) for m in r.models]) or "no model calls"
    if not r.stand_in:
        return f"Recorded run, {r.day}, {models}, replayed: not live."
    dated = f" (the demo dates it {r.day})" if r.day != demo_day else ""
    return f"Recorded run, {demo_day}{dated}, stand-in model priced as {models}, replayed: not live."


def site_label(real: list[RunSummary], demo: list[RunSummary], demo_day: str) -> str:
    days = sorted({r.day for r in real})
    parts = []
    if real:
        parts.append(f"{len(real)} real run{'s' if len(real) != 1 else ''} of {_and(days)} ({', '.join(_models(real))})")
    if demo:
        parts.append(f"{len(demo)} runs of the offline demo's stand-in model (recorded {demo_day}, priced as the models named)")
    return f"Recorded runs, replayed: not live. {_and(parts)}."


def build(data: str | Path = DATA, out: str | Path = "_site") -> list[Path]:
    """Write the site: index.html (about), runs.html, costs.html, run/<trace id>.html, data/costs/*.json and static/."""
    from . import planuse, ui
    from .shared import Ledger
    from .timeline import WEB, page

    data, out = Path(data), Path(out)
    if out.exists() and any(out.iterdir()):
        if not (out / MARKER).exists():
            raise FileExistsError(f"{out} is not empty and was not built by agent-tracer replay; give an empty or new folder")
        shutil.rmtree(out)
    with tempfile.TemporaryDirectory() as tmp:
        real = _load(data / "real", "real", "replay/data/real")
        demo = _load(_unpack(data / "demo", Path(tmp) / "demo"), "stand_in", "runs")  # named as `agent-tracer demo` writes them
        spans_of = [*real.folder.spans.values(), *demo.folder.spans.values()]
        if not spans_of:
            raise ValueError(f"no runs in {data}")
        end = max(s.end_ns for s in spans_of)
        _summarize(real, end)
        _summarize(demo, end)
        everything = [*real.runs, *demo.runs]
        demo_day = max((r.day for r in demo.runs), default="")
        budgets = data / "demo" / "budgets.json"
        ledgers = [Ledger(**r) for r in json.loads(budgets.read_text(encoding="utf-8"))] if budgets.exists() else []

        files = len(real.folder.files()) + len(demo.folder.files())
        spans = len(real.folder.spans) + len(demo.folder.spans)
        base = {"version": 1, "now_ns": end, "where": "replay/data", "exists": True, "files": files, "spans": spans}
        counts = {s: sum(r.status == s for r in everything) for s in STATUSES}
        listed = [*reversed(real.runs), *reversed(demo.runs)]  # real-model runs first, each set newest first
        index = {**base, "unreadable": {}, "counts": counts, "total": len(everything), "stand_in": len(demo.runs),
                 "runs": [asdict(r) for r in listed]}

        def costs(by: str, status: str) -> dict[str, Any]:
            shown = [r for r in everything if not status or r.status == status]
            groups = breakdown(shown, by)
            return {**base, "by": by, "status": status, "q": "", "counts": counts, "total": len(everything), "shown": len(shown),
                    "stand_in": sum(r.stand_in for r in shown), "cost": round(add_up(g.cost for g in groups), 8),
                    "unknown_cost_runs": sum(g.unknown_cost_runs for g in groups), "days": sorted({r.day for r in shown}),
                    "groups": as_dicts(groups), "limits": ui.current_limits(ledgers), "budgets": "replay/data/demo/budgets.json",
                    "plan": planuse.explain(shown, {**real.folder.traces(), **demo.folder.traces()})}

        real_models, real_days = _models(real.runs), sorted({r.day for r in real.runs})
        replay = {
            "quick_start": QUICK_START, "runs": "runs.html", "costs": "data/costs/",
            "real_words": f"ran on real models ({_and(real_models)}) on {_and(real_days)}" if real.runs else "",
            "real_title": "Recorded with a real model through its provider's API, then replayed here; not live",
            "groups": {"real": f"Real models · {_and(real_models)} · recorded {_and(real_days)}",
                       "stand_in": f"Stand-in model · the offline demo, recorded {demo_day} · priced as the models named"},
        }
        site = _band(site_label(real.runs, demo.runs, demo_day))
        pages = {**ui.SERVED_PAGE, "runs": "runs.html", "costs": "costs.html", "about": '<a href="./">about</a>',
                 "home": '<a class="home" href="./"><b>agent-tracer</b></a>', "head": '\n<link rel="stylesheet" href="static/replay.css">',
                 "band": site, "replay": " window.REPLAY = " + json.dumps(replay).replace("</", "<\\/") + ";"}

        written: list[Path] = []

        def write(rel: str, text: str) -> None:
            path = out / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(with_csp(text) if rel.endswith(".html") else text, encoding="utf-8")
            written.append(path)

        out.mkdir(parents=True, exist_ok=True)
        (out / MARKER).write_text("built by agent-tracer replay\n", encoding="utf-8")
        shutil.copytree(WEB, out / "static", ignore=shutil.ignore_patterns("__pycache__"))
        # the sample the in-browser viewer opens: the same recordings, as they are kept (the browser unpacks the gzipped ones)
        sample = []
        for path in sorted([*(data / "real").glob("*.jsonl"), *(data / "demo").rglob("*.jsonl.gz")]):
            rel = Path("sample") / path.relative_to(data)
            (out / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, out / rel)
            sample.append(rel.as_posix())
        if budgets.exists():
            shutil.copyfile(budgets, out / "sample" / "budgets.json")
        # what the in-browser importer needs, loaded with the page; and made-up Claude Code sessions to try it on
        from .coding import sample as cc_sample
        from .coding import tables_js

        (out / "static" / "tables.js").write_text(tables_js(), encoding="utf-8")
        cc_root = out / "sample" / "claude-code" / "projects"
        cc_files = [p.relative_to(out).as_posix() for p in cc_sample.write(cc_root)]
        embed = lambda value: json.dumps(value).replace("</", "<\\/")  # noqa: E731  (no "</script>" inside a script)
        where = "replay/data"
        write("runs.html", ui.INDEX.format(where=where, data=embed(index), statuses=json.dumps(STATUSES), **pages))
        write("costs.html", ui.COSTS.format(where=where, data=embed(costs("customer", "")), statuses=json.dumps(STATUSES), **pages))
        for by in BY:
            for status in ("", *STATUSES):
                write(f"data/costs/{by}-{status or 'all'}.json", json.dumps(costs(by, status)))

        views = {}
        for recorded in (real, demo):
            for r in recorded.runs:
                view = _slim(view_of(recorded.folder, trace=r.trace_id, now_ns=end))  # compared only with runs of its own kind
                views[r.trace_id] = view
                served = {"index": "../runs.html", "static": "../static/", "replay": {"real_title": replay["real_title"]}}
                write(f"run/{r.trace_id}.html", page(view, live=False, runfile=recorded.runfile(r.trace_id), served=served,
                                                     head='\n<link rel="stylesheet" href="../static/replay.css">',
                                                     band=_band(run_label(r, demo_day), "../")))
        write("index.html", landing(real.runs, demo.runs, views, ledgers, demo_day, sample, "sample/budgets.json" if budgets.exists() else "", cc_files))
    return written


# ---- the landing page -----------------------------------------------------------------------
def _pen(cost: float | None, limit: float | None) -> str:
    if limit is None or cost is None or limit <= 0:
        return ""
    w, f = 56, min(cost / limit, 1)
    return (f'<svg class="pen" width="{w}" height="12" viewBox="0 0 {w} 12" role="img" aria-label="{round(f * 100)}% of the dollar limit">'
            f'<line class="track" x1="0" x2="{w - 2}" y1="8" y2="8"/><line class="spent" x1="0" x2="{f * (w - 2):.1f}" y1="8" y2="8"/>'
            f'<line class="limit" x1="{w - 1}" x2="{w - 1}" y1="1" y2="12"/></svg>')


def _row(r: RunSummary, note: str) -> str:
    e = html.escape
    lower = "≥" if r.unexplained_tokens and r.cost is not None else ""
    limit = f' <span class="of">/ {_limit(r.budget_usd)}</span>' if r.budget_usd is not None else ""
    end = r.stop + (f" (moved to {r.downgraded_to})" if r.downgraded_to else "")
    mark = '<span class="standin">stand-in</span>' if r.stand_in else '<span class="real">real</span>'
    ended = f' <span class="end">{e(end)}</span>' if end else ""
    return (f'<tr><td class="l c-status"><span class="status {e(r.status)}">{e(r.status)}</span></td>'
            f'<td class="l c-run"><a href="run/{e(r.trace_id)}.html">{e(r.run_id or r.trace_id[:16])}</a>{mark}</td>'
            f'<td class="l c-model">{e(" → ".join(model_name(m) for m in r.models))}</td>'
            f'<td class="n c-calls">{r.model_calls} call{"s" if r.model_calls != 1 else ""}</td>'
            f'<td class="n c-money">{lower}{_usd(r.cost)}{limit}{_pen(r.cost, r.budget_usd)}</td>'
            f'<td class="l c-note">{e(note)}{ended}</td></tr>')


LIVE_BAND = ("The viewer, running in your browser. A file you open is read here and never uploaded; "
             "closing or reloading the tab forgets it.")

SHARED_SNIPPET = '''shared = at.SharedBudget("runs/budgets.sqlite", per_customer=50.00, per_user=5.00, overall=200.00)   # dollars a day (UTC)
with at.run("support-agent", budget=at.Budget(usd=2.00, shared=shared), customer="acme", user="u-1042"):
    answer = agent.handle(question)'''


def landing(real: list[RunSummary], demo: list[RunSummary], views: dict[str, RunView], ledgers: list, demo_day: str,
            sample: list[str], budgets: str, cc_sample: list[str] | None = None) -> str:
    """index.html: the in-browser viewer ("Try it live") first, then how to use it, the recorded runs and the rest."""
    e = html.escape
    rows = []
    for r in real:  # in the order they were recorded
        cache = sum(s.cache_read for s in views[r.trace_id].rows if s.kind == "model")
        note = (f"The sample support agent's question, answered in {r.model_calls} model calls"
                + (f"; one read {cache:,} tokens from the prompt cache" if cache else "") + ".")
        if r.run_id in CHECKED and r.cost is not None:
            note += f" Its ${r.cost:.6f} matched an independent calculation to the millionth of a dollar."
        rows.append(_row(r, note))
    real_rows = "".join(rows)
    by_id = {r.run_id: r for r in demo}
    demo_rows = "".join(_row(by_id[k], note) for k, note in DEMO_NOTES.items() if k in by_id)
    stopped = sum(r.status == "stopped" for r in demo)
    customers = sorted({r.customer for r in demo if r.customer})
    days = sorted({r.day for r in demo})
    limits = [r for r in ledgers if r.limit_usd is not None]
    limit_words = _and([f"{r.scope} {r.key} at ${r.limit_usd:.2f} a {'day' if len(r.period) == 10 else 'month'}" for r in limits])
    real_models = _and(_models(real))
    fonts = "".join(f'<link rel="preload" href="static/fonts/{f}.woff2" as="font" type="font/woff2" crossorigin>\n'
                    for f in ("B612-Regular", "B612-Bold", "B612Mono-Regular"))
    templates = "".join(f'<template id="view-{k}">\n{markup}\n</template>\n' for k, markup in live_views().items())
    sample_words = (f"{len(real) + len(demo)} recorded runs: {len(real)} on {real_models}, {len(demo)} from the offline demo's "
                    f"stand-in model, with {stopped} stopped by the guard")
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light">
<title>agent-tracer · trace an agent, keep it inside its budget</title>
<meta name="description" content="agent-tracer traces an AI agent with OpenTelemetry, puts tokens and cost on every call, and stops a runaway run before it crosses its budget. Open your own trace file here: it is read in your browser and never uploaded.">
<link rel="icon" href="data:,">
{fonts}<link rel="stylesheet" href="static/fonts.css">
<link rel="stylesheet" href="static/tokens.css">
<link rel="stylesheet" href="static/runs.css" id="css-runs">
<link rel="stylesheet" href="static/recorder.css" id="css-run" media="not all">
<link rel="stylesheet" href="static/replay.css">
<link rel="stylesheet" href="static/live.css">
</head>
<body class="about">
<p class="live-band" role="note"><span class="what">{e(LIVE_BAND)}</span> <a href="#replays">See a recorded run</a> <a href="{QUICK_START}">Run it yourself</a></p>
<div id="view"></div>
<div id="about">
<header class="runline" aria-label="site">
  <span><b>agent-tracer</b> · trace an agent, keep it inside its budget</span>
  <nav class="pages" aria-label="pages"><a href="#try" aria-current="page">try it live</a><a href="runs.html">recorded runs</a><a href="costs.html">recorded costs</a></nav>
  <a class="viewer-note" href="{REPO}">github.com/gb369rtl/agent-tracer</a>
</header>
<main class="about-sheet">
<section class="intro" aria-labelledby="what">
  <h1 id="what">agent-tracer</h1>
  <p>A Python library that traces an AI agent with OpenTelemetry, with tokens and cost on every model call and tool call, and a guard inside the running agent that stops a runaway run, or moves it to a cheaper model, before it crosses its budget. Its viewer lists every run in a folder, opens each on a strip-chart timeline with its ledger, and adds up cost by customer, user and day; a budget can also be shared by every run and process on a machine. This page is that viewer, running in your browser.</p>
</section>

<section class="try" id="try" aria-labelledby="try-it">
  <h2 id="try-it">Try it live</h2>
  <h3 id="claude-code">Open your own Claude Code session</h3>
  <p>Drop the folder Claude Code keeps its sessions in, or one project's folder in it, on this page. Each session becomes a run and each subagent a run under it, with every model call and tool call on a timeline and priced at API list prices: a response counted once however many lines it was written on, the Agent tool's last-request totals never added on top of the subagent's own, cache writes priced by how long they were kept, each model by its exact name. Keys, tokens and passwords in what Claude Code saved are masked before anything is shown. Nothing leaves your browser.</p>
  <dl class="paths">
    <dt>macOS</dt><dd><code>~/.claude/projects</code>: in the file dialog press <kbd>Shift</kbd>+<kbd>Cmd</kbd>+<kbd>G</kbd> and type it, or <kbd>Shift</kbd>+<kbd>Cmd</kbd>+<kbd>.</kbd> to show hidden folders</dd>
    <dt>Linux</dt><dd><code>~/.claude/projects</code> (or <code>~/.config/claude/projects</code>): press <kbd>Ctrl</kbd>+<kbd>L</kbd> in the file dialog and type it, or <kbd>Ctrl</kbd>+<kbd>H</kbd> to show hidden folders</dd>
    <dt>Windows</dt><dd><code>%USERPROFILE%\\.claude\\projects</code>: paste it into the file dialog's address bar</dd>
  </dl>
  <p class="small">With <code>CLAUDE_CONFIG_DIR</code> set, it is <code>$CLAUDE_CONFIG_DIR/projects</code>. Only the <code>.jsonl</code> session files are read; nothing else in the folder is opened. The transcripts do not say which credential paid, so say it here: <label for="try-billing">these sessions were</label> <select id="try-billing"><option value="unknown" selected>billing not recorded</option><option value="plan">billed to my Claude plan</option><option value="api">billed to an API key</option></select>. A plan's sessions are shown at their API-equivalent price, never as $0.</p>
  <h3 id="codex">Or your Codex sessions</h3>
  <p>Drop Codex's sessions folder the same way: <code>~/.codex/sessions</code> (<code>$CODEX_HOME/sessions</code>, and <code>archived_sessions</code> beside it; on Windows <code>%USERPROFILE%\\.codex\\sessions</code>). Each rollout becomes a run, each subagent a run under it. A request is counted when the running total advances, so a token_count written again for the rate limits adds nothing, and the history a subagent or fork replays from its parent is not counted twice (ccusage counted Codex subagents 91 times over). Cached input is priced as cached, a model or service tier with no price is shown as unknown, and secrets are masked. Only the rollouts are read, never Codex's auth or config files.</p>
  <h3 id="traces">Or the traces your agent wrote</h3>
  <p>Open the traces your agent wrote, and see them as the viewer shows them: every run with its status and its cost against its limit, where the guard stopped a run and why, each run on its timeline, and cost added up by customer, user and day. It reads the run files <code>at.run</code> writes (<code>./runs/*.jsonl</code>), a <code>DiskSpool</code>'s segments, and other OTLP JSON Lines exports, such as the OpenTelemetry Collector's file exporter's; a gzipped file is unpacked first.</p>
  <div class="drop">
    <div class="pick">
      <button type="button" id="try-choose-folder" class="primary folder">Choose a folder</button>
      <button type="button" id="try-choose" class="files">Choose files</button>
      <span class="or">or drop them, or a whole folder, anywhere on this page: Claude Code sessions, Codex sessions and trace files alike</span>
    </div>
    <div class="sample">
      <button type="button" id="try-sample-cc" data-files="{e(json.dumps(cc_sample or []))}" data-budgets="">Load sample Claude Code sessions</button>
      <span class="or">made up, in the format Claude Code writes: a fix with a subagent, a resumed session that loops on a failing build, secrets to mask</span>
    </div>
    <div class="sample">
      <button type="button" id="try-sample" data-files="{e(json.dumps(sample))}" data-budgets="{e(budgets)}">Load the sample traces</button>
      <span class="or">{e(sample_words)}</span>
    </div>
    <input type="file" id="try-files" class="sr" multiple accept=".jsonl,.ndjson,.json,.gz,.txt,application/json,application/gzip" tabindex="-1" aria-hidden="true">
    <input type="file" id="try-folder" class="sr" webkitdirectory tabindex="-1" aria-hidden="true">
  </div>
  <p class="try-state" role="status" aria-live="polite" hidden></p>
  <p class="try-open" hidden><span class="what"></span> <a class="to-runs" href="#try">the runs</a> <a class="to-costs" href="#try">the costs</a> <button type="button" class="forget">close it</button></p>
  <p class="private"><b>Your files stay on your computer.</b> This page reads them in your browser and never uploads them. Once it has loaded, the only thing it fetches is the sample, from this site, when you ask for it; its Content-Security-Policy forbids any request to another site. Nothing is stored, so closing or reloading the tab forgets what you opened.</p>
  <noscript><p class="try-state problem">The viewer on this page runs in your browser and needs JavaScript. The recorded runs below work without it.</p></noscript>
</section>

<section aria-labelledby="own-tool">
  <h2 id="own-tool">Use it with your own AI tool</h2>
  <p>In Claude Code, add it as a plugin: the guard's hooks for every session, and an MCP server the agent can ask what the session has spent, what is left and whether it is looping. It needs <a href="https://docs.astral.sh/uv/">uv</a>; the plugin asks for the dollar limit, the repeats and the nesting depth when you enable it.</p>
  <pre class="code"><code>/plugin marketplace add gb369rtl/agent-tracer
/plugin install agent-tracer@agent-tracer</code></pre>
  <p>The MCP server alone, for any client: its tools (<code>budget_left</code>, <code>loop_suspects</code>, <code>spend_by_subagent</code>, <code>session_summary</code>, <code>recent_sessions</code>) read local files only, change nothing and call no model; your own client's model does the reasoning.</p>
  <pre class="code"><code>codex mcp add agent-tracer -- uvx --from git+https://github.com/gb369rtl/agent-tracer --with "mcp>=2.3.0" agent-tracer-mcp
# Cursor (.cursor/mcp.json), Gemini CLI (~/.gemini/settings.json), Antigravity (~/.gemini/config/mcp_config.json):
{{"mcpServers": {{"agent-tracer": {{"command": "uvx", "args": ["--from", "git+https://github.com/gb369rtl/agent-tracer", "--with", "mcp>=2.3.0", "agent-tracer-mcp"]}}}}}}</code></pre>
  <p>Or on your own machine, with agent-tracer installed from this repository (below), read every Claude Code or Codex session into a runs folder and open it in the viewer. It reads only the session transcripts, never a credential file, and masks secrets before it writes anything:</p>
  <pre class="code"><code>agent-tracer import claude-code            # ~/.claude/projects, or a folder you name
agent-tracer import codex                  # ~/.codex/sessions and archived_sessions ($CODEX_HOME)
agent-tracer ui                            # http://127.0.0.1:8040</code></pre>
  <p>Add <code>--billing plan</code> or <code>--billing api</code> to say who paid, and <code>--content none</code> to keep only the figures, no text at all. More in the <a href="{REPO}#claude-code-sessions">README</a>.</p>
  <p>Guard every Claude Code session: a dollar limit at API-equivalent prices (or tokens, or model calls), the same failing command refused after four identical results and the session stopped if it is asked for again, subagents kept from nesting deeper than three, and a warning when an API key in your shell can bill a session instead of your plan. It shows the change to your settings and asks before writing it; <code>uninstall</code> takes it out again.</p>
  <pre class="code"><code>uv tool install git+https://github.com/gb369rtl/agent-tracer
agent-tracer guard install --usd 20        # ~/.claude/settings.json; --scope project or local for one repository
agent-tracer guard status                  # what each session has spent, and where the guard acted</code></pre>
  <p>Nothing else can stop an interactive session: Claude Code's <code>--max-budget-usd</code> works only with <code>-p</code>, gateways cap a key or a person per day, and usage trackers only report. The same guard runs as Codex hooks (<code>agent-tracer guard install --agent codex</code>, then trust them in Codex with <code>/hooks</code>). More in the <a href="{REPO}#the-guard-for-claude-code">README</a>.</p>
  <p>For a team, with no service: each person imports their own sessions, the runs folders are put together (a run in more than one counts once), and the costs page adds them up by user, repository and branch.</p>
  <pre class="code"><code>agent-tracer merge alice/runs bob/runs carol/runs --out team/
agent-tracer costs team/ --by repo        # or --by user, --by branch</code></pre>
</section>

<section aria-labelledby="use">
  <h2 id="use">Use it in your agent</h2>
  <p>Install it from this repository, pinned to a commit. It needs Python 3.11 or later, and is not on PyPI.</p>
  <pre class="code"><code>{e(INSTALL)}</code></pre>
  <p>Three lines: import it, decorate the function that calls your model, and run the agent inside a block with its budget.</p>
  <pre class="code"><code>{e(SNIPPET.rstrip())}</code></pre>
  <p>The budget is the guard's. Before every model call it reserves the call's worst case against the dollar limit, and if the run would cross $2.00 it refuses the call and raises <code>at.RunStopped</code>. To hold a customer, a user or a whole day to a limit shared by every run and process on the machine, give the budget a shared one:</p>
  <pre class="code"><code>{e(SHARED_SNIPPET)}</code></pre>
  <p>Each span is written, as it ends, to a run file in <code>./runs</code> (or <code>$AGENT_TRACER_RUNS</code>). To look at it, open that file, or the whole folder, in <a href="#try">Try it live</a> above; or, on your own machine, install <code>agent-tracer[ui]</code> and run <code>agent-tracer ui</code>. The tests run the first block against the Anthropic SDK, so it stays true. More in the <a href="{REPO}#use-it-in-your-agent">README</a>.</p>
</section>

<section aria-labelledby="replays">
  <h2 id="replays">See a recorded run</h2>
  <p>Recorded runs, replayed: not live. Every run below opens on its timeline. The real runs come first: the sample support agent on {e(real_models)}, recorded {e(_and(sorted({r.day for r in real})))} through Anthropic's API. Then the offline demo, which needs no key: its model is a scripted stand-in, priced as the model it names, and every page marks it.</p>
  <table class="replays">
    <caption class="sr">Recorded runs: status, run, model, model calls, cost against the dollar limit, and what each shows</caption>
    <thead><tr><th class="l" scope="col">status</th><th class="l" scope="col">run</th><th class="l" scope="col">model</th><th scope="col">calls</th><th scope="col">$ / limit</th><th class="l" scope="col">what it shows</th></tr></thead>
    <tbody>
      <tr class="group"><th class="l" colspan="6" scope="rowgroup">Real models · {e(real_models)}</th></tr>
      {real_rows}
    </tbody>
    <tbody>
      <tr class="group"><th class="l" colspan="6" scope="rowgroup">Stand-in model · the offline demo, recorded {e(demo_day)}</th></tr>
      {demo_rows}
    </tbody>
  </table>
  <ul class="more">
    <li><a href="runs.html">All {len(real) + len(demo)} runs</a>: statuses, durations, tokens, cost against each run's limit, and why each ended ({stopped} of the demo's {len(demo)} stopped by the guard).</li>
    <li><a href="costs.html">Costs</a> added up by customer ({e(_and(customers))}), by user and by day ({e(_and(days))}){f", and the shared limit: {e(limit_words)}" if limit_words else ""}.</li>
  </ul>
</section>

<section aria-labelledby="yourself">
  <h2 id="yourself">Run it yourself</h2>
  <pre class="code"><code>git clone {REPO} &amp;&amp; cd agent-tracer &amp;&amp; docker compose up --build</code></pre>
  <p>Then open http://127.0.0.1:8040: the viewer, over the demo's runs, with one more written live. No key is needed. Without Docker, <code>uv sync</code>, <code>uv run agent-tracer demo</code>, <code>uv run agent-tracer ui</code>. The <a href="{QUICK_START}">Quick start</a> has the rest.</p>
</section>

<section aria-labelledby="problem">
  <h2 id="problem">The problem</h2>
  <p>Most teams running agents already have observability; what they lack is control of the money. Provider budgets only alert (<a href="https://developers.openai.com/api/docs/guides/spend-limits.md">OpenAI</a>: "Spend alerts do not enforce a cap"), and the costliest incidents are loops nobody stops in time, such as a sub-agent that ran the same failing command more than 300 times over 4.6 hours (<a href="https://github.com/anthropics/claude-code/issues/15909">anthropics/claude-code#15909</a>). Only 43% of companies track AI cost by customer (<a href="https://cloudzero.com/press-releases/20260212">CloudZero, February 2026</a>). <a href="{REPO}#the-problem">The problem in full, with its sources</a>.</p>
</section>

<section aria-labelledby="measured">
  <h2 id="measured">Measured</h2>
  <table class="figures">
    <caption class="sr">Measured results, each with its conditions</caption>
    <tbody>
      <tr><th scope="row" class="n">10 of 10</th><td>scripted runaway runs stopped (loops, ping-pong, endless steps, big spenders, growing contexts), none past its dollar limit; 9 of 11 healthy runs left alone, and the two stopped are explained.</td><td class="when">scripted model priced as Claude Opus 5.5 and Haiku 5.5; laptop 2026-11-20, the same on a Linux server 2026-11-27 · <a href="{RESULTS}#2-runaway-runs">section 2</a></td></tr>
      <tr><th scope="row" class="n">0 lost</th><td>spans lost by the disk spool with the collector down, in a long outage and in a killed process, against 248, 2,441 and 87 for the OpenTelemetry SDK's batch exporter.</td><td class="when">Linux server, 8 cores, 2026-11-27 · <a href="{RESULTS}#timings-on-the-linux-server-alone-on-the-machine-2026-11-27">timings</a></td></tr>
      <tr><th scope="row" class="n">81 µs</th><td>added to a model call at the median (104 µs at p99) by spans with cost, the guard and the disk spool together.</td><td class="when">Linux server, alone on the machine, 50,000 calls per arm, 2026-11-27 · <a href="{RESULTS}#timings-on-the-linux-server-alone-on-the-machine-2026-11-27">timings</a></td></tr>
      <tr><th scope="row" class="n">$0.009602</th><td>the real Opus 5.5 run above, priced by agent-tracer and by a separate proxy with its own copy of the prices: the same to the millionth of a dollar ($0.000311 for the Haiku 5.5 run, with a cache read). Against the provider's invoice: not measured yet.</td><td class="when">Claude Opus 5.5 and Haiku 5.5, 2026-11-27 · <a href="{RESULTS}#4-cost-accuracy-against-the-invoice-not-measured-against-an-independent-calculation-matched">section 4</a></td></tr>
    </tbody>
  </table>
  <p><a href="{RESULTS}">RESULTS.md</a> has the method, the machines and every figure.</p>
</section>
</main>
<footer class="foot">
  <span><a href="{REPO}">Repository</a> · <a href="{REPO}#readme">README</a> · <a href="{RESULTS}">RESULTS.md</a> · <a href="{REPO}/blob/main/DESIGN.md">DESIGN.md</a></span>
  <span>Fonts: B612 and B612 Mono, <a href="static/fonts/OFL.txt">SIL Open Font License</a></span>
</footer>
</div>
{templates}<script src="static/tables.js"></script>
<script src="static/traces.js"></script>
<script src="static/sessions.js"></script>
<script src="static/runs.js"></script>
<script src="static/costs.js"></script>
<script src="static/recorder.js"></script>
<script src="static/live.js"></script>
</body>
</html>
"""
