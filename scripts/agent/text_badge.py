"""Minimal text badge formatting helper."""


def format_badge(label: str = "ready") -> str:
    """Return ``label`` stripped, lowercased, and wrapped in square brackets.

    An empty or whitespace-only label falls back to ``"[ready]"``.
    """
    cleaned = label.strip().lower()
    if not cleaned:
        cleaned = "ready"
    return f"[{cleaned}]"
