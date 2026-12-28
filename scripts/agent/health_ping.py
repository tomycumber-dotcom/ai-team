"""Minimal, isolated health-ping helper for the AI Team workflow smoke test.

Standard library only. No side effects, no I/O, no module-level execution.
"""

from __future__ import annotations

DEFAULT_TEAM_NAME = "ai-team"


def format_team_ping(name: str = DEFAULT_TEAM_NAME) -> str:
    """Return ``ok:<name>`` after stripping surrounding whitespace.

    An empty or whitespace-only ``name`` falls back to ``ai-team``.
    """
    cleaned = (name or "").strip()
    if not cleaned:
        cleaned = DEFAULT_TEAM_NAME
    return f"ok:{cleaned}"
