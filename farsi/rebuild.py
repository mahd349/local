# D:\Python\farsi\rebuild.py
"""One-pass rebuild of the derived co-occurrence tables.

Batched deletes re-scan the table for every batch because n is not indexed, which
makes the job quadratic. Walking the existing (a, n DESC) index instead visits
each row once, applies both filters while walking, and writes survivors into a
fresh file that is swapped in only after checks. The walk can stop at a checkpoint
and resume, so a long run never has to be killed.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import time
from pathlib import Path
from .usage_rescue import rename_with_sidecars

from agent.config import STATE_DIR, assert_writable, ensure_dirs, get_logger
from agent.errors import AgentError

log = get_logger("farsi.rebuild")

SOURCE = STATE_DIR / "farsi_usage.db"
TARGET = STATE_DIR / "farsi_usage-new.db"
OLD = STATE_DIR / "farsi_usage-old.db"
STATE_PATH = STATE_DIR / "reports" / "rebuild-state.json"

DEFAULT_MIN_PAIR = 2.0
DEFAULT_KEEP = 64
DEFAULT_BATCH = 20000
DEFAULT_BUDGET = 600.0

_SCHEMA = """
CREATE TABLE IF NOT EXISTS terms(
    term TEXT PRIMARY KEY, freq REAL, docs INTEGER, updated_ts REAL);
CREATE TABLE IF NOT EXISTS pairs(a TEXT, b TEXT, n REAL, PRIMARY KEY(a,b));
CREATE TABLE IF NOT EXISTS grams(prev TEXT, nxt TEXT, n REAL, PRIMARY KEY(prev,nxt));
CREATE TABLE IF NOT EXISTS phrases(
    phrase TEXT PRIMARY KEY, n REAL, npmi REAL, updated_ts REAL);
