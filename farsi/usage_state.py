# D:\Python\farsi\usage_state.py
"""Read-only status of the usage database and recovery from an interrupted swap.

An interrupted run can leave three different shapes on disk. This reports which
one it is before anything is touched, because deleting or renaming on a guess is
how a recoverable state becomes a lost one.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import time
from pathlib import Path

from agent.config import STATE_DIR, assert_writable, ensure_dirs, get_logger
from agent.errors import AgentError

log = get_logger("farsi.usage_state")

BASE = STATE_DIR / "farsi_usage.db"
OLD = STATE_DIR / "farsi_usage-old.db"
COMPACT = STATE_DIR / "farsi_usage-compact.db"
REPORT_DIR = STATE_DIR / "reports"
CHECK_BUDGET = 20.0
COUNT_BUDGET = 10.0
VM_OPCODES = 20000
TABLES = ("pairs", "grams", "terms")


def _mb(path: Path) -> float:
    return round(path.stat().st_size / 1048576, 1)


def _budget(db: sqlite3.Connection, seconds: float) -> None:
    started = time.monotonic()

    def tick() -> int:
        return 1 if time.monotonic() - started > seconds else 0

    db.set_progress_handler(tick, VM_OPCODES)


def _ro(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def inspect(path: Path) -> dict:
    info: dict = {"file": path.name, "exists": path.exists()}
    if not path.exists():
        return info
    info["size_mb"] = _mb(path)
    db = _ro(path)
    try:
        _budget(db, CHECK_BUDGET)
        try:
            info["quick_check"] = db.execute("PRAGMA quick_check").fetchone()[0]
        except sqlite3.OperationalError:
            info["quick_check"] = "ناتمام"
        finally:
            db.set_progress_handler(None, 0)
        names = {row["name"] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        info["counts"] = {}
        for table in TABLES:
            if table not in names:
                continue
            _budget(db, COUNT_BUDGET)
            try:
                info["counts"][table] = db.execute(
                    f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            except sqlite3.OperationalError:
                info["counts"][table] = None
            finally:
                db.set_progress_handler(None, 0)
    finally:
        db.close()
    return info


def classify() -> tuple[str, str]:
    leftovers = [p.name for p in (BASE.with_name(BASE.name + "-journal"),
                                  BASE.with_name(BASE.name + "-wal"),
                                  BASE.with_name(BASE.name + "-shm"))
                 if p.exists()]
    if not BASE.exists() and OLD.exists():
        return "swap_interrupted", ("فایل اصلی نیست و پشتیبانِ موقت هست؛ "
                                    "جابه‌جایی نیمه‌کاره مانده. با --repair برگردان.")
    if not BASE.exists() and not OLD.exists():
        return "missing", "هیچ‌کدام از دو فایل نیست؛ چیزی را پاک نکن و خبر بده."
    if COMPACT.exists():
        return "compact_pending", ("فایلِ فشردهٔ نیمه‌کاره مانده. اصلی سالم است؛ "
                                   "فایلِ نیمه‌کاره را می‌شود دور ریخت.")
    if OLD.exists():
        return "old_kept", ("جابه‌جایی کامل شده و پشتیبانِ قدیمی نگه داشته شده؛ "
                            "این حالت سالم است.")
    if leftovers:
        return "journal_present", ("فایلِ بازیابی مانده؛ اس‌کیوالایت خودش هنگام "
                                   "بازکردن بازیابی می‌کند.")
    return "healthy", "حالت عادی."


def repair(*, drop_compact: bool) -> dict:
    state, _ = classify()
    done: dict = {"state": state, "actions": []}
    if state == "swap_interrupted":
        OLD.rename(BASE)
        done["actions"].append(f"{OLD.name} -> {BASE.name}")
        return done
    if state == "missing":
        raise AgentError("فایلی برای بازیابی نیست؛ اول وضعیت را بررسی کن.")
    if state == "compact_pending" and drop_compact:
        size = _mb(COMPACT)
        COMPACT.unlink()
        done["actions"].append(f"حذف {COMPACT.name} ({size} مگابایت)")
    return done


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="farsi.usage_state", description="وضعیت و بازیابی پایگاه هم‌نشینی"
    )
    parser.add_argument("--repair", action="store_true")
    parser.add_argument("--drop-compact", action="store_true")
    parser.add_argument("--yes", action="store_true")
    args = parser.parse_args(argv)

    ensure_dirs()
    state, advice = classify()
    report = {"ts": time.time(), "state": state, "advice": advice,
              "files": [inspect(path) for path in (BASE, OLD, COMPACT)]}
    print("حالت:", state)
    print("توضیح:", advice)
    for info in report["files"]:
        if not info["exists"]:
            print(f"  - {info['file']}: نیست")
            continue
        print(f"  - {info['file']}: {info['size_mb']} مگابایت | "
              f"سلامت: {info.get('quick_check')}")
        for table, value in (info.get("counts") or {}).items():
            shown = value if value is not None else "ناتمام"
            print(f"      {table}: {shown}")

    if args.repair:
        if not args.yes:
            print("برای اجرای بازیابی، --yes را هم بزن.")
            return 0
        try:
            result = repair(drop_compact=args.drop_compact)
        except (AgentError, OSError) as exc:
            print("توقف:", exc)
            return 1
        report["repair"] = result
        print("کارهای انجام‌شده:", result["actions"] or "هیچ")

    target = assert_writable(REPORT_DIR / f"usage-state-{int(report['ts'])}.json")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2),
                      encoding="utf-8")
    print("گزارش:", target)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())