# D:\Python\farsi\answer.py
"""Answer service: one request in, one JSON line out.

The composer's cost grows with the corpus, so the interface runs this as a child
process it can cancel and put a deadline on. A pure greeting never reaches the
composer at all.
"""
from __future__ import annotations

import argparse
import json

from .text import tokens

MAX_SMALLTALK_TOKENS = 4
GREET = frozenset({"سلام", "درود", "سلامم", "هی", "سلامات"})
HOW = frozenset({"خوبی", "چطوری", "چطور", "احوالت", "خبر", "چه"})
THANKS = frozenset({"ممنون", "مرسی", "سپاس", "متشکرم", "تشکر", "ممنونم"})
BYE = frozenset({"خداحافظ", "خدافظ", "بای", "فعلا", "میبینمت"})

REPLIES = {
    "greet": "سلام! آفلاین کار می‌کنم و از آموخته‌های خودم جواب می‌دهم. بگو چه می‌خواهی.",
    "thanks": "خواهش می‌کنم. اگر جای دیگری گیر کردی، بگو.",
    "bye": "خداحافظ. گفت‌وگو همین‌جا می‌ماند تا برگردی.",
}


def smalltalk(text: str) -> str:
    words = tokens(text)
    if not words or len(words) > MAX_SMALLTALK_TOKENS:
        return ""
    seen = set(words)
    if seen <= (GREET | HOW):
        return REPLIES["greet"]
    if seen <= THANKS:
        return REPLIES["thanks"]
    if seen <= BYE:
        return REPLIES["bye"]
    return ""


def run(text: str, *, exclude=(), limit: int = 2) -> dict:
    quick = smalltalk(text)
    if quick:
        return {"ok": True, "kind": "smalltalk", "reply": quick, "report": None}
    # Imported here so the interface process stays light.
    from . import compose, corpus, frames, lexicon, usage

    handles = []
    try:
        tdb = compose.connect()
        cdb = corpus.connect()
        udb = usage.connect()
        ldb = lexicon.connect()
        fdb = frames.connect()
        handles = [tdb, cdb, udb, ldb, fdb]
        report = compose.compose(tdb, cdb, udb, ldb, fdb, str(text),
                                 limit=int(limit), exclude=set(exclude or ()))
        return {"ok": True, "kind": "composed", "reply": "", "report": report}
    except Exception as exc:
        return {"ok": False, "kind": "error", "detail": str(exc)[:400]}
    finally:
        for db in handles:
            try:
                db.close()
            except Exception:
                pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="farsi.answer", description="سرویس پاسخ محلی با خروجی جیسون"
    )
    parser.add_argument("--text", required=True)
    parser.add_argument("--exclude", default="[]")
    parser.add_argument("--limit", type=int, default=2)
    args = parser.parse_args(argv)
    try:
        blocked = json.loads(args.exclude)
        if not isinstance(blocked, list):
            blocked = []
    except ValueError:
        blocked = []
    result = run(args.text, exclude=[str(item) for item in blocked],
                 limit=args.limit)
    print(json.dumps(result, ensure_ascii=False, default=str))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())