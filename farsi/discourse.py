# D:\Python\farsi\discourse.py
"""Multi-clause skeletons: condition, contrast, sequence, cause, addition.

Sentence-level role frames say who did what; they do not say how two clauses
relate. This layer extracts that relation and mines reusable patterns from the
corpus. Connectives are a closed grammatical class, so an explicit list is
appropriate here, unlike content words which must be derived from frequency.
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import time
from pathlib import Path

from agent.config import STATE_DIR, assert_writable, ensure_dirs, get_logger
from agent.errors import AgentError

from .text import normalize, sentences, tokens

log = get_logger("farsi.discourse")

CORPUS = STATE_DIR / "farsi.db"
GRAPH = STATE_DIR / "farsi_usage-graph.db"
DISCOURSE = STATE_DIR / "farsi_discourse.db"

MAX_DF_RATIO = 0.02
MIN_SIDE_TOKENS = 2
MIN_TERM = 3
DEFAULT_BATCH = 2000
DEFAULT_BUDGET = 300.0
VM_OPCODES = 20000

OPENERS = {"اگر": "condition", "چنانچه": "condition", "هرگاه": "condition",
           "هر گاه": "condition", "در صورتی که": "condition"}
CONSEQUENCE = ("آنگاه", "آن گاه", "آنگاه", "آنوقت", "پس", "بنابراین",
               "در نتیجه", "لذا")
SINGLES = {
    "اما": "contrast", "ولی": "contrast", "لیکن": "contrast",
    "اگرچه": "contrast", "هرچند": "contrast", "با این حال": "contrast",
    "سپس": "sequence", "بعد": "sequence", "بعدا": "sequence",
    "ابتدا": "sequence", "نخست": "sequence", "سرانجام": "sequence",
    "در ادامه": "sequence",
    "چون": "cause", "زیرا": "cause", "چرا که": "cause",
    "همچنین": "addition", "علاوه بر این": "addition", "ضمنا": "addition",
}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS patterns(
    key TEXT PRIMARY KEY, relation TEXT NOT NULL, connective TEXT NOT NULL,
    paired TEXT NOT NULL DEFAULT '', n REAL DEFAULT 0,
    example TEXT, example_doc INTEGER,
    first_doc INTEGER, last_doc INTEGER, updated_ts REAL);
CREATE TABLE IF NOT EXISTS pattern_terms(
    key TEXT NOT NULL, side TEXT NOT NULL, term TEXT NOT NULL, n REAL DEFAULT 0,
    PRIMARY KEY(key, side, term));
CREATE INDEX IF NOT EXISTS idx_pattern_terms_term ON pattern_terms(term);
CREATE INDEX IF NOT EXISTS idx_patterns_relation ON patterns(relation, n DESC);
CREATE TABLE IF NOT EXISTS meta(mkey TEXT PRIMARY KEY, mvalue TEXT);
"""


def _norm_key(value: str) -> str:
    return normalize(value)


_OPENERS = {_norm_key(k): v for k, v in OPENERS.items()}
_CONSEQUENCE = tuple(_norm_key(k) for k in CONSEQUENCE)
_SINGLES = {_norm_key(k): v for k, v in SINGLES.items()}
_ALL_WORDS = set(_OPENERS) | set(_CONSEQUENCE) | set(_SINGLES)
_NO_FROM = {"پس", "بعد"}


def _pattern(surface: str) -> re.Pattern:
    body = r"\s+".join(re.escape(part) for part in surface.split())
    tail = r"(?!\s+از)" if surface in _NO_FROM else ""
    return re.compile(r"(?<!\w)" + body + r"(?!\w)" + tail)


_MATCHERS = sorted(
    [(surface, _pattern(surface)) for surface in _ALL_WORDS],
    key=lambda item: -len(item[0]))


def connect(path: Path | None = None) -> sqlite3.Connection:
    ensure_dirs()
    target = assert_writable(path or DISCOURSE)
    target.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(target))
    db.row_factory = sqlite3.Row
    db.executescript(_SCHEMA)
    return db


