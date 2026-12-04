# D:\Python\farsi\context.py
"""Resolve short follow-ups against the session's own history.

A message like "اونو خلاصه کن" carries no topic of its own, so the composer would
receive an empty subject. The anchor is the last substantial user turn.
"""
from __future__ import annotations

from . import session
from .text import tokens

MAX_SHORT = 6
MIN_ANCHOR_TOKENS = 3
LOOKBACK = 12

ANAPHORA = frozenset({
    "اون", "آن", "ان", "این", "همون", "همان", "او", "وی",
    "اونو", "اینو", "اینها", "آنها", "اونها", "همین",
})
LEADERS = frozenset({
    "چرا", "پس", "خب", "و", "بعد", "باز", "دوباره", "بیشتر", "خلاصه", "چطور",
})


def is_followup(text: str) -> bool:
    words = tokens(text)
    if not words or len(words) > MAX_SHORT:
        return False
    if any(word in ANAPHORA for word in words):
        return True
    return len(words) <= 4 and words[0] in LEADERS


def find_anchor(db, session_id: int, *, lookback: int = LOOKBACK) -> str:
    for item in reversed(session.history(db, session_id, limit=lookback)):
        if item["role"] != "user":
            continue
        if is_followup(item["text"]):
            continue
        if len(tokens(item["text"])) >= MIN_ANCHOR_TOKENS:
            return item["text"]
    return ""


def resolve(db, session_id: int, text: str) -> dict:
    """Call this before storing the new turn, so history excludes it."""
    body = str(text or "").strip()
    result = {"text": body, "anchor": "", "used": False, "reason": "standalone"}
    if not is_followup(body):
        return result
    anchor = find_anchor(db, session_id)
    if not anchor:
        result["reason"] = "no-anchor"
        return result
    result.update({"text": anchor + " " + body, "anchor": anchor,
                   "used": True, "reason": "followup"})
    return result