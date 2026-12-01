"""Secrets masked out of imported coding-agent sessions, before anything is written or shown.

Session transcripts hold what the agent read and ran: `.env` files, `cat ~/.aws/credentials`, tokens pasted into a
prompt. One developer found about 600 secrets in 171 files under `~/.claude/projects/`
(https://dev.to/rentierdigital/i-spent-25-years-avoiding-malware-claude-code-stored-600-of-my-secrets-anyway-3e2j).
So an import masks by default, in every prompt, reply, tool argument and tool result.

The patterns are written once, here, and the in-browser importer (web/sessions.js) is given the same list, so a session
dropped on the site is masked exactly as `agent-tracer import` masks it. They use only what Python's `re` and
JavaScript's RegExp read the same way: ASCII classes (no \\d, \\w, \\s or \\b, whose meanings differ), lookahead and
lookbehind. Each is (label, pattern, flags, keep): `keep` is the capturing group left in place before the mask, such as
the variable's name in `API_KEY=...`, so the text still says what was there.

Patterns are a safety net, not a guarantee: a secret of a shape not listed here is not caught.
"""

from __future__ import annotations

import re
from typing import Any

B = "(?<![A-Za-z0-9_])"  # a word boundary on the left, the same in both languages
E = "(?![A-Za-z0-9_])"  # and on the right
WS = "[ \\t]"

PATTERNS: list[tuple[str, str, str, int]] = [
    ("private-key", "-----BEGIN [A-Z0-9 ]*PRIVATE KEY( BLOCK)?-----[^]*?(-----END [A-Z0-9 ]*PRIVATE KEY( BLOCK)?-----|(?![^]))", "", 0),
    ("anthropic-key", B + "sk-ant-[A-Za-z0-9_-]{20,}", "", 0),
    ("openai-key", B + "sk-(proj-|svcacct-|admin-)?[A-Za-z0-9_-]{20,}", "", 0),
    ("stripe-key", B + "(sk|rk|pk)_(live|test)_[0-9A-Za-z]{16,}", "", 0),
    ("aws-access-key", B + "(AKIA|ASIA)[0-9A-Z]{16}" + E, "", 0),
    ("github-token", B + "(gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{40,})", "", 0),
    ("gitlab-token", B + "glpat-[A-Za-z0-9_-]{20,}", "", 0),
    ("slack-token", B + "xox[abposr]-[A-Za-z0-9-]{10,}", "", 0),
    ("slack-webhook", "https://hooks[.]slack[.]com/services/[A-Za-z0-9/_-]+", "", 0),
    ("google-api-key", B + "AIza[0-9A-Za-z_-]{35}" + E, "", 0),
    ("npm-token", B + "npm_[A-Za-z0-9]{36}" + E, "", 0),
    ("jwt", B + "eyJ[A-Za-z0-9_-]{8,}[.]eyJ[A-Za-z0-9_-]{8,}[.][A-Za-z0-9_-]{8,}", "", 0),
    ("url-password", "(://[^/ \\t\\r\\n:@]+:)[^/ \\t\\r\\n@]+(?=@)", "", 1),
    ("bearer", B + "(bearer" + WS + "+)[A-Za-z0-9._~+/-]{16,}=*", "i", 1),
    # NAME=value, NAME: value, "name": "value", where the name says it is secret and the value has a digit in it
    # (so `token = self.token` in code is left alone; nor is a mask already put in, "[secret:...]")
    ("assignment", "(?<![A-Za-z0-9_\\[])([A-Za-z0-9_.-]*(api_?key|secret|token|passw(or)?d|private_?key|access_?key|credentials?|auth)"
     "[A-Za-z0-9_]*[\"']?" + WS + "*[=:]" + WS + "*[\"']?)(?=[A-Za-z0-9_+/=.~-]*[0-9])[A-Za-z0-9_+/=.~-]{8,}", "i", 1),
]

_COMPILED = [(label, re.compile(pattern.replace("[^]", "[\\s\\S]"), re.ASCII | (re.IGNORECASE if "i" in flags else 0)), keep)
             for label, pattern, flags, keep in PATTERNS]


def table() -> list[dict[str, Any]]:
    """The patterns as the in-browser importer takes them (JavaScript reads `[^]` as any character, newlines included)."""
    return [{"label": label, "pattern": pattern, "flags": flags, "keep": keep} for label, pattern, flags, keep in PATTERNS]


class Masker:
    """Masks secrets in text and counts them, per label."""

    def __init__(self) -> None:
        self.found: dict[str, int] = {}

    @property
    def count(self) -> int:
        return sum(self.found.values())

    def text(self, s: str) -> str:
        for label, rx, keep in _COMPILED:
            def replace(m: re.Match[str], label: str = label, keep: int = keep) -> str:
                self.found[label] = self.found.get(label, 0) + 1
                return (m.group(keep) or "" if keep else "") + f"[secret:{label}]"

            s = rx.sub(replace, s)
        return s

    def value(self, v: Any) -> Any:
        """Every string in a JSON value masked; keys too, since a tool's arguments can be anything."""
        if isinstance(v, str):
            return self.text(v)
        if isinstance(v, list):
            return [self.value(x) for x in v]
        if isinstance(v, dict):
            return {self.text(k): self.value(x) for k, x in v.items()}
        return v
