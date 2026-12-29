"""Minimal badge label formatter (isolated demo module)."""


def format_badge(label: str = "ready") -> str:
    """Normalize ``label`` and wrap it in square brackets.

    Leading/trailing whitespace is stripped, the remaining text is
    lowercased, and an empty or whitespace-only result falls back to
    ``"ready"``.
    """
    normalized = (label or "").strip().lower()
    if not normalized:
        return "[ready]"
    return f"[{normalized}]"
