# D:\Python\farsi\router.py
"""Command router: one request in, a standard step plan out.

This layer decides and never executes. Web cues outrank file cues, otherwise a
request like "search Google and save to a file" is previewed as a local file
search while the executor actually runs a web recipe. A misleading preview is
worse than none, so the member named here must match what will really run.
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
from pathlib import Path

from agent.config import STATE_DIR, ensure_dirs, get_logger
from agent.errors import AgentError

from . import bus
from .text import tokens

log = get_logger("farsi.router")

INDEX = STATE_DIR / "index.db"
GRAPH = STATE_DIR / "farsi_usage-graph.db"
CORPUS = STATE_DIR / "farsi.db"
MIN_QUERY_TERM = 3
DEFAULT_LIMIT = 20
QUERY_MAX_DF_RATIO = 0.02
FALLBACK_DOCS = 200135

_DF_CACHE: dict[str, int] = {}
_TOTAL_CACHE: dict[str, int] = {}

SPLIT = re.compile(r"[;؛]|\s+سپس\s+|\s+و\s+بعد\s+|\s+بعد\s+")

WEB_CUES = frozenset({"گوگل", "وب", "سایت", "اینترنت", "آنلاین", "سرچ"})
NOTE_CUES = frozenset({"یادداشت", "ثبت"})
FILE_NOUNS = frozenset({"فایل", "پوشه", "سند", "کتاب", "عکس"})
FILE_VERBS = frozenset({"پیدا", "جستجو", "بگرد", "فهرست", "لیست"})
SENSE_CUES = frozenset({"معنی", "معنای", "یعنی", "تفاوت", "فرق"})
CODE_CUES = frozenset({"کد", "برنامه", "پایتون", "اسکریپت", "تابع"})

# Imperatives and colloquial particles are a closed grammatical class, so an
# explicit list is right here, unlike content words which need frequency.
COMMAND_WORDS = frozenset({
    "برو", "بیا", "کن", "بکن", "بگو", "بده", "بگیر", "بگرد", "بنویس", "بساز",
    "توی", "تو", "داخل", "یه", "یک", "رو", "را", "از", "به", "و", "من", "اون",
})

MEMBERS = {
    "talk": {"member": "farsi", "invoke": "farsi.answer"},
    "sense": {"member": "farsi", "invoke": "farsi.minds"},
    "find_files": {"member": "agent", "invoke": "index.fts"},
    "web_research": {"member": "orchestra", "invoke": "orchestra.run"},
    "note": {"member": "orchestra", "invoke": "orchestra.run"},
}


def split_clauses(text: str) -> list[str]:
    parts = [part.strip() for part in SPLIT.split(str(text or ""))]
    return [part for part in parts if part]


def classify(clause: str) -> tuple[str, list[str]]:
    words = set(tokens(clause))
    web = sorted(words & WEB_CUES)
    if web:
        return "web_research", web + sorted(words & NOTE_CUES)
    sense = sorted(words & SENSE_CUES)
    if sense:
        return "sense", sense
    nouns = sorted(words & FILE_NOUNS)
    verbs = sorted(words & FILE_VERBS)
    if nouns and verbs:
        return "find_files", nouns + verbs
    note = sorted(words & NOTE_CUES)
    if note:
        return "note", note
    code = sorted(words & CODE_CUES)
    if code:
        return "code", code
    return "talk", []


def _corpus_docs() -> int:
    if "total" in _TOTAL_CACHE:
        return _TOTAL_CACHE["total"]
    value = FALLBACK_DOCS
    if CORPUS.exists():
        db = sqlite3.connect(f"file:{CORPUS.as_posix()}?mode=ro", uri=True)
        try:
            value = int(db.execute("SELECT COUNT(*) FROM docs").fetchone()[0])
        except sqlite3.Error:
            value = FALLBACK_DOCS
        finally:
            db.close()
    _TOTAL_CACHE["total"] = value or FALLBACK_DOCS
    return _TOTAL_CACHE["total"]


def _docs_of(word: str) -> int:
    if word in _DF_CACHE:
        return _DF_CACHE[word]
    value = 0
    if GRAPH.exists():
        db = sqlite3.connect(f"file:{GRAPH.as_posix()}?mode=ro", uri=True)
        try:
            row = db.execute("SELECT docs FROM terms WHERE term=?", (word,)).fetchone()
            value = int(row[0]) if row is not None else 0
        except sqlite3.Error:
            value = 0
        finally:
            db.close()
    _DF_CACHE[word] = value
    return value


def query_terms(clause: str, cues: list[str]) -> list[str]:
    """High-document-frequency fragments like های match everything and drown
    the real terms, so they are dropped by frequency, not by a hand list."""
    blocked = set(cues) | FILE_NOUNS | FILE_VERBS | COMMAND_WORDS | WEB_CUES
    ceiling = _corpus_docs() * QUERY_MAX_DF_RATIO
    kept: list[str] = []
    for word in tokens(clause):
        if len(word) < MIN_QUERY_TERM or word in blocked or word in kept:
            continue
        if _docs_of(word) > ceiling:
            continue
        kept.append(word)
    return kept


def fts_query(words: list[str]) -> str:
    safe = [word.replace('"', '""') for word in words if word]
    return " OR ".join(f'"{word}"' for word in safe)


def plan(text: str) -> dict:
    clauses = split_clauses(text)
    if not clauses:
        return {"verdict": "empty", "reason": "no-text", "steps": [],
                "unsupported": [], "clauses": []}
    steps = []
    unsupported = []
    for index, clause in enumerate(clauses, start=1):
        kind, cues = classify(clause)
        target = MEMBERS.get(kind)
        if target is None:
            unsupported.append({"clause": clause, "kind": kind, "cues": cues})
            continue
        args: dict = {"text": clause}
        if kind == "find_files":
            terms = query_terms(clause, cues)
            args = {"text": clause, "terms": terms, "query": fts_query(terms)}
        steps.append({"id": index, "kind": kind, "member": target["member"],
                      "invoke": target["invoke"], "args": args, "cues": cues})
    if unsupported and not steps:
        verdict, reason = "unsupported", "no-registered-member"
    elif unsupported:
        verdict, reason = "partial", "some-steps-unsupported"
    else:
        verdict, reason = "routed", "ok"
    return {"verdict": verdict, "reason": reason, "steps": steps,
            "unsupported": unsupported, "clauses": clauses}


def envelope(text: str) -> dict:
    result = plan(text)
    message = bus.new_message("ui", "farsi", "plan", payload=result)
    bus.guard(message)
    return {"message_id": message["id"], "trace_id": message["trace_id"],
            "plan": result}


def search(query: str, limit: int = DEFAULT_LIMIT) -> dict:
    if not query.strip():
        return {"query": query, "hits": [], "reason": "empty-query"}
    if not INDEX.exists():
        raise AgentError(f"فهرست جست‌وجو پیدا نشد: {INDEX}")
    db = sqlite3.connect(f"file:{INDEX.as_posix()}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    try:
        rows = db.execute(
            "SELECT path, name FROM fts WHERE fts MATCH ? ORDER BY rank LIMIT ?",
            (query, int(limit))).fetchall()
        return {"query": query, "hits": [dict(row) for row in rows],
                "reason": "ok" if rows else "no-match"}
    except sqlite3.OperationalError as exc:
        raise AgentError(f"پرس‌وجوی جست‌وجو نامعتبر است: {exc}") from exc
    finally:
        db.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="farsi.router", description="فرمان‌رو با خروجی استاندارد"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    route = sub.add_parser("plan", help="نقشهٔ مراحل یک درخواست")
    route.add_argument("text")
    route.add_argument("--run-search", action="store_true",
                       help="اجرای فقط‌خواندنیِ مرحلهٔ جست‌وجوی فایل")
    route.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    look = sub.add_parser("search", help="جست‌وجوی فایل در فهرست")
    look.add_argument("words")
    look.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    args = parser.parse_args(argv)

    ensure_dirs()
    try:
        if args.command == "plan":
            result = envelope(args.text)
            if args.run_search:
                for step in result["plan"]["steps"]:
                    if step["kind"] == "find_files":
                        step["result"] = search(step["args"]["query"], args.limit)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        terms = query_terms(args.words, [])
        print(json.dumps(search(fts_query(terms), args.limit),
                         ensure_ascii=False, indent=2))
        return 0
    except (AgentError, sqlite3.Error, OSError) as exc:
        print("توقف:", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())