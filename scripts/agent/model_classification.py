"""Canonical model-family classification shared by configuration and preflight."""
from __future__ import annotations

NON_TOOL_MODEL_PATTERNS = (
    "audio", "tts", "whisper", "orpheus", "voice", "transcribe",
    "live-translate", "embedding", "rerank", "guard", "safeguard",
    "pii", "decider",
)


def classify_model(model: str) -> tuple[bool, tuple[str, ...]]:
    """Return whether a model supports the agent tool contract and its safety tags."""
    key = str(model or "").casefold()
    matches = tuple(pattern for pattern in NON_TOOL_MODEL_PATTERNS if pattern in key)
    if not matches:
        return True, ()
    tags = {"non_tool_model", "specialized_inference"}
    if any(marker in key for marker in ("embedding", "rerank")):
        tags.add("retrieval")
    if any(marker in key for marker in (
        "audio", "tts", "whisper", "orpheus", "voice", "transcribe", "live-translate"
    )):
        tags.add("audio")
    if any(marker in key for marker in ("guard", "safeguard", "pii", "decider")):
        tags.add("safety")
    return False, tuple(sorted(tags))
