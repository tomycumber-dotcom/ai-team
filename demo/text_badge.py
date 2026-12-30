def format_badge(label: str = "ready") -> str:
    if not label or not label.strip():
        return "[ready]"
    return f"[{label.strip().lower()}]"
