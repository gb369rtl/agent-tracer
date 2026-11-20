"""agent-tracer: read a recorded run step by step.

    agent-tracer runs RUNFILE                     every run in the file
    agent-tracer show RUNFILE [--run ID] [--all]  the verdict and the ledger
    agent-tracer timeline RUNFILE -o run.html     the timeline page, as one file
    agent-tracer serve RUNFILE [--port 8040]      the timeline page, updating while the run is written
    agent-tracer would-stop RUNFILE --usd 1.00    where a lower dollar limit would have stopped the run
    agent-tracer case RUNFILE --case NAME         the command that turns the run into a trajectory-gate case
    agent-tracer demo [--out runs/demo.jsonl]     record a few runs of the sample agent, offline
    agent-tracer measure overhead|runaways|lost-spans|all [--out results/]   the Stage 7 measurements

RUNFILE is an OTLP JSON Lines file written by JsonLinesExporter, or a directory of them.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .runview import RunView, Step, build, runs_in, stop_point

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
            ms = sum(view.rows[i].ms for i in range(first, last + 1))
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
            f"{view.steps} model calls{steps} · {view.duration_ms / 1000:,.1f} s · {' → '.join(view.models) or 'no model calls'}")


def render(view: RunView, collapse: bool = True) -> str:
    rows = ledger(view, collapse)
    widths = [max(len(COLUMNS[i]), *(len(r[i]) for r in rows)) if rows else len(COLUMNS[i]) for i in range(len(COLUMNS))]
    right = {0, 3, 4, 5, 6, 7}

    def line(cells: list[str]) -> str:
        return "  ".join(c.rjust(widths[i]) if i in right else c.ljust(widths[i]) for i, c in enumerate(cells)).rstrip()

    parts = [header(view), view.verdict]
    if view.compared:
        parts.append(view.compared)
    parts += ["", line(list(COLUMNS)), *(line(r) for r in rows)]
    return "\n".join(parts)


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
    d = sub.add_parser("demo", help="record a few runs of the sample agent, offline, with no key")
    d.add_argument("--out", type=Path, default=Path("runs/demo.jsonl"))
    for name, help_text in (("runs", "list the runs in a run file"), ("show", "print a run's verdict and ledger"),
                            ("timeline", "write the timeline page"), ("serve", "serve the timeline page while the run is written"),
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
        if name == "serve":
            s.add_argument("--port", type=int, default=8040)
        if name == "would-stop":
            s.add_argument("--usd", type=float, required=True)
        if name == "case":
            s.add_argument("--case", required=True)
            s.add_argument("--cases", default="cases/")
    args = p.parse_args(argv)

    if args.command == "measure":
        return _measure(args)
    if args.command == "demo":
        from .demo import demo

        out = demo(args.out)
        print(f"wrote {out}; try: agent-tracer show {out} --run loop")
        return 0
    if args.command == "runs":
        for r in runs_in(args.runfile):
            cost = "?" if r["cost"] is None else f"{r['cost']:.4f}"
            print(f"{r['run_id'] or '-':16}  {r['trace_id']}  {r['agent'] or '-':20}  {r['spans']:5} spans  ${cost:>8}  {r['end_reason']}")
        return 0
    view = build(args.runfile, args.run)
    if args.command == "show":
        print(render(view, collapse=not args.all))
    elif args.command == "timeline":
        from .timeline import write_page

        write_page(view, args.out)
        print(f"wrote {args.out}")
    elif args.command == "serve":
        from .timeline import serve

        serve(args.runfile, args.run, args.port)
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
