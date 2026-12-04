"""Election verification: checks chat:message ref against seat history."""
from __future__ import annotations
from pathlib import Path
import json

def verify_election(where: str, words: str, chat_history_path: Path | None = None, *, allow_plaintext: bool = False) -> bool:
    """Verify that `where` (chat:message) exists in seat's history and contains words.
    Fail CLOSED when chat_history_path is None or missing.
    When file is JSON, also checks message is OPERATOR-origin.
    Returns True if verified, False otherwise.
    """
    if not where or not words:
        return False
    if ":" not in where:
        return False
    if chat_history_path is None:
        return False
    if not chat_history_path.exists():
        return False
    try:
        text = chat_history_path.read_text()
        # Try JSON structured check first (operator-origin)
        try:
            data = json.loads(text)
            msgs = data if isinstance(data, list) else data.get("messages", data.get("history", [data]))
            if isinstance(msgs, list):
                chat_id, msg_id = where.split(":", 1)
                for m in msgs:
                    if not isinstance(m, dict):
                        continue
                    mid = str(m.get("message_id", m.get("id", "")))
                    cid = str(m.get("chat_id", m.get("chat", "")))
                    if cid != chat_id or mid != msg_id:
                        # also try single 'where' field
                        if str(m.get("where", "")) != where:
                            continue
                    role = str(m.get("role", m.get("from", m.get("author", "")))).lower()
                    if role not in ("operator", "user"):
                        continue
                    body = str(m.get("text", m.get("body", m.get("content", ""))))
                    if words in body:
                        return True
                return False
        except (json.JSONDecodeError, AttributeError):
            pass
        # Fallback: plain text — only when explicitly allowed (test fixtures); production (JSON) path is fail-closed
        if not allow_plaintext:
            return False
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
