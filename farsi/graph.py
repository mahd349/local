# D:\Python\farsi\graph.py
"""Association graph with rare-event damping.

Plain PMI inflates rare coincidences: a verb form seen three times can outrank a
solid everyday collocation. Context-distribution smoothing, normalisation and a
count-reliability factor together keep genuine associations on top. Self edges
are dropped because a word co-occurring with itself in one window says nothing.
"""
from __future__ import annotations

import argparse
import json
import math
import sqlite3
import time
from pathlib import Path

from agent.config import STATE_DIR, assert_writable, ensure_dirs, get_logger
from agent.errors import AgentError

from .dbfiles import move_aside

log = get_logger("farsi.graph")

SOURCE = STATE_DIR / "farsi_usage-old.db"
TARGET = STATE_DIR / "farsi_usage-graph.db"
CORPUS = STATE_DIR / "farsi.db"

MAX_DF_RATIO = 0.20
DEFAULT_KEEP = 64
DEFAULT_MIN_PAIR = 2.0
ALPHA = 0.75
RELIABILITY_K = 5.0
GROUP_CAP = 4096
DEFAULT_BUDGET = 900.0
BATCH = 20000
VM_OPCODES = 20000

_SCHEMA = """
CREATE TABLE IF NOT EXISTS terms(
    term TEXT PRIMARY KEY, freq REAL, docs INTEGER, updated_ts REAL);
CREATE TABLE IF NOT EXISTS pairs(a TEXT, b TEXT, n REAL, PRIMARY KEY(a,b));
CREATE TABLE IF NOT EXISTS assoc(a TEXT, b TEXT, w REAL, n REAL, PRIMARY KEY(a,b));
CREATE TABLE IF NOT EXISTS grams(prev TEXT, nxt TEXT, n REAL, PRIMARY KEY(prev,nxt));
CREATE TABLE IF NOT EXISTS phrases(
    phrase TEXT PRIMARY KEY, n REAL, npmi REAL, updated_ts REAL);
CREATE TABLE IF NOT EXISTS meta(mkey TEXT PRIMARY KEY, mvalue TEXT);
"""
_INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_pairs_a ON pairs(a, n DESC)",
    "CREATE INDEX IF NOT EXISTS idx_pairs_b ON pairs(b, n DESC)",
    "CREATE INDEX IF NOT EXISTS idx_assoc_a ON assoc(a, w DESC)",
    "CREATE INDEX IF NOT EXISTS idx_assoc_b ON assoc(b, w DESC)",
    "CREATE INDEX IF NOT EXISTS idx_grams_prev ON grams(prev, n DESC)",
)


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


def corpus_docs() -> int:
    db = _ro(CORPUS)
    try:
        return int(db.execute("SELECT COUNT(*) FROM docs").fetchone()[0])
    finally:
        db.close()


def load_terms(db: sqlite3.Connection) -> dict[str, tuple[float, int]]:
    return {row["term"]: (float(row["freq"]), int(row["docs"]))
            for row in db.execute("SELECT term, freq, docs FROM terms")}


def load_totals(db: sqlite3.Connection) -> dict:
    row = db.execute("SELECT mvalue FROM meta WHERE mkey='totals'").fetchone()
    if row is None:
        raise AgentError("آمار پیکره در جدول meta نیست")
    try:
        totals = json.loads(row["mvalue"])
    except ValueError as exc:
        raise AgentError("آمار پیکره خوانده نشد") from exc
    if float(totals.get("tokens", 0)) <= 0 or float(totals.get("windows", 0)) <= 0:
        raise AgentError("آمار پیکره ناقص است")
    return totals


def smoothed_mass(terms: dict, alpha: float = ALPHA) -> float:
    return sum(freq ** alpha for freq, _docs in terms.values() if freq > 0)


def association(joint: float, freq_a: float, freq_b: float, totals: dict,
                mass: float, *, alpha: float = ALPHA,
                k: float = RELIABILITY_K) -> tuple[float, float]:
    if joint <= 0 or freq_a <= 0 or freq_b <= 0 or mass <= 0:
        return 0.0, 0.0
    observed = joint / float(totals["windows"])
    if observed <= 0 or observed >= 1:
        return 0.0, 0.0
    expected = (freq_a / float(totals["tokens"])) * ((freq_b ** alpha) / mass)
    if expected <= 0:
        return 0.0, 0.0
    pmi = math.log2(observed / expected)
    if pmi <= 0:
        return 0.0, pmi
    normalised = pmi / (-math.log2(observed))
    reliability = joint / (joint + float(k))
    return max(0.0, min(1.0, normalised)) * reliability, pmi


