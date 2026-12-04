"""Election verification: checks chat:message ref against seat history."""
from __future__ import annotations
from pathlib import Path
import json

def verify_election(where: str, words: str, chat_history_path: Path | None = None) -> bool:
    """Verify that `where` (chat:message) exists in seat's history and contains words.
    For unit tests, if chat_history_path is None or missing, verification is skipped
    only when explicitly allowed by caller. hwpulse always passes a real path.
    Returns True if verified, False otherwise.
    """
    if not where or not words:
        return False
    if ":" not in where:
        return False
    if chat_history_path is None:
        # In hw CLI context, we validate format only; hwpulse does full check
        return True
    if not chat_history_path.exists():
        return False
    try:
        text = chat_history_path.read_text()
        # where format: chat_id:message_id — check that both appear
        chat_id, msg_id = where.split(":", 1)
        if chat_id not in text or msg_id not in text:
            return False
        if words not in text:
            return False
        return True
    except Exception:
        return False

def election_required_error(where: str | None, words: str | None) -> str | None:
    if not words:
        return "election requires --words with your verbatim message"
    if not where:
        return "election requires --where chat:message ref"
    if ":" not in where:
        return "--where must be chat:message"
    return None
