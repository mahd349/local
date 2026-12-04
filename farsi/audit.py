# D:\Python\farsi\audit.py
"""Read-only inspection of the local databases and a dry-run prune preview.

Every connection is opened with mode=ro, so this can never modify or create a
database. Row counts and the prune preview are bounded by a progress handler,
because a full scan over a multi-gigabyte table must not hang the report.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import time
from pathlib import Path

from agent.config import STATE_DIR, assert_writable, ensure_dirs, get_logger
from agent.errors import AgentError

log = get_logger("farsi.audit")

REPORT_DIR = STATE_DIR / "reports"
COUNT_BUDGET = 3.0
PREVIEW_BUDGET = 20.0
VM_OPCODES = 20000
TOP_TERMS = 15


def _ro(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def _budget(db: sqlite3.Connection, seconds: float) -> None:
    started = time.monotonic()

    def tick() -> int:
        return 1 if time.monotonic() - started > seconds else 0

    db.set_progress_handler(tick, VM_OPCODES)


def _unbudget(db: sqlite3.Connection) -> None:
    db.set_progress_handler(None, 0)


def _count(db: sqlite3.Connection, table: str, seconds: float):
    _budget(db, seconds)
    try:
        return db.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
    except sqlite3.OperationalError:
        return None
    finally:
        _unbudget(db)


def inspect(path: Path, *, counts: bool) -> dict:
    info: dict = {"file": path.name,
                  "size_mb": round(path.stat().st_size / 1048576, 1),
                  "tables": []}
    db = _ro(path)
    try:
        info["page_size"] = db.execute("PRAGMA page_size").fetchone()[0]
        info["pages"] = db.execute("PRAGMA page_count").fetchone()[0]
        rows = db.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
        for row in rows:
            entry = {"name": row["name"], "schema": row["sql"]}
            entry["indexes"] = [
                r["name"] for r in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='index' "
                    "AND tbl_name=? ORDER BY name", (row["name"],))
            ]
            if counts:
                value = _count(db, row["name"], COUNT_BUDGET)
                entry["rows"] = value
                entry["rows_note"] = "" if value is not None else "بودجه تمام شد"
            info["tables"].append(entry)
    finally:
        db.close()
    return info


def profile(path: Path) -> dict:
    """The heaviest terms are the ones that make every request slow."""
    db = _ro(path)
    try:
        names = {r["name"] for r in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        if "terms" not in names:
            return {"skipped": "terms table not found"}
        _budget(db, COUNT_BUDGET)
        try:
            rows = db.execute(
                "SELECT term, freq, docs FROM terms ORDER BY docs DESC LIMIT ?",
                (TOP_TERMS,)).fetchall()
        finally:
            _unbudget(db)
        return {"top_terms": [dict(r) for r in rows]}
    finally:
        db.close()


def prune_preview(path: Path, *, min_pair: float, keep_contexts: int) -> dict:
    """Counts only. The real prune stays in usage.prune and is not called here."""
    db = _ro(path)
    result: dict = {"min_pair": float(min_pair),
                    "keep_contexts": int(keep_contexts)}
    try:
        _budget(db, PREVIEW_BUDGET)
        try:
            result["pairs_below_min"] = db.execute(
                "SELECT COUNT(*) FROM pairs WHERE n < ?", (min_pair,)).fetchone()[0]
        except sqlite3.OperationalError:
            result["pairs_below_min"] = None
        finally:
            _unbudget(db)
        _budget(db, PREVIEW_BUDGET)
        try:
            result["pairs_over_keep"] = db.execute(
                "SELECT COUNT(*) FROM (SELECT ROW_NUMBER() OVER "
                "(PARTITION BY a ORDER BY n DESC) AS rn FROM pairs) WHERE rn > ?",
                (keep_contexts,)).fetchone()[0]
        except sqlite3.OperationalError:
            result["pairs_over_keep"] = None
        finally:
            _unbudget(db)
        result["note"] = ("شمارِ دقیقِ حذف کمتر از جمعِ این دو است، "
                          "چون بخشی از ردیف‌ها در هر دو شرط می‌افتند.")
        return result
    finally:
        db.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="farsi.audit", description="سنجش فقط‌خواندنی پایگاه‌های محلی"
    )
    parser.add_argument("--counts", action="store_true",
                        help="شمار ردیف‌ها با بودجهٔ زمانی")
    parser.add_argument("--profile", action="store_true",
                        help="واژه‌های پربسامدِ جدول هم‌نشینی")
    parser.add_argument("--prune-preview", action="store_true",
                        help="پیش‌نمایش حذف، بدون هیچ تغییری")
    parser.add_argument("--min-pair", type=float, default=2.0)
    parser.add_argument("--keep-contexts", type=int, default=64)
    args = parser.parse_args(argv)

    ensure_dirs()
    files = sorted(STATE_DIR.glob("*.db"))
    if not files:
        print("هیچ پایگاهی پیدا نشد.")
        return 1

    report: dict = {"ts": time.time(), "databases": []}
    for path in files:
        try:
            info = inspect(path, counts=args.counts)
        except (sqlite3.Error, OSError) as exc:
            print(f"  ! {path.name}: {exc}")
            continue
        report["databases"].append(info)
        print(f"{info['size_mb']:>9} MB  {info['file']}  "
              f"({len(info['tables'])} جدول)")
        if args.counts:
            for entry in info["tables"]:
                shown = entry["rows"] if entry["rows"] is not None else "ناتمام"
                print(f"            {entry['name']}: {shown} {entry['rows_note']}")

    usage_path = STATE_DIR / "farsi_usage.db"
    if usage_path.exists():
        if args.profile:
            report["profile"] = profile(usage_path)
            print("\nواژه‌های پربسامد:")
            for item in report["profile"].get("top_terms", []):
                print(f"  {item['term']} | سند {item['docs']} | بسامد {item['freq']}")
        if args.prune_preview:
            report["prune_preview"] = prune_preview(
                usage_path, min_pair=args.min_pair,
                keep_contexts=args.keep_contexts)
            print("\nپیش‌نمایش حذف (هیچ تغییری اعمال نشد):")
            for key, value in report["prune_preview"].items():
                print(f"  {key}: {value}")

    target = assert_writable(REPORT_DIR / f"audit-{int(report['ts'])}.json")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2),
                      encoding="utf-8")
    print(f"\nگزارش: {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())