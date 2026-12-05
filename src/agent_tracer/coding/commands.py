"""The coding-agent commands: `agent-tracer import claude-code [PATH]`, `agent-tracer guard install|uninstall|status|reset`
and `agent-tracer hook claude-code` (what the installed hooks run)."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from . import claude_code, codex, codex_hook, hook, install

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
    """The limits as given, each overridden by AGENT_TRACER_GUARD_<NAME> (or the plugin's option, CLAUDE_PLUGIN_OPTION_<NAME>)
    when that is set (to a number, or to "off")."""
    env = os.environ if env is None else env
    values = {}
    for name, var in GUARD_ENV.items():
        v = getattr(args, name)
        for key in (var, f"CLAUDE_PLUGIN_OPTION_{name.upper()}"):
            if env.get(key, "").strip():
                var = key
                break
        if env.get(var, "").strip():
            raw = env[var].strip().lower()
            v = None if raw in ("off", "none", "0") else (float(raw) if name == "usd" else int(raw))
        values[name] = None if v in (0, 0.0) and name in ("repeats", "depth") else v
    return hook.Limits(warn_api_key=args.warn_api_key, **values)


def add(sub: argparse._SubParsersAction, runs_help: str) -> None:
    im = sub.add_parser("import", help="read a coding agent's sessions into the runs folder: each session a run, each subagent a child run")
    im.add_argument("source", choices=("claude-code", "codex"), help="whose sessions: claude-code (~/.claude/projects) or codex (~/.codex/sessions)")
    im.add_argument("path", type=Path, nargs="?", default=None,
                    help="a folder of sessions or one session file (default: Claude Code: $CLAUDE_CONFIG_DIR/projects, else ~/.claude/projects "
                         "and ~/.config/claude/projects; Codex: $CODEX_HOME/sessions and archived_sessions, else ~/.codex/...)")
    im.add_argument("--out", type=Path, default=None, help=f"where the run files go (default: {runs_help}/claude-code or {runs_help}/codex)")
    im.add_argument("--content", choices=claude_code.CONTENT, default="masked",
                    help="masked (the default): prompts, replies and tool calls kept, with secrets masked; none: no text at all, only figures")
    im.add_argument("--billing", choices=claude_code.BILLING, default="unknown",
                    help="who paid, which the transcripts do not say: plan (a Claude or ChatGPT subscription), api (an API key), local, or unknown")
    im.add_argument("--user", default=None, help="who ran them (default: the user in each project's path)")

    ws = sub.add_parser("waste", help="the waste and loops found in imported coding-agent sessions, added up by kind, with the worst runs")
    ws.add_argument("runfile", type=Path, nargs="?", default=None, help=f"a run file or folder (default: {runs_help})")
    ws.add_argument("--top", type=int, default=10, help="how many runs to list (default 10)")

    li = sub.add_parser("limits", help="how a plan's usage limits were used: each prompt's share of its 5-hour window and week, days that cost more")
    li.add_argument("runfile", type=Path, nargs="?", default=None, help=f"a run file or folder (default: {runs_help})")
    li.add_argument("--snapshots", type=Path, default=None,
                    help="the status line's record of the plan's own figures (default: rate-limits.jsonl in the guard's state folder, if there)")
    li.add_argument("--windows", type=int, default=10, help="how many of the latest 5-hour windows to list (default 10)")
    li.add_argument("--source", choices=("claude-code", "codex"), default=None,
                    help="whose sessions, as they are on different plans (default: the one used most recently)")
    st = sub.add_parser("statusline", help="Claude Code's status line: records the plan's 5-hour and weekly figures for `limits`, prints a short line")
    st.add_argument("--then", default=None, help="run your own status line command with the same input and print its line instead")

    hk = sub.add_parser("hook", help="what the guard's Claude Code or Codex hooks run: one hook event on stdin, the decision on stdout")
    hk.add_argument("agent", choices=install.AGENTS)
    _limit_flags(hk, hook.Limits())

    g = sub.add_parser("guard", help="the guard for Claude Code and Codex sessions: install its hooks, see what each session has spent")
    gs = g.add_subparsers(dest="action", required=True)
    gi = gs.add_parser("install", help="add the guard's hooks to a Claude Code settings file or Codex's hooks.json (shows the change, asks first)")
    gi.add_argument("--agent", choices=install.AGENTS, default="claude-code", help="whose sessions to guard (default claude-code)")
    gi.add_argument("--scope", choices=install.SCOPES, default="user",
                    help="user: ~/.claude/settings.json or ~/.codex/hooks.json (every session; the default); project: .claude/settings.json or "
                         ".codex/hooks.json; local (Claude Code only): .claude/settings.local.json")
    _limit_flags(gi, hook.Limits(usd=20.0))
    gi.add_argument("--statusline", action="store_true",
                    help="also make agent-tracer Claude Code's status line, to record the plan's 5-hour and weekly figures for `agent-tracer limits`")
    gi.add_argument("--yes", action="store_true", help="write it without asking")
    gu = gs.add_parser("uninstall", help="take the guard's hooks out of a Claude Code settings file or Codex's hooks.json (shows the change, asks first)")
    gu.add_argument("--agent", choices=install.AGENTS, default="claude-code")
    gu.add_argument("--scope", choices=install.SCOPES, default="user")
    gu.add_argument("--yes", action="store_true", help="write it without asking")
    gt = gs.add_parser("status", help="what each guarded session has spent, and where the guard acted")
    gt.add_argument("session", nargs="?", help="one session (an id or the start of one)")
    gr = gs.add_parser("reset", help="give a stopped session a fresh budget, counted from now")
    gr.add_argument("session", help="the session id (or the start of one), as the guard's message gives it")


def run_guard(args: argparse.Namespace) -> int:
    if args.command == "hook":
        return (codex_hook if args.agent == "codex" else hook).main([], _limits(args))
    if args.action in ("install", "uninstall"):
        agent = args.agent
        name = "Codex" if agent == "codex" else "Claude Code"
        try:
            path = install.hooks_path(agent, args.scope)
        except ValueError as exc:
            print(exc)
            return 1
        if args.action == "uninstall":
            return install.change(path, lambda s: install.without(s, agent), yes=args.yes)
        limits = _limits(args, env={})
        if install.ephemeral():
            print("This agent-tracer runs from uvx's cache, which uv can clear, and the hook would then stop working. Install it to stay:\n"
                  "  uv tool install git+https://github.com/gb369rtl/agent-tracer\nthen run `agent-tracer guard install` again; or use the plugin.")
            return 1
        depth = limits.depth if agent == "claude-code" else None
        print(f"The guard will limit each {name} session to {limits.words()}"
              + (f", refuse a call repeated {limits.repeats} times with the same result and stop the session if asked again" if limits.repeats else "")
              + (f", cap subagent nesting at {depth}" if depth else "")
              + (", and warn when an API key in the environment can bill a session" if limits.warn_api_key else "") + ".")
        if agent == "codex":
            print("Codex's hooks cannot say which subagent a call came from, so nesting depth is not capped; subagents' spend is counted.")
        print(f"These hooks go in {path} ({args.scope} {'hooks' if agent == 'codex' else 'settings'}):\n")
        try:
            current = install.read(path) or {}
        except (ValueError, OSError):
            current = {}
        theirs = current.get("statusLine") if isinstance(current.get("statusLine"), dict) else None
        statusline = agent == "claude-code" and args.statusline
        if statusline and theirs and install.STATUS not in str(theirs.get("command", "")):
            print(f"You have a status line of your own, which is kept. To record the plan's figures as well, change its command to:\n"
                  f"  {install.command(None)} --then {json.dumps(str(theirs.get('command', '')))}\n")
        done = install.change(path, lambda s: install.with_guard(s, limits, statusline=statusline, agent=agent), yes=args.yes)
        if done == 0 and agent == "codex":
            print("Codex runs a hook only after you have reviewed and trusted it: start Codex and use /hooks to trust these. "
                  "New sessions are then guarded. See what each has spent: agent-tracer guard status. Remove it: agent-tracer guard uninstall --agent codex"
                  + (f" --scope {args.scope}" if args.scope != "user" else "") + ".")
        elif done == 0:
            print("New sessions are guarded; a session already open picks the hooks up when restarted. "
                  "See what each has spent: agent-tracer guard status. Remove it: agent-tracer guard uninstall"
                  + (f" --scope {args.scope}" if args.scope != "user" else "") + ".")
        return done
    roots = [hook.state_dir()] + ([codex_hook.state_dir()] if codex_hook.state_dir() != hook.state_dir() else [])
    found = sorted(((root, p) for root in roots if root.is_dir() for p in root.glob("*.json")), key=lambda rp: rp[1].name)
    found = [(root, p) for root, p in found if p.name not in ("rate-limits.last.json",)]
    if args.session:
        found = [(root, p) for root, p in found if p.stem.startswith(args.session)]
    if not found:
        print(f"No guarded session{' ' + args.session if args.session else ''} in {' or '.join(str(r) for r in roots)}.")
        return 1
    if args.action == "reset":
        if len(found) > 1:
            print(f"{args.session} matches {len(found)} sessions; give more of the id.")
            return 1
        root, path = found[0]
        stater = codex_hook.CodexState if json.loads(path.read_text(encoding="utf-8")).get("agent") == "codex" else hook.State
        with stater(json.loads(path.read_text(encoding="utf-8")).get("session", path.stem), root) as state:
            t = state.totals()
            b = state.data["baseline"]
            state.data["baseline"] = {k: t[k] + b[k] for k in ("usd", "tokens", "steps")}
            state.data.pop("stopped", None)
            state.data["warned"], state.data["streaks"] = [], {}
            state.event("reset", "reset", "by agent-tracer guard reset")
        print(f"Session {state.session}: its limits now count from here, and it is no longer stopped.")
        return 0
    for root, p in sorted(found, key=lambda rp: rp[1].stat().st_mtime):
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or "session" not in data:
            continue
        stater = codex_hook.CodexState if data.get("agent") == "codex" else hook.State
        with stater(data.get("session", p.stem), root) as state:
            t, d = state.totals(), state.data
            acted = [e for e in d["events"] if e["action"] in ("block", "stop")]
            line = f"{state.session}  ${t['usd']:.4f}  {t['tokens']:,} tokens  {t['steps']} model calls" + ("  [codex]" if d.get("agent") == "codex" else "")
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


def run_limits(args: argparse.Namespace, runs_dir: Path) -> int:
    from .. import planuse
    from ..runfiles import Folder
    from ..runview import summaries
    from . import statusline
    from .waste import money

    if args.command == "statusline":
        return statusline.main(args.then)
    folder = Folder(args.runfile if args.runfile is not None else runs_dir)
    folder.refresh()
    runs = summaries(folder)
    traces = folder.traces()
    p = planuse.explain(runs, traces, args.source)
    if not p["windows"]:
        print(f"No coding-agent sessions on a plan (or with billing not recorded) in {folder.path}. Import them first: agent-tracer import claude-code "
              "or agent-tracer import codex")
        return 1
    which = f" ({planuse.NAMES.get(p['source'], p['source'])})" if p["source"] not in ("", "claude-code") else ""
    print(f"{p['runs']} coding-agent runs{which} not billed to an API key. {p['note']}\n")
    import time as _time

    for w in list(reversed(p["windows"]))[: args.windows]:
        start = _time.strftime("%d %b %H:%M", _time.localtime(w["start_ms"] / 1000))
        week = f", {w['week_share'] * 100:.0f}% of its week" if w["week_share"] is not None else ""
        print(f"{start} + 5 h: {money(w['usd'])} API-equivalent, {w['tokens']:,} tokens, {w['prompts']} prompt{'s' if w['prompts'] != 1 else ''}{week}")
        for t in w["top"]:
            share = f"{t['share'] * 100:.0f}%" if t["share"] is not None else "?"
            print(f"  {share:>4}  {money(t['usd'])}  {t['prompt'] or '(no prompt text kept)'}  [{t['run_id'][:8]}]")
    print()
    print("day (UTC)    prompts  API-equivalent  per prompt  cache writes")
    for d in p["days"]:
        flag = f"  <- {'; '.join(f['text'] for f in d['flags'])}" if d["flags"] else ""
        print(f"{d['day']}  {d['prompts']:>7}  {money(d['usd']):>14}  {money(d['usd_per_prompt']):>10}  {d['write_share'] * 100:>11.0f}%{flag}")
    if p["source"] == "codex":
        snaps, found = codex.read_limits(args.snapshots or folder.path)
        snaps_path, kept_by = (found[0] if found else folder.path / codex.LIMITS), "Codex's rollouts"
    else:
        snaps_path, kept_by = args.snapshots or (hook.state_dir() / statusline.LOG), "the status line"
        snaps = statusline.snapshots(snaps_path)
    if snaps:
        use = planuse.window_use(runs, traces, snaps, p["source"] or None)
        print(f"\nWith the plan's own figures ({len(snaps)} records from {kept_by}, {snaps_path}):")
        print("day (UTC)    windows  % of 5-hour windows  API-equivalent  % per dollar")
        for d in use:
            per = f"{d['per_dollar']:.1f}" if d["per_dollar"] is not None else "?"
            print(f"{d['day']}  {d['windows']:>7}  {d['used_percentage']:>19.1f}  {money(d['usd']):>14}  {per:>12}" + (f"  <- {d['flag']}" if d["flag"] else ""))
    elif p["source"] == "codex":
        print("\nThe rollouts imported here carry no rate_limits, so there are no figures of the plan's own to set against these.")
    else:
        print(f"\nFor the plan's own figures (% of each 5-hour window), use `agent-tracer statusline` as Claude Code's status line; "
              f"its record goes to {snaps_path}.")
    return 0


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
    agent = codex if args.source == "codex" else claude_code
    name = "Codex" if args.source == "codex" else "Claude Code"
    defaults = agent.default_roots()
    roots = [args.path] if args.path is not None else [p for p in defaults if p.exists()]
    if not roots:
        where = " or ".join(str(p) for p in defaults)
        print(f"No {name} sessions found: {where} does not exist. Give the folder: agent-tracer import {args.source} PATH")
        return 1
    files: list[tuple[str, str]] = []
    compressed = 0
    for i, root in enumerate(roots):
        if not root.exists():
            print(f"{root} does not exist")
            return 1
        files += [(f"{i}/{fname}" if len(roots) > 1 else fname, text) for fname, text in agent.discover(root)]
        compressed += sum(1 for _ in root.rglob("*.jsonl.zst")) if root.is_dir() else 0
    from .statusline import plan_sessions

    plans = plan_sessions() if args.billing == "unknown" and args.source == "claude-code" else set()
    options = claude_code.Options(content=args.content, billing=args.billing, user=args.user, plan_sessions=plans)
    stats = agent.import_texts(files, options)
    out = args.out if args.out is not None else runs_dir / args.source
    written = claude_code.write_runs(stats, out)
    if args.source == "codex":
        codex.write_limits(stats, out)
    s = stats
    what = "rollout" if args.source == "codex" else "file"
    print(f"Read {len(files)} {what if len(files) == 1 else what + 's'} from {', '.join(str(r) for r in roots)}: {s.runs - s.subagents} session"
          f"{'s' if s.runs - s.subagents != 1 else ''} and {s.subagents} subagent run{'s' if s.subagents != 1 else ''}, "
          f"{s.model_calls:,} model calls, {s.tool_calls:,} tool calls.")
    priced = f"${s.cost:,.4f}" + (" and more not priced" if s.unpriced else "")
    billing = {"plan": " (plan-billed: the API-equivalent price, not a charge)", "api": " (billed to an API key)",
               "local": " (local model, no API cost)", "unknown": " (API-equivalent; which credential paid is not in the transcripts: --billing)"}[args.billing]
    print(f"Cost at API list prices: {priced}{billing}.")
    if plans:
        print(f"Sessions the status line saw on a plan are labelled plan-billed ({len(plans)} known).")
    if args.source == "codex":
        print(f"Counted once: {s.copies} token_count{'s' if s.copies != 1 else ''} repeating figures already counted (or kept in a second copy of a "
              f"session), {s.replays} request{'s' if s.replays != 1 else ''} replayed in a subagent's or fork's rollout.")
        if s.unverified:
            print(f"{s.unverified} fork or subagent rollout{'s' if s.unverified != 1 else ''} had no parent rollout to compare with, so replayed "
                  "requests in them may be counted twice: import the parent's rollout too.")
        if compressed:
            print(f"{compressed} compressed rollout{'s' if compressed != 1 else ''} (.jsonl.zst) not read: decompress them to include them.")
    else:
        print(f"Counted once: {s.copies} response{'s' if s.copies != 1 else ''} copied into a later session's file, {s.replays} replayed in a "
              f"subagent's file; {s.synthetic} error or interruption line{'s' if s.synthetic != 1 else ''} with no usage skipped.")
    if s.unpriced:
        print(f"Not in the price table, so their cost is unknown (never guessed): {', '.join(s.unpriced)}.")
    if args.content == "masked":
        print(f"Masked {s.secrets} secret{'s' if s.secrets != 1 else ''} (keys, tokens, passwords, private keys) in what was kept.")
    if s.bad_lines:
        print(f"{s.bad_lines} line{'s' if s.bad_lines != 1 else ''} could not be read and {'were' if s.bad_lines != 1 else 'was'} skipped.")
    if s.skipped:
        print(f"Not {name} {'rollouts' if args.source == 'codex' else 'transcripts'}, skipped: {', '.join(s.skipped[:5])}{' and more' if len(s.skipped) > 5 else ''}.")
    print(f"Wrote {len(written)} run file{'s' if len(written) != 1 else ''} under {out}. See them: agent-tracer ui --runs {out}")
    return 0
