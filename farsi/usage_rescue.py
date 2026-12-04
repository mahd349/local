# D:\Python\farsi\usage_rescue.py
"""Diagnose and recover the usage database after an interrupted swap.

SQLite finds its journal and WAL by database filename. Renaming a database
without renaming those sidecars lets a stale journal attach to a different file,
which is how a healthy database becomes malformed. Inspection therefore opens
with immutable=1 so no stale journal is replayed while we look.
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

log = get_logger("farsi.usage_rescue")

BASE = STATE_DIR / "farsi_usage.db"
OLD = STATE_DIR / "farsi_usage-old.db"
SUFFIXES = ("-journal", "-wal", "-shm")
REPORT_DIR = STATE_DIR / "reports"
CHECK_BUDGET = 25.0
COUNT_BUDGET = 15.0
VM_OPCODES = 20000
TABLES = ("pairs", "grams", "terms", "meta")


def _mb(path: Path) -> float:
    return round(path.stat().st_size / 1048576, 1)


def sidecars(path: Path) -> list[dict]:
    found = []
    for suffix in SUFFIXES:
        item = path.with_name(path.name + suffix)
        if item.exists():
            found.append({"file": item.name, "size_mb": _mb(item),
                          "mtime": item.stat().st_mtime})
    return found


def _budget(db: sqlite3.Connection, seconds: float) -> None:
    started = time.monotonic()

    def tick() -> int:
        return 1 if time.monotonic() - started > seconds else 0

    db.set_progress_handler(tick, VM_OPCODES)


def inspect(path: Path) -> dict:
    info: dict = {"file": path.name, "exists": path.exists()}
    if not path.exists():
        return info
    info["size_mb"] = _mb(path)
    info["mtime"] = path.stat().st_mtime
    info["sidecars"] = sidecars(path)
    info["counts"] = {}
    db = None
    try:
        db = sqlite3.connect(f"file:{path.as_posix()}?immutable=1", uri=True)
        db.row_factory = sqlite3.Row
        _budget(db, CHECK_BUDGET)
        try:
            info["quick_check"] = db.execute("PRAGMA quick_check").fetchone()[0]
        except sqlite3.OperationalError:
            info["quick_check"] = "ناتمام"
        except sqlite3.DatabaseError as exc:
            info["quick_check"] = "خراب"
            info["error"] = str(exc)
            return info
        finally:
            db.set_progress_handler(None, 0)
        names = {row["name"] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        for table in TABLES:
            if table not in names:
                continue
            _budget(db, COUNT_BUDGET)
            try:
                info["counts"][table] = db.execute(
                    f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            except sqlite3.OperationalError:
                info["counts"][table] = None
            except sqlite3.DatabaseError as exc:
                info["counts"][table] = None
                info["error"] = str(exc)
                break
            finally:
                db.set_progress_handler(None, 0)
        info["readable"] = "error" not in info
    except sqlite3.Error as exc:
        info["readable"] = False
        info["error"] = str(exc)
    finally:
        if db is not None:
            db.close()
    return info


def verdict(base: dict, old: dict) -> tuple[str, str]:
    if base.get("readable") and base.get("quick_check") in ("ok", "ناتمام"):
        if base.get("sidecars"):
            return "quarantine", ("پایگاهِ نو خوانده می‌شود ولی فایلِ جانبیِ "
                                  "کهنه کنارش مانده؛ باید کنار گذاشته شود.")
        return "healthy", "پایگاهِ نو سالم است."
    if old.get("readable"):
        return "restore_old", ("پایگاهِ نو خراب است و قدیمی خوانده می‌شود؛ "
                               "قدیمی را با جانبی‌هایش برمی‌گردانیم.")
    return "rebuild_again", ("هیچ‌کدام سالم نیست؛ از فایلِ متنیِ پیکره دوباره "
                             "بازسازی می‌کنیم. متن‌ها سالم‌اند.")


def _move_aside(path: Path, folder: Path) -> str:
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / path.name
    if target.exists():
        target = folder / f"{path.name}.{int(time.time())}"
    shutil.move(str(path), str(target))
    return str(target)


def quarantine(folder: Path) -> list[str]:
    moved = []
    for suffix in SUFFIXES:
        item = BASE.with_name(BASE.name + suffix)
        if item.exists():
            moved.append(_move_aside(item, folder))
    return moved


def rename_with_sidecars(source: Path, target: Path) -> list[str]:
    """The rule that was missing: sidecars travel with their database."""
    if target.exists():
        raise AgentError(f"مقصد از قبل هست: {target}")
    moved = []
    for suffix in SUFFIXES:
        item = source.with_name(source.name + suffix)
        if item.exists():
            destination = target.with_name(target.name + suffix)
            if destination.exists():
                raise AgentError(f"مقصد جانبی اشغال است: {destination}")
            item.rename(destination)
            moved.append(f"{item.name} -> {destination.name}")
    source.rename(target)
    moved.append(f"{source.name} -> {target.name}")
    return moved


def restore_old(folder: Path) -> list[str]:
    moved = quarantine(folder)
    if BASE.exists():
        moved.append(_move_aside(BASE, folder))
    moved.extend(rename_with_sidecars(OLD, BASE))
    return moved


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="farsi.usage_rescue", description="تشخیص و نجات پایگاه هم‌نشینی"
    )
    parser.add_argument("--quarantine", action="store_true")
    parser.add_argument("--restore-old", action="store_true")
    parser.add_argument("--yes", action="store_true")
    args = parser.parse_args(argv)

    ensure_dirs()
    base = inspect(BASE)
    old = inspect(OLD)
    state, advice = verdict(base, old)
    listing = [{"file": p.name, "size_mb": _mb(p)}
               for p in sorted(STATE_DIR.glob("farsi_usage*"))]
    report = {"ts": time.time(), "state": state, "advice": advice,
              "base": base, "old": old, "listing": listing}

    print("حالت:", state)
    print("توضیح:", advice)
    for info in (base, old):
        if not info.get("exists"):
            print(f"  - {info['file']}: نیست")
            continue
        print(f"  - {info['file']}: {info['size_mb']} مگابایت | "
              f"سلامت: {info.get('quick_check')} | "
              f"خواندنی: {info.get('readable')}")
        for name, value in (info.get("counts") or {}).items():
            print(f"      {name}: {value if value is not None else 'ناتمام'}")
        for item in info.get("sidecars", []):
            print(f"      جانبی: {item['file']} ({item['size_mb']} مگابایت)")
        if info.get("error"):
            print("      خطا:", info["error"])
    print("فایل‌های موجود:")
    for item in listing:
        print(f"  {item['size_mb']:>9} MB  {item['file']}")

    if args.quarantine or args.restore_old:
        if not args.yes:
            print("برای اجرا، --yes را هم بزن.")
            return 0
        folder = assert_writable(STATE_DIR / f"rescue-{int(time.time())}")
        try:
            if args.restore_old:
                actions = restore_old(folder)
            else:
                actions = quarantine(folder)
        except (AgentError, OSError) as exc:
            print("توقف:", exc)
            return 1
        report["actions"] = actions
        report["folder"] = str(folder)
        print("کارهای انجام‌شده:")
        for line in actions or ["هیچ"]:
            print("  ", line)
        print("پوشهٔ کنارگذاری:", folder)
        report["after"] = inspect(BASE)
        print("وضعیت بعد:", report["after"].get("quick_check"),
              report["after"].get("counts"))

    target = assert_writable(REPORT_DIR / f"usage-rescue-{int(report['ts'])}.json")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2),
                      encoding="utf-8")
    print("گزارش:", target)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())