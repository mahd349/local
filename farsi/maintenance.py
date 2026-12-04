# D:\Python\farsi\maintenance.py
"""Safe slimming of the derived co-occurrence tables.

Only derived rows are touched: pairs and grams can be rebuilt from the corpus, so
the source text in farsi.db is never modified. Deletes run in bounded batches to
keep the journal small and the work interruptible, and every large write goes
through VACUUM INTO an explicit D: path because SQLite's own temp files would
otherwise land on C:.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import time
from pathlib import Path

from agent.config import STATE_DIR, assert_writable, ensure_dirs, get_logger
from agent.errors import AgentError

from . import usage

log = get_logger("farsi.maintenance")

REPORT_DIR = STATE_DIR / "reports"
USAGE_PATH = STATE_DIR / "farsi_usage.db"
DEFAULT_BATCH = 50000
DEFAULT_MIN_PAIR = 2.0
DEFAULT_KEEP = 64
SPACE_FACTOR = 1.15
PROBE_LIMIT = 10
PROBE_COUNT = 8


def _connect(path: Path, *, readonly: bool = False) -> sqlite3.Connection:
    if not path.exists():
        raise AgentError(f"پایگاه پیدا نشد: {path}")
    target = f"file:{path.as_posix()}?mode=ro" if readonly else str(path)
    db = sqlite3.connect(target, uri=readonly)
    db.row_factory = sqlite3.Row
    return db


def _mb(value: float) -> float:
    return round(value / 1048576, 1)


def space_report(path: Path) -> dict:
    usage_bytes = path.stat().st_size if path.exists() else 0
    disk = shutil.disk_usage(str(path.parent.anchor or path.parent))
    return {
        "file_mb": _mb(usage_bytes),
        "free_mb": _mb(disk.free),
        "needed_mb": _mb(usage_bytes * SPACE_FACTOR),
        "enough": disk.free >= usage_bytes * SPACE_FACTOR,
    }


def _require_space(path: Path) -> dict:
    info = space_report(path)
    if not info["enough"]:
        raise AgentError(
            f"فضای خالی کافی نیست؛ {info['free_mb']} مگابایت آزاد است و "
            f"حدود {info['needed_mb']} مگابایت لازم است.")
    return info


def baseline(path: Path, *, probes: list[str] | None = None) -> dict:
    """Neighbour latency and content, so the change can be judged not guessed."""
    db = _connect(path, readonly=True)
    try:
        if not probes:
            rows = db.execute(
                "SELECT term FROM terms ORDER BY docs DESC LIMIT ?",
                (PROBE_COUNT,)).fetchall()
            probes = [row["term"] for row in rows]
        items = []
        for word in probes:
            started = time.perf_counter()
            found = usage.neighbors(db, word, limit=PROBE_LIMIT)
            elapsed = time.perf_counter() - started
            items.append({
                "term": word,
                "seconds": round(elapsed, 3),
                "neighbors": [{"term": n["term"], "score": round(n["score"], 4)}
                              for n in found],
            })
            print(f"  {word}: {round(elapsed, 3)} ثانیه، {len(found)} همسایه")
        return {"ts": time.time(), "items": items}
    finally:
        db.close()


def preview(path: Path, *, min_pair: float, keep: int) -> dict:
    db = _connect(path, readonly=True)
    try:
        total = db.execute("SELECT COUNT(*) FROM pairs").fetchone()[0]
        weak = db.execute("SELECT COUNT(*) FROM pairs WHERE n < ?",
                          (min_pair,)).fetchone()[0]
        grams_weak = db.execute("SELECT COUNT(*) FROM grams WHERE n < ?",
                                (min_pair,)).fetchone()[0]
        return {"pairs_total": total, "pairs_weak": weak,
                "grams_weak": grams_weak, "keep_contexts": int(keep),
                "min_pair": float(min_pair)}
    finally:
        db.close()


def _delete_weak(db: sqlite3.Connection, table: str, min_pair: float,
                 batch: int) -> int:
    removed = 0
    while True:
        cursor = db.execute(
            f"DELETE FROM {table} WHERE rowid IN "
            f"(SELECT rowid FROM {table} WHERE n < ? LIMIT ?)",
            (min_pair, int(batch)))
        db.commit()
        if not cursor.rowcount:
            return removed
        removed += cursor.rowcount
        print(f"  {table}: {removed} ردیف حذف شد")


def _trim_contexts(db: sqlite3.Connection, keep: int) -> int:
    """Per-term trimming uses idx_pairs_a; a window sort over millions of rows
    would need a large temp file, which must not be created on C:."""
    heavy = db.execute(
        "SELECT a, COUNT(*) AS c FROM pairs GROUP BY a HAVING c > ?",
        (int(keep),)).fetchall()
    removed = 0
    for row in heavy:
        cursor = db.execute(
            "DELETE FROM pairs WHERE a = ? AND b NOT IN "
            "(SELECT b FROM pairs WHERE a = ? ORDER BY n DESC LIMIT ?)",
            (row["a"], row["a"], int(keep)))
        db.commit()
        removed += cursor.rowcount
    return removed


def slim(path: Path, *, min_pair: float, keep: int, batch: int) -> dict:
    db = _connect(path)
    try:
        db.execute("PRAGMA temp_store=MEMORY")
        before = db.execute("SELECT COUNT(*) FROM pairs").fetchone()[0]
        pairs_weak = _delete_weak(db, "pairs", min_pair, batch)
        trimmed = _trim_contexts(db, keep)
        grams_weak = _delete_weak(db, "grams", min_pair, batch)
        after = db.execute("SELECT COUNT(*) FROM pairs").fetchone()[0]
        return {"pairs_before": before, "pairs_after": after,
                "pairs_weak_removed": pairs_weak,
                "pairs_trimmed": trimmed, "grams_weak_removed": grams_weak}
    finally:
        db.close()


def _vacuum_into(db: sqlite3.Connection, target: Path) -> None:
    if target.exists():
        raise AgentError(f"مقصد از قبل وجود دارد: {target}")
    db.execute("VACUUM INTO ?", (str(target),))


def backup(path: Path) -> dict:
    _require_space(path)
    target = assert_writable(path.with_name(
        f"{path.stem}-cold-{int(time.time())}.db"))
    db = _connect(path, readonly=True)
    try:
        _vacuum_into(db, target)
    finally:
        db.close()
    return {"backup": str(target), "size_mb": _mb(target.stat().st_size)}


def compact(path: Path, *, drop_old: bool) -> dict:
    """Write the compacted copy beside the original, verify it, then swap."""
    _require_space(path)
    fresh = assert_writable(path.with_name(f"{path.stem}-compact.db"))
    db = _connect(path)
    try:
        _vacuum_into(db, fresh)
    finally:
        db.close()
    check = _connect(fresh, readonly=True)
    try:
        state = check.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        check.close()
    if state != "ok":
        fresh.unlink(missing_ok=True)
        raise AgentError("فایل فشرده سالم نبود؛ اصلی دست‌نخورده ماند.")
    old = path.with_name(f"{path.stem}-old.db")
    if old.exists():
        raise AgentError(f"نامِ پشتیبانِ موقت اشغال است: {old}")
    path.rename(old)
    fresh.rename(path)
    result = {"size_mb": _mb(path.stat().st_size),
              "old": str(old), "old_size_mb": _mb(old.stat().st_size)}
    if drop_old:
        old.unlink()
        result["old_removed"] = True
    return result


def _save(name: str, payload: dict) -> Path:
    ensure_dirs()
    target = assert_writable(REPORT_DIR / f"{name}-{int(time.time())}.json")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                      encoding="utf-8")
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="farsi.maintenance", description="سبک‌سازی امنِ جدول‌های مشتق"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("space", help="حجم و فضای خالی")
    base = sub.add_parser("baseline", help="ثبت خط پایه همسایه‌ها")
    base.add_argument("--probes", default="")
    slim_parser = sub.add_parser("slim", help="حذف ردیف‌های ضعیف")
    slim_parser.add_argument("--min-pair", type=float, default=DEFAULT_MIN_PAIR)
    slim_parser.add_argument("--keep-contexts", type=int, default=DEFAULT_KEEP)
    slim_parser.add_argument("--batch", type=int, default=DEFAULT_BATCH)
    slim_parser.add_argument("--yes", action="store_true")
    back = sub.add_parser("backup", help="آرشیو سرد از وضعیت فعلی")
    back.add_argument("--yes", action="store_true")
    comp = sub.add_parser("compact", help="جمع‌کردن فایل روی درایو دی")
    comp.add_argument("--yes", action="store_true")
    comp.add_argument("--drop-old", action="store_true")
    args = parser.parse_args(argv)

    try:
        if args.command == "space":
            print(json.dumps(space_report(USAGE_PATH), ensure_ascii=False, indent=2))
            return 0
        if args.command == "baseline":
            probes = [p.strip() for p in args.probes.split(",") if p.strip()]
            report = baseline(USAGE_PATH, probes=probes or None)
            print("گزارش:", _save("baseline", report))
            return 0
        if args.command == "slim":
            info = preview(USAGE_PATH, min_pair=args.min_pair,
                           keep=args.keep_contexts)
            print(json.dumps(info, ensure_ascii=False, indent=2))
            if not args.yes:
                print("این فقط پیش‌نمایش بود. برای اجرا --yes بزن.")
                return 0
            result = slim(USAGE_PATH, min_pair=args.min_pair,
                          keep=args.keep_contexts, batch=args.batch)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            print("گزارش:", _save("slim", result))
            return 0
        if args.command == "backup":
            if not args.yes:
                print("آرشیو سرد یک کپی کامل می‌سازد. برای اجرا --yes بزن.")
                return 0
            print(json.dumps(backup(USAGE_PATH), ensure_ascii=False, indent=2))
            return 0
        if not args.yes:
            print("جمع‌کردن فایل، فایل تازه می‌سازد و جایگزین می‌کند. --yes بزن.")
            return 0
        print(json.dumps(compact(USAGE_PATH, drop_old=args.drop_old),
                         ensure_ascii=False, indent=2))
        return 0
    except (AgentError, sqlite3.Error, OSError) as exc:
        print("توقف:", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())