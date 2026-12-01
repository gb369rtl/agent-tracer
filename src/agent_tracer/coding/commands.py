"""The coding-agent commands: `agent-tracer import claude-code [PATH]` (and, as they are built, the guard and the rest)."""

from __future__ import annotations

import argparse
from pathlib import Path

from . import claude_code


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
