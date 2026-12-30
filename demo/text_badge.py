def format_badge(label: str = "ready") -> str:
    cleaned = label.strip()
    if not cleaned:
        return "[ready]"
    return f"[{cleaned.lower()}]"
