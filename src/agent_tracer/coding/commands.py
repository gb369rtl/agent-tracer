"""The coding-agent commands: `agent-tracer import claude-code [PATH]`, `agent-tracer guard install|uninstall|status|reset`
and `agent-tracer hook claude-code` (what the installed hooks run)."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from . import claude_code, hook, install

GUARD_ENV = {"usd": "AGENT_TRACER_GUARD_USD", "tokens": "AGENT_TRACER_GUARD_TOKENS", "steps": "AGENT_TRACER_GUARD_STEPS",
             "repeats": "AGENT_TRACER_GUARD_REPEATS", "depth": "AGENT_TRACER_GUARD_DEPTH"}


def _limit_flags(p: argparse.ArgumentParser, defaults: hook.Limits) -> None:
    p.add_argument("--usd", type=float, default=defaults.usd, help=f"dollars per session at API list prices, whoever pays (default: {defaults.usd or 'none'})")
    p.add_argument("--tokens", type=int, default=defaults.tokens, help="tokens per session, every one the API counts: input, cache reads and writes, output")
    p.add_argument("--steps", type=int, default=defaults.steps, help="model calls per session")
    p.add_argument("--repeats", type=int, default=defaults.repeats,
                   help=f"refuse a tool call that got the same result this many times in a row, then stop the session if asked again (default {defaults.repeats}; 0: off)")
    p.add_argument("--depth", type=int, default=defaults.depth, help=f"how deep subagents may nest (default {defaults.depth}; 0: off)")
    p.add_argument("--no-api-key-warning", dest="warn_api_key", action="store_false",
                   help="do not warn at session start when an API key in the environment can bill the session")


def _limits(args: argparse.Namespace, env: dict[str, str] | None = None) -> hook.Limits:
    """The limits as given, each overridden by AGENT_TRACER_GUARD_<NAME> when that is set (to a number, or to "off")."""
    env = os.environ if env is None else env
    values = {}
    for name, var in GUARD_ENV.items():
        v = getattr(args, name)
        if env.get(var, "").strip():
            raw = env[var].strip().lower()
            v = None if raw in ("off", "none", "0") else (float(raw) if name == "usd" else int(raw))
        values[name] = None if v in (0, 0.0) and name in ("repeats", "depth") else v
    return hook.Limits(warn_api_key=args.warn_api_key, **values)


def add(sub: argparse._SubParsersAction, runs_help: str) -> None:
    im = sub.add_parser("import", help="read a coding agent's sessions into the runs folder: each session a run, each subagent a child run")
    im.add_argument("source", choices=("claude-code",), help="whose sessions: claude-code (~/.claude/projects)")
    im.add_argument("path", type=Path, nargs="?", default=None,
                    help="a projects folder, one project's folder, or one transcript (default: $CLAUDE_CONFIG_DIR/projects, else ~/.claude/projects "
                         "and ~/.config/claude/projects)")
    im.add_argument("--out", type=Path, default=None, help=f"where the run files go (default: {runs_help}/claude-code)")
    im.add_argument("--content", choices=claude_code.CONTENT, default="masked",
                    help="masked (the default): prompts, replies and tool calls kept, with secrets masked; none: no text at all, only figures")
    im.add_argument("--billing", choices=claude_code.BILLING, default="unknown",
                    help="who paid, which the transcripts do not say: plan (a Claude subscription), api (an API key), local, or unknown")
    im.add_argument("--user", default=None, help="who ran them (default: the user in each project's path)")

    ws = sub.add_parser("waste", help="the waste and loops found in imported coding-agent sessions, added up by kind, with the worst runs")
    ws.add_argument("runfile", type=Path, nargs="?", default=None, help=f"a run file or folder (default: {runs_help})")
    ws.add_argument("--top", type=int, default=10, help="how many runs to list (default 10)")

    hk = sub.add_parser("hook", help="what the guard's Claude Code hooks run: one hook event on stdin, the decision on stdout")
    hk.add_argument("agent", choices=("claude-code",))
    _limit_flags(hk, hook.Limits())

    g = sub.add_parser("guard", help="the guard for Claude Code sessions: install its hooks, see what each session has spent")
    gs = g.add_subparsers(dest="action", required=True)
    gi = gs.add_parser("install", help="add the guard's hooks to a Claude Code settings file (shows the change, asks first)")
    gi.add_argument("--scope", choices=install.SCOPES, default="user",
                    help="user: ~/.claude/settings.json (every session; the default); project: .claude/settings.json; local: .claude/settings.local.json")
    _limit_flags(gi, hook.Limits(usd=20.0))
    gi.add_argument("--yes", action="store_true", help="write it without asking")
    gu = gs.add_parser("uninstall", help="take the guard's hooks out of a Claude Code settings file (shows the change, asks first)")
    gu.add_argument("--scope", choices=install.SCOPES, default="user")
    gu.add_argument("--yes", action="store_true", help="write it without asking")
    gt = gs.add_parser("status", help="what each guarded session has spent, and where the guard acted")
    gt.add_argument("session", nargs="?", help="one session (an id or the start of one)")
    gr = gs.add_parser("reset", help="give a stopped session a fresh budget, counted from now")
    gr.add_argument("session", help="the session id (or the start of one), as the guard's message gives it")


def run_guard(args: argparse.Namespace) -> int:
    if args.command == "hook":
        return hook.main([], _limits(args))
    if args.action in ("install", "uninstall"):
        path = install.settings_path(args.scope)
        if args.action == "uninstall":
            return install.change(path, install.without, yes=args.yes)
        limits = _limits(args, env={})
        if install.ephemeral():
            print("This agent-tracer runs from uvx's cache, which uv can clear, and the hook would then stop working. Install it to stay:\n"
                  "  uv tool install git+https://github.com/gb369rtl/agent-tracer\nthen run `agent-tracer guard install` again; or use the plugin.")
            return 1
        print(f"The guard will limit each Claude Code session to {limits.words()}"
              + (f", refuse a call repeated {limits.repeats} times with the same result and stop the session if asked again" if limits.repeats else "")
              + (f", cap subagent nesting at {limits.depth}" if limits.depth else "")
              + (", and warn when an API key in the environment can bill a session" if limits.warn_api_key else "") + ".")
        print(f"These hooks go in {path} ({args.scope} settings):\n")
        done = install.change(path, lambda s: install.with_guard(s, limits), yes=args.yes)
        if done == 0:
            print("New sessions are guarded; a session already open picks the hooks up when restarted. "
                  "See what each has spent: agent-tracer guard status. Remove it: agent-tracer guard uninstall"
                  + (f" --scope {args.scope}" if args.scope != "user" else "") + ".")
        return done
    root = hook.state_dir()
    found = sorted(root.glob("*.json")) if root.is_dir() else []
    if args.session:
        found = [p for p in found if p.stem.startswith(args.session)]
    if not found:
        print(f"No guarded session{' ' + args.session if args.session else ''} in {root}.")
        return 1
    if args.action == "reset":
        if len(found) > 1:
            print(f"{args.session} matches {len(found)} sessions; give more of the id.")
            return 1
        with hook.State(json.loads(found[0].read_text(encoding="utf-8")).get("session", found[0].stem), root) as state:
            t = state.totals()
            b = state.data["baseline"]
            state.data["baseline"] = {k: t[k] + b[k] for k in ("usd", "tokens", "steps")}
            state.data.pop("stopped", None)
            state.data["warned"], state.data["streaks"] = [], {}
            state.event("reset", "reset", "by agent-tracer guard reset")
        print(f"Session {state.session}: its limits now count from here, and it is no longer stopped.")
        return 0
    for p in sorted(found, key=lambda p: p.stat().st_mtime):
        with hook.State(json.loads(p.read_text(encoding="utf-8")).get("session", p.stem), root) as state:
            t, d = state.totals(), state.data
            acted = [e for e in d["events"] if e["action"] in ("block", "stop")]
            line = f"{state.session}  ${t['usd']:.4f}  {t['tokens']:,} tokens  {t['steps']} model calls"
            if d["unpriced"]:
                line += f" (not priced: {', '.join(d['unpriced'])})"
            if d.get("stopped"):
                line += f"  STOPPED: {d['stopped']['limit']} {d['stopped']['value']}"
            elif acted:
                line += f"  {len(acted)} refusal{'s' if len(acted) != 1 else ''}"
            if d.get("credentials"):
                line += f"  [{', '.join(d['credentials'])} set at start]"
            print(line)
    return 0


TABLE = {"retry_storm": "retry storms", "loop": "loops", "repeated_reads": "repeated reads", "idle_cache": "idle cache expiry",
         "subagents": "many subagents"}


def run_waste(args: argparse.Namespace, runs_dir: Path) -> int:
    from ..runfiles import Folder
    from ..runview import _findings, summaries
    from ..sums import add_up
    from .waste import money

    folder = Folder(args.runfile if args.runfile is not None else runs_dir)
    folder.refresh()
    roots = {s.trace_id: s for s in folder.spans.values() if s.attrs.get("gen_ai.operation.name") == "invoke_agent"}
    runs = [(r, _findings(roots[r.trace_id].attrs.get("agent_tracer.findings"))) for r in summaries(folder) if r.trace_id in roots]
    found = [(r, f) for r, f in runs if f]
    if not found:
        print(f"No waste or loops found in {len(runs)} run{'s' if len(runs) != 1 else ''} in {folder.path}."
              + ("" if any(r.source for r, _ in runs) else " They are looked for in imported coding-agent sessions: agent-tracer import claude-code."))
        return 0
    total = add_up(r.waste_usd for r, _ in found)
    print(f"{len(found)} of {len(runs)} runs had waste or loops, about {money(total)} where priced.\n")
    by: dict[str, list] = {}
    for _, fs in found:
        for f in fs:
            by.setdefault(str(f.get("kind")), []).append(f)
    for kind, fs in sorted(by.items(), key=lambda kv: -add_up(f["usd"] or 0.0 for f in kv[1])):
        usd = add_up(f["usd"] or 0.0 for f in fs)
        print(f"  {TABLE.get(kind, kind):<20} {len(fs):>4}  {money(usd):>10}  {sum(int(f.get('tokens') or 0) for f in fs):>12,} tokens")
    print()
    for r, fs in sorted(found, key=lambda x: -x[0].waste_usd)[: args.top]:
        print(f"{r.run_id}  {r.agent}  {r.day}  about {money(r.waste_usd)}")
        for f in fs:
            print(f"  · {f.get('text', '')}")
    return 0


def run(args: argparse.Namespace, runs_dir: Path) -> int:
    roots = [args.path] if args.path is not None else [p for p in claude_code.default_roots() if p.exists()]
    if not roots:
        where = " or ".join(str(p) for p in claude_code.default_roots())
        print(f"No Claude Code sessions found: {where} does not exist. Give the folder: agent-tracer import claude-code PATH")
        return 1
    files: list[tuple[str, str]] = []
    for i, root in enumerate(roots):
        if not root.exists():
            print(f"{root} does not exist")
            return 1
        files += [(f"{i}/{name}" if len(roots) > 1 else name, text) for name, text in claude_code.discover(root)]
    stats = claude_code.import_texts(files, claude_code.Options(content=args.content, billing=args.billing, user=args.user))
    out = args.out if args.out is not None else runs_dir / "claude-code"
    written = claude_code.write_runs(stats, out)
    s = stats
    print(f"Read {len(files)} file{'s' if len(files) != 1 else ''} from {', '.join(str(r) for r in roots)}: {s.runs - s.subagents} session"
          f"{'s' if s.runs - s.subagents != 1 else ''} and {s.subagents} subagent run{'s' if s.subagents != 1 else ''}, "
          f"{s.model_calls:,} model calls, {s.tool_calls:,} tool calls.")
    priced = f"${s.cost:,.4f}" + (" and more not priced" if s.unpriced else "")
    billing = {"plan": " (plan-billed: the API-equivalent price, not a charge)", "api": " (billed to an API key)",
               "local": " (local model, no API cost)", "unknown": " (API-equivalent; which credential paid is not in the transcripts: --billing)"}[args.billing]
    print(f"Cost at API list prices: {priced}{billing}.")
    print(f"Counted once: {s.copies} response{'s' if s.copies != 1 else ''} copied into a later session's file, {s.replays} replayed in a "
          f"subagent's file; {s.synthetic} error or interruption line{'s' if s.synthetic != 1 else ''} with no usage skipped.")
    if s.unpriced:
        print(f"Not in the price table, so their cost is unknown (never guessed): {', '.join(s.unpriced)}.")
    if args.content == "masked":
        print(f"Masked {s.secrets} secret{'s' if s.secrets != 1 else ''} (keys, tokens, passwords, private keys) in what was kept.")
    if s.bad_lines:
        print(f"{s.bad_lines} line{'s' if s.bad_lines != 1 else ''} could not be read and {'were' if s.bad_lines != 1 else 'was'} skipped.")
    if s.skipped:
        print(f"Not Claude Code transcripts, skipped: {', '.join(s.skipped[:5])}{' and more' if len(s.skipped) > 5 else ''}.")
    print(f"Wrote {len(written)} run file{'s' if len(written) != 1 else ''} under {out}. See them: agent-tracer ui --runs {out}")
    return 0
