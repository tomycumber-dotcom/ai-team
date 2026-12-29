def format_badge(label: str = "ready") -> str:
    """
    Formats a label into a badge string.
    Strips whitespace and converts to lowercase.
    Returns "[label]" or "[ready]" if the label is empty.
    """
    stripped = label.strip().lower()
    if not stripped:
        return "[ready]"
    return f"[{stripped}]"
