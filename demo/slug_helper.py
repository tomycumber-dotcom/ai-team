def make_slug(text: str = "item") -> str:
    if text is None:
        return "item"
    
    stripped = text.strip()
    if not stripped:
        return "item"
    
    return stripped.lower().replace(" ", "-")
