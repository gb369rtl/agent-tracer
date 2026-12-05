"""agent-tracer: read a recorded run step by step.

    agent-tracer runs RUNFILE                     every run in the file
    agent-tracer show RUNFILE [--run ID] [--all]  the verdict and the ledger
    agent-tracer timeline RUNFILE -o run.html     the timeline page, as one file
    agent-tracer ui [--runs DIR] [--port 8040]    the viewer: every run in the folder, each run's timeline, live
    agent-tracer costs [RUNS] --by customer|user|day|repo|branch [--format table|csv]   cost added up per customer, user, day, repo or branch
    agent-tracer merge DIR [DIR...] --out DIR     put several people's or machines' runs folders together (the same run once)
    agent-tracer budgets [FILE]                   what each customer, user and day has spent against its shared limit
    agent-tracer would-stop RUNFILE --usd 1.00    where a lower dollar limit would have stopped the run
    agent-tracer case RUNFILE --case NAME         the command that turns the run into a trajectory-gate case
    agent-tracer demo [--runs DIR] [--live]       fill the runs folder with the sample agent's runs, offline
    agent-tracer demo --model anthropic:claude-haiku-5-5   one run against a real model (needs its key)
    agent-tracer measure overhead|runaways|lost-spans|all [--out results/]   the Stage 7 measurements
    agent-tracer replay [--data replay/data] [--out _site]   the viewer's pages over recorded runs, as a static site
    agent-tracer replay --record-demo             record the demo's runs for the replay again, on a fixed clock
    agent-tracer import claude-code [PATH]        read Claude Code's sessions into the runs folder, priced, secrets masked
    agent-tracer import codex [PATH]              read Codex's sessions (~/.codex/sessions) the same way
    agent-tracer guard install [--usd 20]         guard every Claude Code session: limits, loops, subagent depth (asks first)
    agent-tracer guard status                     what each guarded session has spent, and where the guard acted
    agent-tracer waste [RUNS]                     retry storms, loops, repeated reads, idle cache expiry, subagents: what each cost
    agent-tracer limits [RUNS]                    each prompt's share of its plan's 5-hour window and week; days that cost more

RUNFILE is an OTLP JSON Lines file written by JsonLinesExporter, or a directory of them.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from datetime import datetime

from .runview import STATUSES, Folder, RunNotFound, RunSummary, RunView, Step, stop_point, summaries, view_of
from .sums import add_up

COLUMNS = ("step", "kind", "model/tool", "in", "out", "ms", "$", "Σ$", "note")


def _usd(x: float | None) -> str:
    return "?" if x is None else f"{x:.4f}"


def _note(r: Step) -> str:
    if r.kind == "guard":
        value = r.guard_value
        if r.guard_limit == "usd" and value.replace(".", "", 1).isdigit():
            value = f"${float(value):.4f} with the next call"
        return f"{r.guard_action} ({r.guard_limit}: {value})"
    if r.error:
        return f"✕ {r.error}"
    if r.kind == "model" and r.unexplained_tokens:
        return f"+{r.unexplained_tokens:,} tokens unexplained, not priced" + (f" (up to ${r.unexplained_max:.4f})" if r.unexplained_max else "")
    if r.kind == "model" and r.cache_read:
        return f"cache read {r.cache_read:,}"
    return ""


def ledger(view: RunView, collapse: bool = True) -> list[list[str]]:
    """The ledger rows as text cells. Repeated calls collapse to one row: 'search ×11'."""
    folded: set[int] = set()  # rows inside a collapsed repeat
    starts: dict[int, list[str]] = {}  # first row of a repeat -> its one ledger row
    if collapse:
        for rep in view.repeats:
            first, last = rep.rows[0], rep.rows[-1]
            folded.update(range(first, last + 1))
            same = {True: "same result", False: "different results", None: "results not captured"}[rep.same_result]
            ms = add_up(view.rows[i].ms for i in range(first, last + 1))
            starts[first] = [str(rep.first_step), "loop", f"{rep.tool} ×{rep.count}", "", "", f"{ms:,.0f}", _usd(rep.cost),
                             _usd(view.rows[last].total), f"model calls {rep.first_step}–{rep.last_step}, same arguments, {same}"]
    out = []
    for r in view.rows:
        if r.row in starts:
            out.append(starts[r.row])
        if r.row in folded:
            continue
        tokens = r.kind == "model"
        out.append([str(r.step) if r.kind == "model" else "", r.kind, r.name,
                    f"{r.input_tokens:,}" if tokens else "", f"{r.output_tokens:,}" if tokens else "",
                    f"{r.ms:,.0f}", _usd(r.cost) if tokens else "", _usd(r.total) if r.kind != "guard" else "", _note(r)])
    return out


def header(view: RunView) -> str:
    budget = f" / ${view.budget_usd:.2f}" if view.budget_usd is not None else ""
    steps = f" / {view.budget_steps}" if view.budget_steps is not None else ""
    status = view.end_reason.split(":")[0] if view.finished else "open"
    return (f"run {view.run_id or view.trace_id[:16]} · {view.agent} · {status} · {_usd(view.cost)}{budget} · "
            f"{view.steps} model calls{steps} · {view.duration_ms / 1000:,.1f} s · {' → '.join(view.models) or 'no model calls'}"
            + (" (stand-in model)" if view.stand_in else ""))


def render(view: RunView, collapse: bool = True) -> str:
    rows = ledger(view, collapse)
    widths = [max(len(COLUMNS[i]), *(len(r[i]) for r in rows)) if rows else len(COLUMNS[i]) for i in range(len(COLUMNS))]
    right = {0, 3, 4, 5, 6, 7}

    def line(cells: list[str]) -> str:
        return "  ".join(c.rjust(widths[i]) if i in right else c.ljust(widths[i]) for i, c in enumerate(cells)).rstrip()

    parts = [header(view), view.verdict]
    if view.compared:
        parts.append(view.compared)
    if view.findings:
        parts.append("\n".join(f"  · {f.get('text', '')}" for f in view.findings))
    parts += ["", line(list(COLUMNS)), *(line(r) for r in rows)]
    return "\n".join(parts)


RUNS_ENV = "AGENT_TRACER_RUNS"
DEFAULT_RUNS = "runs"


def runs_folder(given: Path | None = None) -> Path:
    """The runs folder: as given, else $AGENT_TRACER_RUNS, else ./runs."""
    import os

    return given if given is not None else Path(os.environ.get(RUNS_ENV) or DEFAULT_RUNS)


RUN_COLUMNS = ("run", "status", "agent", "for", "started", "took", "calls", "in", "out", "$", "limit", "end")


def runs_table(runs: list[RunSummary]) -> str:
    """The runs index as text: the same columns the page shows."""
    if not runs:
        return "no runs"
    rows = []
    for r in runs:
        started = datetime.fromtimestamp(r.start_ns / 1e9).strftime("%Y-%m-%d %H:%M:%S")
        end = r.stop + (f" (moved to {r.downgraded_to})" if r.downgraded_to else "")
        rows.append([(r.run_id or r.trace_id[:16]) + ("*" if r.stand_in else ""), r.status, r.agent or "-",
                     " · ".join(x for x in (r.customer, r.user) if x) or "-", started,
                     f"{r.duration_ms / 1000:,.1f} s", str(r.model_calls), f"{r.input_tokens:,}", f"{r.output_tokens:,}",
                     ("≥" if r.unexplained_tokens and r.cost is not None else "") + _usd(r.cost),
                     "" if r.budget_usd is None else f"{r.budget_usd:.2f}", end])
    widths = [max(len(RUN_COLUMNS[i]), *(len(row[i]) for row in rows)) for i in range(len(RUN_COLUMNS))]
    right = {5, 6, 7, 8, 9, 10}

    def line(cells: list[str]) -> str:
        return "  ".join(c.rjust(widths[i]) if i in right else c.ljust(widths[i]) for i, c in enumerate(cells)).rstrip()

    note = ["", "* recorded with a scripted stand-in model, not a real one"] if any(r.stand_in for r in runs) else []
    if any(r.unexplained_tokens for r in runs):
        note += ["≥ the provider counted tokens its usage fields do not explain; they are not priced, so the cost may be low"]
    return "\n".join([line(list(RUN_COLUMNS)), *(line(row) for row in rows), *note])


def budgets_table(ledgers: list) -> str:
    """The shared budgets' ledgers as text: newest period first."""
    if not ledgers:
        return "nothing spent yet"
    head = ("period", "scope", "who", "calls", "spent", "held", "limit", "left")
    rows = [[r.period, r.scope, "everything" if r.scope == "all" else r.key, str(r.calls), f"{r.spent:.4f}", f"{r.held:.4f}" if r.held else "",
             "" if r.limit_usd is None else f"{r.limit_usd:.2f}", "" if r.left is None else f"{r.left:.4f}"] for r in ledgers]
    widths = [max(len(head[i]), *(len(r[i]) for r in rows)) for i in range(len(head))]

    def line(cells) -> str:
        return "  ".join(c.rjust(widths[i]) if i >= 3 else c.ljust(widths[i]) for i, c in enumerate(cells)).rstrip()

    return "\n".join([line(head), *(line(r) for r in rows), "", "held: reserved for calls still running; left: limit minus spent and held"])


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(prog="agent-tracer", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="command", required=True)
    m = sub.add_parser("measure", help="run a measurement and write its results as JSON")
    m.add_argument("which", choices=("overhead", "runaways", "lost-spans", "all"))
    m.add_argument("--out", type=Path, default=Path("results"))
    m.add_argument("--calls", type=int, default=10_000, help="calls per overhead arm")
    m.add_argument("--repeats", type=int, default=5)
    d = sub.add_parser("demo", help="fill the runs folder with runs of the sample agent, offline, with no key")
    d.add_argument("--runs", type=Path, default=None, help=f"the runs folder (default: ${RUNS_ENV} or {DEFAULT_RUNS})")
    d.add_argument("--live", action="store_true", help="record the last run slowly (about a minute), to watch it in the viewer")
    d.add_argument("--fast", action="store_true", help="no simulated latency")
    d.add_argument("--out", type=Path, default=None, help="write only the six-run demo file, here")
    d.add_argument("--model", help="instead, record one run against a real model, e.g. anthropic:claude-haiku-5-5 (needs its key), "
                                   "or local:<model> on your own Ollama, LM Studio, llama.cpp or vLLM server (LOCAL_LLM_BASE_URL; no API cost)")
    for name in ("ui", "serve"):
        u = sub.add_parser(name, help="the viewer: every run in the folder, and each run's timeline" if name == "ui" else "the same as ui")
        if name == "serve":
            u.add_argument("path", type=Path, nargs="?", default=None, help="a runs folder or one run file (default: the runs folder)")
            u.add_argument("--run", help="print the link to this run (run id or trace id prefix)")
        u.add_argument("--runs", type=Path, default=None, help=f"the runs folder (default: ${RUNS_ENV} or {DEFAULT_RUNS})")
        u.add_argument("--host", default="127.0.0.1", help="the address to listen on (default 127.0.0.1; there is no login)")
        u.add_argument("--port", type=int, default=8040)
    rp = sub.add_parser("replay", help="build the viewer's pages over recorded runs as a static site (GitHub Pages)")
    rp.add_argument("--data", type=Path, default=Path("replay/data"), help="the recordings: real/ and demo/ (default replay/data)")
    rp.add_argument("--out", type=Path, default=Path("_site"), help="where to write the site (default _site)")
    rp.add_argument("--record-demo", action="store_true",
                    help="instead, record the offline demo into DATA/demo on a fixed clock (the same files every time)")
    c = sub.add_parser("costs", help="cost added up by customer, user, day (UTC), repository or branch, with run counts and tokens")
    c.add_argument("runfile", type=Path, nargs="?", default=None, help=f"a run file or folder (default: ${RUNS_ENV} or {DEFAULT_RUNS})")
    c.add_argument("--by", choices=("customer", "user", "day", "repo", "branch"), default="customer")
    mg = sub.add_parser("merge", help="copy several runs folders (a team's, or one person's machines') into one, so the viewer and `costs` add them up; "
                                      "a run in more than one is counted once")
    mg.add_argument("folders", type=Path, nargs="+", help="the runs folders to merge")
    mg.add_argument("--out", type=Path, required=True, help="where the merged runs go (a new or an existing runs folder; it must not be one of the folders merged)")
    c.add_argument("--format", choices=("table", "csv"), default="table")
    c.add_argument("--status", choices=STATUSES, help="only runs with this status")
    c.add_argument("-q", "--query", default="", help="only runs that match, as in the viewer's search: words, or customer:X user:X tag:X day:YYYY-MM-DD repo:X branch:X")
    bg = sub.add_parser("budgets", help="the shared budgets: spent, held and left per customer, user and day")
    bg.add_argument("file", type=Path, nargs="?", default=None,
                    help="a budgets file, or the folder that holds budgets.sqlite (default: $AGENT_TRACER_BUDGETS, else the runs folder's)")
    bg.add_argument("--period", help="only this day (YYYY-MM-DD) or month (YYYY-MM)")
    for name, help_text in (("runs", "list the runs in a run file"), ("show", "print a run's verdict and ledger"),
                            ("timeline", "write the timeline page"),
                            ("would-stop", "where a lower dollar limit would have stopped the run"),
                            ("case", "print the command that turns the run into a trajectory-gate case")):
        s = sub.add_parser(name, help=help_text)
        s.add_argument("runfile", type=Path)
        if name != "runs":
            s.add_argument("--run", help="run id or trace id prefix (default: the last run)")
        if name == "show":
            s.add_argument("--all", action="store_true", help="do not collapse repeated calls")
        if name == "timeline":
            s.add_argument("-o", "--out", type=Path, default=Path("run.html"))
        if name == "would-stop":
            s.add_argument("--usd", type=float, required=True)
        if name == "case":
            s.add_argument("--case", required=True)
            s.add_argument("--cases", default="cases/")
    from .coding import commands as coding

    coding.add(sub, f"${RUNS_ENV} or {DEFAULT_RUNS}")
    args = p.parse_args(argv)

    if args.command == "import":
        return coding.run(args, runs_folder(None))
    if args.command == "merge":
        from . import rollup

        return rollup.main(args)
    if args.command in ("hook", "guard"):
        return coding.run_guard(args)
    if args.command == "waste":
        return coding.run_waste(args, runs_folder(None))
    if args.command in ("limits", "statusline"):
        return coding.run_limits(args, runs_folder(None))
    if args.command == "measure":
        return _measure(args)
    if args.command == "demo":
        from . import demo

        if args.out is not None:
            out = demo.demo(args.out, realistic=not args.fast)
            print(f"wrote {out}; try: agent-tracer show {out} --run loop")
            return 0
        runs = runs_folder(args.runs)
        if args.model:
            print(f"recording one run of the sample agent against {args.model} into {runs}/ (limit $0.25)", flush=True)
            try:
                out, answer = demo.real_run(runs, args.model)
            except (ValueError, PermissionError) as exc:
                print(f"agent-tracer: {exc}", file=sys.stderr)
                return 1
            print(f"  wrote {out}\n  the agent said: {answer}\nsee it with: agent-tracer ui --runs {runs}")
            return 0
        print(f"recording the demo's runs into {runs}/ with a stand-in model (no key, no network)", flush=True)
        if args.live:
            print("the last run, live/, is written slowly: open the viewer now to watch it (agent-tracer ui)", flush=True)
        demo.fill(runs, realistic=not args.fast, live=args.live,
                  on_written=lambda p: print(f"  wrote {p.relative_to(runs) if p.is_relative_to(runs) else p}", flush=True))
        print(f"done; see them with: agent-tracer ui --runs {runs}   or   agent-tracer runs {runs}")
        return 0
    if args.command == "replay":
        from . import replay

        if args.record_demo:
            written = replay.record_demo(args.data / "demo")
            print(f"recorded the demo's runs (stand-in model, fixed clock from {replay.DEMO_CLOCK:%Y-%m-%d %H:%M} UTC) into {args.data / 'demo'}: "
                  f"{len(written)} files")
            return 0
        try:
            written = replay.build(args.data, args.out)
        except (FileExistsError, ValueError) as exc:
            print(f"agent-tracer: {exc}", file=sys.stderr)
            return 1
        pages = sum(p.suffix == ".html" for p in written)
        print(f"wrote {pages} pages and {len(written) - pages} data files to {args.out}; preview: python -m http.server -d {args.out} 8041")
        return 0
    if args.command in ("ui", "serve"):
        from importlib.util import find_spec

        missing = [m for m in ("fastapi", "uvicorn") if find_spec(m) is None]  # the [ui] extra
        if missing:
            print(f"agent-tracer: the viewer needs {' and '.join(missing)}: pip install 'agent-tracer[ui]'", file=sys.stderr)
            return 1
        from .ui import serve

        path = getattr(args, "path", None) or runs_folder(args.runs)
        serve(path, args.host, args.port, getattr(args, "run", None))
        return 0
    if args.command == "budgets":
        from .shared import default_path, read_ledgers

        path = args.file or default_path()
        path = path / "budgets.sqlite" if path.is_dir() else path
        if not path.exists():
            print(f"agent-tracer: no budgets file at {path}; it appears once a run with a SharedBudget makes a call", file=sys.stderr)
            return 1
        print(budgets_table(read_ledgers(path, args.period)))
        return 0
    if args.command == "costs":
        args.runfile = runs_folder(args.runfile)
    folder = Folder(args.runfile)
    if not args.runfile.exists():
        print(f"agent-tracer: {args.runfile} does not exist", file=sys.stderr)
        return 1
    folder.refresh()
    for name, count in folder.bad_lines.items():
        print(f"agent-tracer: skipped {count} line{'s' if count > 1 else ''} of {name} that {'are' if count > 1 else 'is'} not OTLP JSON",
              file=sys.stderr)
    if args.command == "runs":
        print(runs_table(summaries(folder)))
        return 0
    if args.command == "costs":
        from . import spend

        chosen = [r for r in summaries(folder) if (not args.status or r.status == args.status) and (not args.query or r.matches(args.query))]
        groups = spend.breakdown(chosen, args.by)
        print(spend.to_csv(groups, args.by) if args.format == "csv" else spend.table(groups, args.by), end="" if args.format == "csv" else "\n")
        return 0
    try:
        view = view_of(folder, args.run, where=str(args.runfile))
    except RunNotFound as exc:
        print(f"agent-tracer: {exc}", file=sys.stderr)
        return 1
    if args.command == "show":
        print(render(view, collapse=not args.all))
    elif args.command == "timeline":
        from .timeline import write_page

        write_page(view, args.out)
        print(f"wrote {args.out}")
    elif args.command == "would-stop":
        at = stop_point(view, args.usd)
        if at is None:
            print(f"A ${args.usd:.2f} limit would not have stopped this run (it cost {_usd(view.cost)}).")
        else:
            spent = (at.total or 0) - (at.cost or 0)
            print(f"A ${args.usd:.2f} limit would have refused model call {at.step} ({at.name}), with {_usd(spent)} spent.")
    elif args.command == "case":
        print(f"tg import-otel {args.runfile} --case {args.case} --cases {args.cases}   # trace {view.trace_id}")
    return 0


def _measure(args: argparse.Namespace) -> int:
    import json

    from .measure import lost_spans, machine, overhead, runaways

    jobs = {"overhead": lambda: overhead.measure(args.calls, min(1_000, args.calls), args.repeats),
            "runaways": runaways.measure, "lost-spans": lost_spans.measure}
    args.out.mkdir(parents=True, exist_ok=True)
    for name in jobs if args.which == "all" else [args.which]:
        print(f"measuring {name} ...", flush=True)
        result = {"measurement": name, "machine": machine.describe(), "result": jobs[name]()}
        path = args.out / f"{name}.json"
        path.write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
