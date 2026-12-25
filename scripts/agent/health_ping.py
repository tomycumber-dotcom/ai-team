"""
Health ping utility for AI Team workflow verification.
"""

def format_team_ping(name: str = "ai-team") -> str:
    """
    Format a team ping string with stripped name or default.
    """
    cleaned = (name or "").strip()
    return "ok:" + (cleaned or "ai-team")