def iter_assoc(db: sqlite3.Connection, terms: dict, totals: dict, *,
               total_docs: int, max_df_ratio: float, keep: int,
               min_pair: float, alpha: float, k: float):
    ceiling = max(1, int(total_docs)) * float(max_df_ratio)
    mass = smoothed_mass(terms, alpha)
    current = None
    bucket: list[tuple[float, str, float]] = []
    for row in db.execute("SELECT a, b, n FROM pairs ORDER BY a, n DESC"):
        a = row["a"]
        if a != current:
            if current is not None and bucket:
                bucket.sort(key=lambda item: -item[0])
                for weight, b, joint in bucket[:keep]:
                    yield (current, b, weight, joint)
            current, bucket = a, []
        b = row["b"]
        if a == b:
            continue
        left = terms.get(a)
        right = terms.get(b)
        if left is None or right is None:
            continue
        if left[1] > ceiling or right[1] > ceiling:
            continue
        joint = float(row["n"])
        if joint < min_pair:
            continue
        weight, _pmi = association(joint, left[0], right[0], totals, mass,
                                   alpha=alpha, k=k)
        if weight <= 0:
            continue
        if len(bucket) < GROUP_CAP:
            bucket.append((weight, b, joint))
    if current is not None and bucket:
        bucket.sort(key=lambda item: -item[0])
        for weight, b, joint in bucket[:keep]:
            yield (current, b, weight, joint)


def _copy(db: sqlite3.Connection, target: sqlite3.Connection, table: str,
          columns: str, where: str = "", params: tuple = ()) -> int:
    sql = f"SELECT {columns} FROM {table}"
    if where:
        sql += " WHERE " + where
    rows = db.execute(sql, params).fetchall()
    marks = ",".join("?" for _ in columns.split(","))
    target.executemany(
        f"INSERT OR REPLACE INTO {table}({columns}) VALUES({marks})",
        [tuple(row) for row in rows])
    target.commit()
    return len(rows)


def _flush(target: sqlite3.Connection, rows: list) -> None:
    target.executemany(
        "INSERT OR REPLACE INTO assoc(a,b,w,n) VALUES(?,?,?,?)", rows)
    target.executemany(
        "INSERT OR REPLACE INTO pairs(a,b,n) VALUES(?,?,?)",
        [(a, b, joint) for a, b, _w, joint in rows])
    target.commit()


def build(*, keep: int, min_pair: float, max_df_ratio: float, budget: float,
          alpha: float, k: float, replace: bool) -> dict:
    started = time.time()
    moved = ""
    if TARGET.exists():
        if not replace:
            raise AgentError(f"فایل مقصد از قبل هست: {TARGET}. --replace بزن.")
        folder = assert_writable(STATE_DIR / f"graph-old-{int(time.time())}")
        moved = str(move_aside(TARGET, folder))
    total = corpus_docs()
    source = _ro(SOURCE)
    target = sqlite3.connect(str(assert_writable(TARGET)))
    target.row_factory = sqlite3.Row
    written = 0
    try:
        target.executescript(_SCHEMA)
        target.execute("PRAGMA temp_store=MEMORY")
        terms = load_terms(source)
        totals = load_totals(source)
        _copy(source, target, "terms", "term,freq,docs,updated_ts")
        _copy(source, target, "meta", "mkey,mvalue")
        _copy(source, target, "phrases", "phrase,n,npmi,updated_ts")
        grams = _copy(source, target, "grams", "prev,nxt,n", "n >= ?", (min_pair,))
        print(f"  دوتایی‌ها: {grams}")
        _budget(source, budget)
        buffer: list = []
        for a, b, weight, joint in iter_assoc(
                source, terms, totals, total_docs=total,
                max_df_ratio=max_df_ratio, keep=keep, min_pair=min_pair,
                alpha=alpha, k=k):
            buffer.append((a, b, weight, joint))
            if len(buffer) >= BATCH:
                _flush(target, buffer)
                written += len(buffer)
                buffer.clear()
                print(f"  یال‌ها: {written} | {round(time.time() - started, 1)} ثانیه")
        if buffer:
            _flush(target, buffer)
            written += len(buffer)
        for statement in _INDEXES:
            target.execute(statement)
        target.commit()
        return {"edges": written, "grams": grams, "terms": len(terms),
                "alpha": alpha, "k": k, "moved_aside": moved,
                "seconds": round(time.time() - started, 1),
                "size_mb": round(TARGET.stat().st_size / 1048576, 1),
                "path": str(TARGET)}
    finally:
        source.set_progress_handler(None, 0)
        source.close()
        target.close()


