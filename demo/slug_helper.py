def make_slug(text: str = "item") -> str:
    if not text or not text.strip():
        return "item"
    
    # Remove leading/trailing whitespace, lowercase, and replace internal spaces with hyphens
    slug = text.strip().lower()
    while "  " in slug:
        slug = slug.replace("  ", " ")
    slug = slug.replace(" ", "-")
    
    return slug
