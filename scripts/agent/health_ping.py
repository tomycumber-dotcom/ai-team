\"\"\"Health ping formatting utility for the AI Team orchestration engine.\"\"\"

def format_team_ping(name: str = "ai-team") -> str:
    """Format a health ping string with optional team name."""
    if name is None:
        return "ok:ai-team"
    cleaned = str(name).strip()
    if not cleaned:
        return "ok:ai-team"
    return f"ok:{cleaned}"
