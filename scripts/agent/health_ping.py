def format_team_ping(name: str = "ai-team") -> str:
    """Format team ping string with optional name stripping and default fallback."""
    if not name or not name.strip():
        return "ok:ai-team"
    return f"ok:{name.strip()}"
