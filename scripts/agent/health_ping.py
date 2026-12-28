def format_team_ping(name: str = "ai-team") -> str:
    stripped = name.strip()
    return f"ok:{stripped if stripped else 'ai-team'}"
