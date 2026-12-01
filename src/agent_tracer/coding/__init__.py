"""Coding agents' own sessions (Claude Code, Codex) read as runs, guarded, and served to the user's own AI tools."""

from __future__ import annotations

import json
from datetime import date
from typing import Any

from ..costs import _table
from . import secrets


def tables() -> dict[str, Any]:
    """What the in-browser importer needs, from the one place each is kept: the price table (prices.yaml) and the
    secret patterns (secrets.py)."""
    def plain(v: Any) -> Any:
        if isinstance(v, date):
            return v.isoformat()
        if isinstance(v, dict):
            return {k: plain(x) for k, x in v.items()}
        if isinstance(v, list):
            return [plain(x) for x in v]
        return v

    table = _table(None)
    return {"prices": {"models": plain(table["models"]), "providers": plain(table.get("providers", {}))}, "secrets": secrets.table()}


def tables_js() -> str:
    """tables() as a script the site loads with the page (static/tables.js), so reading a session makes no request."""
    return "window.AgentTracerTables = " + json.dumps(tables(), separators=(",", ":")).replace("</", "<\\/") + ";\n"