def probe(term: str, limit: int) -> dict:
    db = _ro(TARGET)
    try:
        rows = db.execute(
            "SELECT b, w, n FROM assoc WHERE a=? ORDER BY w DESC LIMIT ?",
            (term, int(limit))).fetchall()
        return {"term": term,
                "neighbors": [{"term": r["b"], "w": round(r["w"], 4),
                               "n": round(r["n"], 2)} for r in rows]}
    finally:
        db.close()


def senses(term: str, *, pool: int, groups: int, link: float) -> dict:
    """Which meanings actually exist in the corpus for this word."""
    db = _ro(TARGET)
    try:
        rows = db.execute(
            "SELECT b, w FROM assoc WHERE a=? ORDER BY w DESC LIMIT ?",
            (term, int(pool))).fetchall()
        remaining = [(r["b"], float(r["w"])) for r in rows if r["b"] != term]

        def mutual(x: str, y: str) -> float:
            row = db.execute("SELECT w FROM assoc WHERE a=? AND b=?",
                             (x, y)).fetchone()
            if row is None:
                row = db.execute("SELECT w FROM assoc WHERE a=? AND b=?",
                                 (y, x)).fetchone()
            return float(row["w"]) if row is not None else 0.0

        found = []
        while remaining and len(found) < int(groups):
            seed, seed_w = remaining.pop(0)
            members = [seed]
            kept = []
            for name, weight in remaining:
                if mutual(seed, name) >= float(link) * min(seed_w, weight):
                    members.append(name)
                else:
                    kept.append((name, weight))
            remaining = kept
            found.append({"seed": seed, "members": members,
                          "size": len(members)})
        return {"term": term, "groups": found,
                "coverage": "کافی" if len(found) > 1 else "تک‌معنا یا کم‌داده"}
    finally:
        db.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="farsi.graph", description="گراف ربط با مهار تورم واژه‌های نادر"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("build", help="ساختن گراف")
    run.add_argument("--keep", type=int, default=DEFAULT_KEEP)
    run.add_argument("--min-pair", type=float, default=DEFAULT_MIN_PAIR)
    run.add_argument("--max-df-ratio", type=float, default=MAX_DF_RATIO)
    run.add_argument("--alpha", type=float, default=ALPHA)
    run.add_argument("--k", type=float, default=RELIABILITY_K)
    run.add_argument("--budget", type=float, default=DEFAULT_BUDGET)
    run.add_argument("--replace", action="store_true")
    run.add_argument("--yes", action="store_true")
    look = sub.add_parser("probe", help="همسایه‌های یک واژه")
    look.add_argument("term")
    look.add_argument("--limit", type=int, default=12)
    group = sub.add_parser("senses", help="خوشه‌های معنایی موجود")
    group.add_argument("term")
    group.add_argument("--pool", type=int, default=24)
    group.add_argument("--groups", type=int, default=4)
    group.add_argument("--link", type=float, default=0.15)
    args = parser.parse_args(argv)

    ensure_dirs()
    try:
        if args.command == "build":
            if not args.yes:
                print("این کار فایل گراف را می‌سازد. --yes بزن.")
                return 0
            result = build(keep=args.keep, min_pair=args.min_pair,
                           max_df_ratio=args.max_df_ratio, budget=args.budget,
                           alpha=args.alpha, k=args.k, replace=args.replace)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.command == "probe":
            print(json.dumps(probe(args.term, args.limit),
                             ensure_ascii=False, indent=2))
            return 0
        print(json.dumps(senses(args.term, pool=args.pool, groups=args.groups,
                                link=args.link), ensure_ascii=False, indent=2))
        return 0
    except (AgentError, sqlite3.Error, OSError) as exc:
        print("توقف:", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())