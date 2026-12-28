"""Minimal, isolated health-ping helper for AI Team workflow smoke checks.

This module is intentionally dependency-free: it performs no network access,
no file I/O, and reads no environment variables or secrets.
"""

from __future__ import annotations


def format_team_ping(name: str = "ai-team") -> str:
    """Return ``"ok:<name>"`` with surrounding whitespace stripped.

    If ``name`` is empty or whitespace-only (after stripping), the default
    label ``"ai-team"`` is used instead.

    Args:
        name: Optional team or agent label. Defaults to ``"ai-team"``.

    Returns:
        For example ``"ok:demo"`` for ``" demo "`` and ``"ok:ai-team"`` for
        ``""``, ``"   "``, or the default call.
    """
    cleaned = (name or "").strip()
    if not cleaned:
        cleaned = "ai-team"
    return f"ok:{cleaned}"
