"""Tiny isolated badge formatter.

Created only as a fixture to verify the provider pipeline end-to-end
(run-52575553273-1). No other module depends on this file.
"""

from __future__ import annotations

DEFAULT_LABEL = "ready"


def format_badge(label: str = DEFAULT_LABEL) -> str:
    """Return the label as a bracketed badge.

    The label is stripped of leading/trailing whitespace and lowercased.
    An empty or whitespace-only label falls back to ``"[ready]"``.
    """
    normalized = (label or "").strip().lower()
    if not normalized:
        return f"[{DEFAULT_LABEL}]"
    return f"[{normalized}]"
