# D:\Python\farsi\minds.py
"""A wanderer that proposes and a warden that refuses.

The warden gates on evidence that links a sense to THIS sentence. Internal
coherence alone must never pass a candidate: a self-consistent cluster about the
lion-and-sun emblem says nothing about a leaking tap. Coverage is therefore
strength-weighted, coherence is a multiplier, and a sense whose members literally
contain a sentence word gets full credit for that word.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import time
from pathlib import Path

from agent.config import STATE_DIR, assert_writable, ensure_dirs, get_logger
from agent.errors import AgentError

from .text import tokens

log = get_logger("farsi.minds")

GRAPH = STATE_DIR / "farsi_usage-graph.db"
MORPH = STATE_DIR / "farsi_morph.db"
MINDS = STATE_DIR / "farsi_minds.db"
CORPUS = STATE_DIR / "farsi.db"

MAX_DF_RATIO = 0.02
MEMBER_MAX_DF_RATIO = 0.05
MAX_CONTEXT = 6
POOL = 24
GROUPS = 4
LINK = 0.12
SATURATION = 0.25
LINK_FLOOR = 0.10
SUPPORT_FLOOR = 0.04
FLOOR = 0.10
MARGIN = 0.03
PENALTY_WEIGHT = 0.30

_SCHEMA = """
CREATE TABLE IF NOT EXISTS predictions(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL, text TEXT NOT NULL, focus TEXT, sense TEXT,
    confidence REAL, verdict TEXT, detail TEXT
);
CREATE TABLE IF NOT EXISTS feedback(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    prediction_id INTEGER NOT NULL REFERENCES predictions(id) ON DELETE CASCADE,
    ts REAL NOT NULL, accepted INTEGER NOT NULL, note TEXT
);
CREATE TABLE IF NOT EXISTS weights(
    term TEXT NOT NULL, context TEXT NOT NULL,
    positive INTEGER DEFAULT 0, negative INTEGER DEFAULT 0,
    updated_ts REAL, PRIMARY KEY(term, context)
);
"""


def connect(path: Path | None = None) -> sqlite3.Connection:
    ensure_dirs()
    target = assert_writable(path or MINDS)
    target.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(target))
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript(_SCHEMA)
    return db


def _ro(path: Path) -> sqlite3.Connection:
    if not path.exists():
        raise AgentError(f"پایگاه پیدا نشد: {path}")
    db = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def corpus_docs() -> int:
    db = _ro(CORPUS)
    try:
        return int(db.execute("SELECT COUNT(*) FROM docs").fetchone()[0])
    finally:
        db.close()


def docs_of(gdb: sqlite3.Connection, term: str) -> int:
    row = gdb.execute("SELECT docs FROM terms WHERE term=?", (term,)).fetchone()
    return int(row["docs"]) if row is not None else 0


def resolve(gdb: sqlite3.Connection, mdb: sqlite3.Connection | None,
            word: str) -> str:
    """Similarity instead of exact key matching: fall back to lemma then stem."""
    if docs_of(gdb, word) > 0:
        return word
    if mdb is None:
        return ""
    entry = mdb.execute("SELECT lemma, stem FROM cache WHERE term=?",
                        (word,)).fetchone()
    if entry is None:
        return ""
    for candidate in (entry["lemma"], entry["stem"]):
        if candidate and docs_of(gdb, candidate) > 0:
            return candidate
    return ""


def content_terms(gdb: sqlite3.Connection, mdb: sqlite3.Connection | None,
                  text: str, total: int) -> list[dict]:
    ceiling = max(1, int(total)) * MAX_DF_RATIO
    seen: list[str] = []
    for word in tokens(text):
        key = resolve(gdb, mdb, word)
        if key and key not in seen:
            seen.append(key)
    kept = []
    for key in seen:
        docs = docs_of(gdb, key)
        if docs <= 0 or docs > ceiling:
            continue
        kept.append({"term": key, "docs": docs})
    kept.sort(key=lambda item: (item["docs"], item["term"]))
    return kept[:MAX_CONTEXT]


def edge(gdb: sqlite3.Connection, a: str, b: str) -> float:
    if a == b:
        return 0.0
    row = gdb.execute("SELECT w FROM assoc WHERE a=? AND b=?", (a, b)).fetchone()
    if row is None:
        row = gdb.execute("SELECT w FROM assoc WHERE a=? AND b=?", (b, a)).fetchone()
    return float(row["w"]) if row is not None else 0.0


def groups_for(gdb: sqlite3.Connection, term: str, total: int) -> list[dict]:
    ceiling = max(1, int(total)) * MEMBER_MAX_DF_RATIO
    rows = gdb.execute(
        "SELECT b, w FROM assoc WHERE a=? ORDER BY w DESC LIMIT ?",
        (term, POOL)).fetchall()
    remaining = [(r["b"], float(r["w"])) for r in rows
               if r["b"] != term and 0 < docs_of(gdb, r["b"]) <= ceiling]
    found = []
    while remaining and len(found) < GROUPS:
        seed, seed_w = remaining.pop(0)
        members = [seed]
        kept = []
        for name, weight in remaining:
            if edge(gdb, seed, name) >= LINK * min(seed_w, weight):
                members.append(name)
            else:
                kept.append((name, weight))
        remaining = kept
        found.append({"seed": seed, "members": members})
    return found


def wander(gdb: sqlite3.Connection, mdb: sqlite3.Connection | None,
           text: str, total: int) -> tuple[list[dict], list[dict]]:
    terms = content_terms(gdb, mdb, text, total)
    names = [item["term"] for item in terms]
    candidates = []
    for focus in names:
        others = [name for name in names if name != focus]
        for group in groups_for(gdb, focus, total):
            candidates.append({"focus": focus, "sense": group["seed"],
                               "members": group["members"], "context": others})
    return candidates, terms


def link_of(gdb: sqlite3.Connection, members: list[str], word: str) -> float:
    """A sentence word inside the sense is the strongest evidence there is."""
    if word in members:
        return 1.0
    return max((edge(gdb, member, word) for member in members), default=0.0)


def _penalty(mdb: sqlite3.Connection, term: str, context: str) -> float:
    row = mdb.execute(
        "SELECT positive, negative FROM weights WHERE term=? AND context=?",
        (term, context)).fetchone()
    if row is None:
        return 0.0
    total = int(row["positive"]) + int(row["negative"])
    if total == 0:
        return 0.0
    return PENALTY_WEIGHT * (int(row["negative"]) / (total + 1.0))


def warden(gdb: sqlite3.Connection, mdb: sqlite3.Connection,
           candidates: list[dict], *, link_floor: float = LINK_FLOOR,
           support_floor: float = SUPPORT_FLOOR) -> dict:
    scored = []
    for item in candidates:
        members, context = item["members"], item["context"]
        links = [link_of(gdb, members, word) for word in context]
        support = sum(links) / len(links) if links else 0.0
        strongest = max(links) if links else 0.0
        coverage = (sum(min(1.0, value / SATURATION) for value in links) / len(links)
                    if links else 0.0)
        pairs = [(a, b) for i, a in enumerate(members) for b in members[i + 1:]]
        coherence = (sum(edge(gdb, a, b) for a, b in pairs) / len(pairs)
                     if pairs else 0.0)
        base = 0.6 * support + 0.4 * coverage
        score = max(0.0, base * (0.7 + 0.3 * coherence)
                    - _penalty(mdb, item["focus"], item["sense"]))
        passed = bool(context) and strongest >= link_floor and support >= support_floor
        scored.append({**item, "support": round(support, 4),
                       "strongest": round(strongest, 4),
                       "coverage": round(coverage, 4),
                       "coherence": round(coherence, 4),
                       "score": round(score, 4), "evidence": passed})
    scored.sort(key=lambda item: (-item["score"], item["focus"], item["sense"]))
    if not scored:
        return {"verdict": "insufficient", "reason": "no-candidate", "best": None}
    if not any(item["context"] for item in scored):
        return {"verdict": "ask", "reason": "single-content-word",
                "best": scored[0], "ranked": scored[:5]}
    eligible = [item for item in scored if item["evidence"] and item["score"] >= FLOOR]
    if not eligible:
        return {"verdict": "insufficient", "reason": "no-strong-link",
                "best": scored[0], "ranked": scored[:5]}
    best = eligible[0]
    second = eligible[1]["score"] if len(eligible) > 1 else 0.0
    if best["score"] - second < MARGIN:
        return {"verdict": "ask", "reason": "low-margin",
                "best": best, "ranked": scored[:5]}
    return {"verdict": "answer", "reason": "evidence-ok",
            "best": best, "ranked": scored[:5]}


def think(mdb: sqlite3.Connection, text: str, *, link_floor: float = LINK_FLOOR,
          support_floor: float = SUPPORT_FLOOR) -> dict:
    gdb = _ro(GRAPH)
    morph = _ro(MORPH) if MORPH.exists() else None
    try:
        total = corpus_docs()
        candidates, terms = wander(gdb, morph, text, total)
        result = warden(gdb, mdb, candidates, link_floor=link_floor,
                        support_floor=support_floor)
    finally:
        gdb.close()
        if morph is not None:
            morph.close()
    best = result.get("best") or {}
    cursor = mdb.execute(
        "INSERT INTO predictions(ts, text, focus, sense, confidence, verdict, detail) "
        "VALUES(?,?,?,?,?,?,?)",
        (time.time(), str(text), best.get("focus", ""), best.get("sense", ""),
         float(best.get("score") or 0.0), result["verdict"],
         json.dumps({"reason": result["reason"], "terms": terms},
                    ensure_ascii=False)))
    mdb.commit()
    result["prediction_id"] = int(cursor.lastrowid)
    result["terms"] = terms
    return result


def correct(mdb: sqlite3.Connection, prediction_id: int, *, accepted: bool,
            note: str = "") -> dict:
    row = mdb.execute("SELECT * FROM predictions WHERE id=?",
                      (int(prediction_id),)).fetchone()
    if row is None:
        raise AgentError("پیش‌بینی پیدا نشد")
    mdb.execute(
        "INSERT INTO feedback(prediction_id, ts, accepted, note) VALUES(?,?,?,?)",
        (int(prediction_id), time.time(), 1 if accepted else 0, str(note)))
    term, context = row["focus"], row["sense"]
    if term and context:
        column = "positive" if accepted else "negative"
        mdb.execute(
            f"INSERT INTO weights(term, context, {column}, updated_ts) "
            "VALUES(?,?,1,?) ON CONFLICT(term, context) DO UPDATE SET "
            f"{column}={column}+1, updated_ts=excluded.updated_ts",
            (term, context, time.time()))
    mdb.commit()
    return {"prediction_id": int(prediction_id), "accepted": bool(accepted),
            "term": term, "context": context}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="farsi.minds", description="ولگرد و ناظر با پیش‌بینی و تصحیح"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    ask = sub.add_parser("think", help="سنجش یک جمله")
    ask.add_argument("text")
    ask.add_argument("--link-floor", type=float, default=LINK_FLOOR)
    ask.add_argument("--support-floor", type=float, default=SUPPORT_FLOOR)
    fix = sub.add_parser("correct", help="ثبت درست یا غلط بودن")
    fix.add_argument("prediction_id", type=int)
    fix.add_argument("--yes", action="store_true")
    fix.add_argument("--no", action="store_true")
    fix.add_argument("--note", default="")
    sub.add_parser("stats", help="آمار پیش‌بینی‌ها")
    args = parser.parse_args(argv)

    db = connect()
    try:
        if args.command == "think":
            print(json.dumps(think(db, args.text, link_floor=args.link_floor,
                                   support_floor=args.support_floor),
                             ensure_ascii=False, indent=2))
            return 0
        if args.command == "correct":
            if args.yes == args.no:
                print("یکی از --yes یا --no را بزن.")
                return 1
            print(json.dumps(correct(db, args.prediction_id, accepted=args.yes,
                                     note=args.note), ensure_ascii=False, indent=2))
            return 0
        counts = {table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                  for table in ("predictions", "feedback", "weights")}
        print(json.dumps(counts, ensure_ascii=False, indent=2))
        return 0
    except (AgentError, sqlite3.Error, OSError) as exc:
        print("توقف:", exc)
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())