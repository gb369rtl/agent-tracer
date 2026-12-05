"""A team's rollup with no service: several people's (or one person's several machines') runs folders put into one.

    agent-tracer merge alice/runs bob/runs carol/runs --out team/
    agent-tracer costs team/ --by user          # or --by repo, --by branch, --by day

Every run file's ids come from its content (a session id, a message id, a tool call id: coding/otlp.py), so a run that is
in more than one folder is the same spans, and the viewer and `costs` read it once. Merging therefore only copies the run
files (`*.jsonl`) into one folder, keeping their paths: a file already there with the same bytes is skipped, and one with
the same name and different bytes (the same session imported at two moments) is kept beside it under a name with its
hash, so nothing is overwritten and no span is counted twice. The Codex plan figures (`codex-rate-limits.json`) are
merged by record. The shared budgets file (`budgets.sqlite`) is not merged: it is one machine's ledger.

Who a run is for is in the run (`enduser.id`: the user in the session's path, or `--user` at import), with `repo:` and
`branch:` tags from the folder it ran in; nothing here reads a session transcript or any file but these.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .coding.codex import LIMITS
from .runfiles import Folder
from .runview import summaries


@dataclass
class Merged:
    folders: int = 0
    copied: int = 0  # run files new to the output
    identical: int = 0  # already there, byte for byte
    renamed: int = 0  # a different file of the same name: kept beside it
    runs_in: int = 0  # the runs in the folders, counting one in two folders twice
    runs_out: int = 0  # the runs in the output
    limits: int = 0  # Codex plan figures in the output
    problems: list[str] = field(default_factory=list)


def _files(root: Path) -> list[Path]:
    return [p for p in sorted(root.rglob("*.jsonl")) if p.is_file() and not any(part.startswith(".") for part in p.relative_to(root).parts)]


def merge(sources: list[Path], out: Path) -> Merged:
    """Copy the run files of every folder in `sources` into `out`, each once."""
    out = Path(out)
    result = Merged(folders=len(sources))
    resolved = out.resolve()
    for src in sources:
        if not Path(src).is_dir():
            raise ValueError(f"{src} is not a folder")
        if resolved == Path(src).resolve():
            raise ValueError(f"--out is one of the folders to merge ({src}): give a different folder")
    out.mkdir(parents=True, exist_ok=True)
    limits: dict[tuple[Any, Any], dict[str, Any]] = {}
    for src in map(Path, sources):
        result.runs_in += _count(src)
        for path in _files(src):
            rel = path.relative_to(src)
            data = path.read_bytes()
            dest = out / rel
            if dest.exists():
                if dest.read_bytes() == data:
                    result.identical += 1
                    continue
                dest = dest.with_name(f"{dest.stem}.{hashlib.sha256(data).hexdigest()[:8]}.jsonl")
                if dest.exists():
                    result.identical += 1
                    continue
                result.renamed += 1
            else:
                result.copied += 1
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        for path in sorted(src.rglob(LIMITS)):
            try:
                records = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                result.problems.append(f"{path} could not be read")
                continue
            for r in records if isinstance(records, list) else []:
                if isinstance(r, dict):
                    limits.setdefault((r.get("session"), r.get("ns")), r)
    for path in sorted(out.rglob(LIMITS)):  # what was in the output before
        try:
            for r in json.loads(path.read_text(encoding="utf-8")):
                if isinstance(r, dict):
                    limits.setdefault((r.get("session"), r.get("ns")), r)
        except (OSError, ValueError):
            pass
    if limits:
        target = out / "codex" / LIMITS if not list(out.rglob(LIMITS)) else sorted(out.rglob(LIMITS))[0]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(sorted(limits.values(), key=lambda r: (r.get("ns") or 0, str(r.get("session")))), separators=(",", ":")), encoding="utf-8")
        result.limits = len(limits)
    result.runs_out = _count(out)
    return result


def _count(folder: Path) -> int:
    f = Folder(folder)
    f.refresh()
    return len(summaries(f))


def main(args: Any) -> int:
    try:
        r = merge(args.folders, args.out)
    except ValueError as exc:
        print(f"agent-tracer: {exc}")
        return 1
    print(f"Merged {r.folders} folder{'s' if r.folders != 1 else ''} into {args.out}: {r.copied} run file{'s' if r.copied != 1 else ''} copied, "
          f"{r.identical} already there, {r.renamed} kept beside a different file of the same name.")
    print(f"{r.runs_in} run{'s' if r.runs_in != 1 else ''} in the folders, {r.runs_out} once together"
          + (f" ({r.runs_in - r.runs_out} were in more than one folder)." if r.runs_in > r.runs_out else "."))
    if r.limits:
        print(f"{r.limits} plan figure record{'s' if r.limits != 1 else ''} from Codex's rollouts kept.")
    for p in r.problems:
        print(p)
    print(f"See them: agent-tracer ui --runs {args.out}, or: agent-tracer costs {args.out} --by user")
    return 0
