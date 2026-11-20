"""Maskers: functions that take a piece of content and return what may leave the process.

A masker runs on every message, argument and result before it is attached to a
span, so nothing unmasked reaches the exporter, the spool or a backend. Maskers
keep the structure (keys, list lengths) and replace values, so a masked run can
still be read step by step, and trajectory-gate can still replay it with an
`ignore` or `type` rule on the masked fields.

    Tracer(..., capture=True, masker=chain(drop_keys("password", "card"), redact))
    Tracer(..., capture=True, masker=sizes_only)   # structure and sizes, no text at all
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

Masker = Callable[[Any], Any]

PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("secret", re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_-]{16,}\b|\bAKIA[0-9A-Z]{16}\b|\bgh[pousr]_[A-Za-z0-9]{30,}\b|\bxox[abpr]-[A-Za-z0-9-]{10,}\b")),
    ("bearer", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/-]{16,}=*")),
    ("card", re.compile(r"\b(?:\d[ -]?){13,19}\b")),
    # A phone number needs a leading + or separators, so an order id or a timestamp is left alone.
    ("phone", re.compile(r"(?<![\w+])\+\d{1,3}(?:[ .-]?\(?\d{1,4}\)?){2,4}(?!\w)|(?<!\w)\(?\d{3}\)?[ .-]\d{3}[ .-]\d{4}(?!\w)")),
]
# Patterns are a safety net, not a guarantee: they miss what they were not written for.
# drop_keys on fields known to hold private data is the dependable tool.


def _luhn(digits: str) -> bool:
    total, parity = 0, len(digits) % 2
    for i, ch in enumerate(digits):
        d = int(ch)
        if i % 2 == parity:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def _redact_text(text: str) -> str:
    for label, pattern in PATTERNS:
        def replace(m: re.Match[str], label: str = label) -> str:
            if label == "card":
                digits = re.sub(r"\D", "", m.group(0))
                if not (13 <= len(digits) <= 19 and _luhn(digits)):
                    return m.group(0)  # a long number that is not a card number stays
            return f"[{label}]"

        text = pattern.sub(replace, text)
    return text


def _walk(value: Any, on_text: Callable[[str], Any], on_key: Callable[[str, Any], Any] | None = None) -> Any:
    if isinstance(value, str):
        return on_text(value)
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            replaced = on_key(k, v) if on_key else None
            out[k] = replaced if replaced is not None else _walk(v, on_text, on_key)
        return out
    if isinstance(value, (list, tuple)):
        return [_walk(v, on_text, on_key) for v in value]
    if hasattr(value, "__dataclass_fields__"):
        return _walk(dict(value.__dict__), on_text, on_key)
    return value


def redact(value: Any) -> Any:
    """Replace emails, secrets and tokens, bearer headers, card numbers (Luhn-checked) and phone numbers."""
    return _walk(value, _redact_text)


def drop_keys(*keys: str) -> Masker:
    """Replace the value under any of these keys, at any depth, with "[dropped]"."""
    wanted = {k.lower() for k in keys}
    return lambda value: _walk(value, lambda s: s, lambda k, v: "[dropped]" if str(k).lower() in wanted else None)


def sizes_only(value: Any) -> Any:
    """Keep the structure and replace every string with its length."""
    return _walk(value, lambda s: f"[{len(s)} chars]")


def chain(*maskers: Masker) -> Masker:
    def run(value: Any) -> Any:
        for m in maskers:
            value = m(value)
        return value

    return run