def _ro(path: Path) -> sqlite3.Connection:
    if not path.exists():
        raise AgentError(f"پایگاه پیدا نشد: {path}")
    db = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def _budget(db: sqlite3.Connection, seconds: float) -> None:
    started = time.monotonic()

    def tick() -> int:
        return 1 if time.monotonic() - started > seconds else 0

    db.set_progress_handler(tick, VM_OPCODES)


def relations(text: str) -> list[dict]:
    """Find how clauses relate. پس only counts as a consequence when an
    opener precedes it, otherwise پس از would be read as a result."""
    body = normalize(text)
    if not body:
        return []
    found: list[dict] = []
    opener = None
    for surface, matcher in _MATCHERS:
        if surface not in _OPENERS:
            continue
        match = matcher.search(body)
        if match and (opener is None or match.start() < opener[1]):
            opener = (surface, match.start(), match.end())
    if opener is not None:
        surface, _start, head_end = opener
        tail = None
        for candidate in _CONSEQUENCE:
            match = _pattern(candidate).search(body, head_end)
            if match and (tail is None or match.start() < tail[1]):
                tail = (candidate, match.start(), match.end())
        if tail is not None:
            left = body[head_end:tail[1]].strip()
            right = body[tail[2]:].strip()
            if len(tokens(left)) >= MIN_SIDE_TOKENS and len(tokens(right)) >= MIN_SIDE_TOKENS:
                found.append({"relation": _OPENERS[surface], "connective": surface,
                              "paired": tail[0], "left": left, "right": right})
            return found
    for surface, matcher in _MATCHERS:
        if surface not in _SINGLES:
            continue
        for match in matcher.finditer(body):
            left = body[:match.start()].strip()
            right = body[match.end():].strip()
            if len(tokens(left)) < MIN_SIDE_TOKENS or len(tokens(right)) < MIN_SIDE_TOKENS:
                continue
            found.append({"relation": _SINGLES[surface], "connective": surface,
                          "paired": "", "left": left, "right": right})
    return found


def side_terms(clause: str, docs_of) -> list[str]:
    kept: list[str] = []
    ceiling = docs_of("__ceiling__")
    for word in tokens(clause):
        if len(word) < MIN_TERM or word in _ALL_WORDS or word in kept:
            continue
        value = docs_of(word)
        if value is not None and value > ceiling:
            continue
        kept.append(word)
    return kept


def _df_reader(total: int):
    cache: dict[str, int] = {"__ceiling__": int(max(1, total) * MAX_DF_RATIO)}
    db = _ro(GRAPH) if GRAPH.exists() else None

    def read(word: str):
        if word in cache:
            return cache[word]
        if db is None:
            return None
        row = db.execute("SELECT docs FROM terms WHERE term=?", (word,)).fetchone()
        value = int(row["docs"]) if row is not None else 0
        cache[word] = value
        return value

    return read, db


def _meta_get(db: sqlite3.Connection, key: str, default: str = "") -> str:
    row = db.execute("SELECT mvalue FROM meta WHERE mkey=?", (key,)).fetchone()
    return row["mvalue"] if row is not None else default


def _meta_set(db: sqlite3.Connection, key: str, value: str) -> None:
    db.execute("INSERT INTO meta(mkey, mvalue) VALUES(?,?) "
               "ON CONFLICT(mkey) DO UPDATE SET mvalue=excluded.mvalue",
               (key, str(value)))


def _record(db: sqlite3.Connection, item: dict, doc_id: int, raw: str,
            read) -> None:
    key = f"{item['relation']}|{item['connective']}|{item['paired'] or '-'}"
    now = time.time()
    db.execute(
        "INSERT INTO patterns(key, relation, connective, paired, n, example, "
        "example_doc, first_doc, last_doc, updated_ts) VALUES(?,?,?,?,1,?,?,?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET n=n+1, last_doc=excluded.last_doc, "
        "updated_ts=excluded.updated_ts",
        (key, item["relation"], item["connective"], item["paired"],
         raw[:400], doc_id, doc_id, doc_id, now))
    for side in ("left", "right"):
        for word in side_terms(item[side], read):
            db.execute(
                "INSERT INTO pattern_terms(key, side, term, n) VALUES(?,?,?,1) "
                "ON CONFLICT(key, side, term) DO UPDATE SET n=n+1",
                (key, side, word))


