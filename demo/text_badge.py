def format_badge(label: str = "ready") -> str:
    """Format a label into a badge string.
    Removes surrounding whitespace, converts to lowercase, and wraps in brackets.
    Returns '[ready]' if the label is empty or whitespace only.
    """
    normalized = label.strip().lower()
    if not normalized:
        return "[ready]"
    return f"[{normalized}]"