CREATE TABLE IF NOT EXISTS meta(mkey TEXT PRIMARY KEY, mvalue TEXT);
"""
_INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_pairs_a ON pairs(a, n DESC)",
    "CREATE INDEX IF NOT EXISTS idx_pairs_b ON pairs(b, n DESC)",
    "CREATE INDEX IF NOT EXISTS idx_grams_prev ON grams(prev, n DESC)",
)


def _ro(path: Path) -> sqlite3.Connection:
    if not path.exists():
        raise AgentError(f"پایگاه پیدا نشد: {path}")
    db = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def _rw(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(str(assert_writable(path)))
    db.row_factory = sqlite3.Row
    return db


def _save_state(phase: str, last: str, seen: int, kept: int) -> None:
    ensure_dirs()
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(
        {"phase": phase, "last": last, "seen": seen, "kept": kept,
         "ts": time.time()}, ensure_ascii=False), encoding="utf-8")


def _load_state() -> dict:
    try:
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def iter_pairs(db: sqlite3.Connection, *, min_pair: float, keep: int,
               start: str = ""):
    """Index order gives the strongest contexts first, so no sort is needed."""
    sql = "SELECT a, b, n FROM pairs"
    params: list = []
    if start:
        sql += " WHERE a >= ?"
        params.append(start)
    sql += " ORDER BY a, n DESC"
    current = None
    taken = 0
    for row in db.execute(sql, params):
        name = row["a"]
        if name != current:
            current, taken = name, 0
        if float(row["n"]) < min_pair or taken >= keep:
            continue
        taken += 1
        yield (name, row["b"], float(row["n"]))


def iter_grams(db: sqlite3.Connection, *, min_pair: float, start: str = ""):
    sql = "SELECT prev, nxt, n FROM grams"
    params: list = []
    if start:
        sql += " WHERE prev >= ?"
        params.append(start)
    sql += " ORDER BY prev, n DESC"
    for row in db.execute(sql, params):
        if float(row["n"]) < min_pair:
            continue
        yield (row["prev"], row["nxt"], float(row["n"]))


def _prepare(target: sqlite3.Connection, source: sqlite3.Connection) -> None:
    mode = source.execute("PRAGMA journal_mode").fetchone()[0]
    target.execute(f"PRAGMA journal_mode={mode}")
    target.execute("PRAGMA temp_store=MEMORY")
    target.executescript(_SCHEMA)


def _copy_small(target: sqlite3.Connection, source: sqlite3.Connection,
                table: str, columns: str) -> int:
    rows = source.execute(f"SELECT {columns} FROM {table}").fetchall()
    target.execute(f"DELETE FROM {table}")
    target.executemany(
        f"INSERT OR REPLACE INTO {table}({columns}) "
        f"VALUES({','.join('?' for _ in columns.split(','))})",
        [tuple(row) for row in rows])
    target.commit()
    return len(rows)


def _drain(target: sqlite3.Connection, rows, table: str, columns: str,
           phase: str, batch: int, budget: float, started: float) -> dict:
    placeholders = ",".join("?" for _ in columns.split(","))
    sql = (f"INSERT OR REPLACE INTO {table}({columns}) "
           f"VALUES({placeholders})")
    buffer: list = []
    seen = 0
    last = ""
    stopped = False
    for row in rows:
        buffer.append(row)
        last = row[0]
        seen += 1
        if len(buffer) >= batch:
            target.executemany(sql, buffer)
            target.commit()
            buffer.clear()
            _save_state(phase, last, seen, seen)
            elapsed = time.time() - started
            print(f"  {phase}: {seen} ردیف نوشته شد | "
                  f"{round(elapsed, 1)} ثانیه")
            if elapsed > budget:
                stopped = True
                break
    if buffer:
        target.executemany(sql, buffer)
        target.commit()
        _save_state(phase, last, seen, seen)
    return {"written": seen, "last": last, "stopped": stopped}


def rebuild(*, min_pair: float, keep: int, batch: int, budget: float,
            resume: bool) -> dict:
    started = time.time()
    state = _load_state() if resume else {}
    if TARGET.exists() and not resume:
        raise AgentError(f"فایل نو از قبل هست: {TARGET}. "
                         "یا --resume بزن یا اول آن را کنار بگذار.")
    source = _ro(SOURCE)
    target = _rw(TARGET)
    result: dict = {"min_pair": min_pair, "keep": keep, "resume": bool(state)}
    try:
        _prepare(target, source)
        if not state:
            result["terms"] = _copy_small(target, source, "terms",
                                          "term,freq,docs,updated_ts")
            result["phrases"] = _copy_small(target, source, "phrases",
                                          "phrase,n,npmi,updated_ts")
            # Corpus totals stay as they are: PPMI marginals must reflect the
            # corpus, not the pruned subset.
            result["meta"] = _copy_small(target, source, "meta", "mkey,mvalue")
        phase = state.get("phase", "pairs")
        if phase == "pairs":
            outcome = _drain(target, iter_pairs(
                source, min_pair=min_pair, keep=keep,
                start=state.get("last", "") if state else ""),
                "pairs", "a,b,n", "pairs", batch, budget, started)
            result["pairs"] = outcome
            if outcome["stopped"]:
                result["next"] = "python -m farsi.rebuild run --yes --resume"
                return result
            state = {}
        outcome = _drain(target, iter_grams(
            source, min_pair=min_pair,
            start=state.get("last", "") if state.get("phase") == "grams" else ""),
            "grams", "prev,nxt,n", "grams", batch, budget, started)
        result["grams"] = outcome
        if outcome["stopped"]:
            result["next"] = "python -m farsi.rebuild run --yes --resume"
            return result
        for statement in _INDEXES:
            target.execute(statement)
        target.commit()
        _save_state("done", "", 0, 0)
        result["indexes"] = True
        result["seconds"] = round(time.time() - started, 1)
        return result
    finally:
        target.close()
        source.close()


def swap() -> dict:
    if not TARGET.exists():
        raise AgentError("فایل نو ساخته نشده است.")
    check = _ro(TARGET)
    try:
        state = check.execute("PRAGMA quick_check").fetchone()[0]
        counts = {table: check.execute(
            f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("pairs", "grams", "terms", "meta")}
    finally:
        check.close()
    if state != "ok":
        raise AgentError("فایل نو سالم نبود؛ اصلی دست‌نخورده ماند.")
    if not counts["pairs"] or not counts["terms"] or not counts["meta"]:
        raise AgentError("فایل نو ناقص است؛ جابه‌جا نمی‌کنم.")
    if OLD.exists():
        raise AgentError(f"نام پشتیبان اشغال است: {OLD}")
    rename_with_sidecars(SOURCE, OLD)
    rename_with_sidecars(TARGET, SOURCE)
    STATE_PATH.unlink(missing_ok=True)
    return {"counts": counts,
            "size_mb": round(SOURCE.stat().st_size / 1048576, 1),
            "old_mb": round(OLD.stat().st_size / 1048576, 1),
            "old": str(OLD)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="farsi.rebuild", description="بازسازی یک‌پیمایشی جدول‌های مشتق"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    run_parser = sub.add_parser("run", help="ساختن فایل نو")
    run_parser.add_argument("--min-pair", type=float, default=DEFAULT_MIN_PAIR)
    run_parser.add_argument("--keep", type=int, default=DEFAULT_KEEP)
    run_parser.add_argument("--batch", type=int, default=DEFAULT_BATCH)
    run_parser.add_argument("--budget", type=float, default=DEFAULT_BUDGET)
    run_parser.add_argument("--resume", action="store_true")
    run_parser.add_argument("--yes", action="store_true")
    swap_parser = sub.add_parser("swap", help="جایگزینی پس از بررسی")
    swap_parser.add_argument("--yes", action="store_true")
    args = parser.parse_args(argv)

    try:
        if args.command == "run":
            if not args.yes:
                print("این کار فایل نو می‌سازد و به اصلی دست نمی‌زند. --yes بزن.")
                return 0
            result = rebuild(min_pair=args.min_pair, keep=args.keep,
                             batch=args.batch, budget=args.budget,
                             resume=args.resume)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if not args.yes:
            print("جابه‌جایی، اصلی را کنار می‌گذارد و فایل نو را جای آن می‌نشاند."
                  " --yes بزن.")
            return 0
        print(json.dumps(swap(), ensure_ascii=False, indent=2))
        return 0
    except (AgentError, sqlite3.Error, OSError) as exc:
        print("توقف:", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())