def mine(*, limit: int, budget: float, reset: bool) -> dict:
    started = time.time()
    db = connect()
    corpus = _ro(CORPUS)
    total = int(corpus.execute("SELECT COUNT(*) FROM docs").fetchone()[0])
    read, graph = _df_reader(total)
    seen = kept = 0
    cursor = int(_meta_get(db, "last_doc", "0") or 0)
    try:
        if reset:
            db.execute("DELETE FROM patterns")
            db.execute("DELETE FROM pattern_terms")
            _meta_set(db, "last_doc", "0")
            db.commit()
            cursor = 0
        _budget(corpus, budget)
        while seen < int(limit):
            rows = corpus.execute(
                "SELECT id, raw FROM docs WHERE id > ? ORDER BY id LIMIT ?",
                (cursor, min(DEFAULT_BATCH, int(limit) - seen))).fetchall()
            if not rows:
                break
            # Records and cursor commit together, so an interrupted budget
            # cannot leave the cursor behind the counted patterns.
            for row in rows:
                cursor = int(row["id"])
                seen += 1
                for sentence in sentences(row["raw"]):
                    for item in relations(sentence):
                        _record(db, item, cursor, sentence, read)
                        kept += 1
            _meta_set(db, "last_doc", str(cursor))
            db.commit()
            print(f"  سند {cursor} | رابطه‌ها {kept} | "
                  f"{round(time.time() - started, 1)} ثانیه")
        return {"docs_seen": seen, "relations": kept, "last_doc": cursor,
                "seconds": round(time.time() - started, 1)}
    except sqlite3.OperationalError as exc:
        db.rollback()
        return {"docs_seen": seen, "relations": kept,
                "last_doc": int(_meta_get(db, "last_doc", "0") or 0),
                "stopped": str(exc), "seconds": round(time.time() - started, 1)}
    finally:
        corpus.set_progress_handler(None, 0)
        corpus.close()
        if graph is not None:
            graph.close()
        db.close()


def stats() -> dict:
    db = connect()
    try:
        rows = db.execute(
            "SELECT relation, COUNT(*) AS kinds, SUM(n) AS total FROM patterns "
            "GROUP BY relation ORDER BY total DESC").fetchall()
        return {"relations": [dict(row) for row in rows],
                "terms": db.execute("SELECT COUNT(*) FROM pattern_terms").fetchone()[0],
                "last_doc": _meta_get(db, "last_doc", "0")}
    finally:
        db.close()


def show(relation: str, limit: int) -> list[dict]:
    db = connect()
    try:
        rows = db.execute(
            "SELECT key, connective, paired, n, example FROM patterns "
            "WHERE relation=? ORDER BY n DESC LIMIT ?",
            (relation, int(limit))).fetchall()
        return [dict(row) for row in rows]
    finally:
        db.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="farsi.discourse", description="اسکلت‌های چندجمله‌ای"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("mine", help="استخراج الگو از پیکره")
    run.add_argument("--limit", type=int, default=20000)
    run.add_argument("--budget", type=float, default=DEFAULT_BUDGET)
    run.add_argument("--reset", action="store_true")
    run.add_argument("--yes", action="store_true")
    sub.add_parser("stats", help="آمار رابطه‌ها")
    look = sub.add_parser("show", help="الگوهای یک رابطه")
    look.add_argument("relation")
    look.add_argument("--limit", type=int, default=10)
    parse = sub.add_parser("parse", help="رابطه‌های یک جمله")
    parse.add_argument("text")
    args = parser.parse_args(argv)

    try:
        if args.command == "mine":
            if not args.yes:
                print("این کار الگو استخراج می‌کند و پیکره را تغییر نمی‌دهد. --yes بزن.")
                return 0
            print(json.dumps(mine(limit=args.limit, budget=args.budget,
                                  reset=args.reset), ensure_ascii=False, indent=2))
            return 0
        if args.command == "stats":
            print(json.dumps(stats(), ensure_ascii=False, indent=2))
            return 0
        if args.command == "show":
            print(json.dumps(show(args.relation, args.limit),
                             ensure_ascii=False, indent=2))
            return 0
        print(json.dumps(relations(args.text), ensure_ascii=False, indent=2))
        return 0
    except (AgentError, sqlite3.Error, OSError) as exc:
        print("توقف:", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())