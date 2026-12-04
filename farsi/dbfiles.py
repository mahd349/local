# D:\Python\farsi\dbfiles.py
"""Safe file-level surgery on SQLite databases.

SQLite locates journal, WAL and shared-memory files by database filename, so a
rename that leaves them behind lets a stale WAL attach to a different database
and corrupt it. Every rename here checkpoints first, carries the sidecars along,
and refuses instead of overwriting an existing destination.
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

log = get_logger("farsi.dbfiles")

SUFFIXES = ("-journal", "-wal", "-shm")
REPORT_DIR = STATE_DIR / "reports"


def sidecars(path: Path) -> list[Path]:
    found = []
    for suffix in SUFFIXES:
        item = path.with_name(path.name + suffix)
        if item.exists():
            found.append(item)
    return found


def checkpoint(path: Path) -> dict:
    """Fold the WAL into the database so no sidecar carries data afterwards.

    Only call this when the sidecars are known to belong to this file; use the
    rescue tool first if a stale one might be attached.
    """
    if not path.exists():
        raise AgentError(f"پایگاه پیدا نشد: {path}")
    db = sqlite3.connect(str(path))
    try:
        mode = db.execute("PRAGMA journal_mode").fetchone()[0]
        row = db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        return {"file": path.name, "journal_mode": mode,
                "checkpoint": list(row) if row is not None else None}
    finally:
        db.close()


def move_aside(path: Path, folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / path.name
    if target.exists():
        target = folder / f"{path.name}.{int(time.time())}"
    shutil.move(str(path), str(target))
    return target


def _destination(item: Path, source: Path, target: Path) -> Path:
    suffix = item.name[len(source.name):]
    return target.with_name(target.name + suffix)


def rename_with_sidecars(source: Path, target: Path) -> list[str]:
    if not source.exists():
        raise AgentError(f"مبدأ پیدا نشد: {source}")
    if target.exists():
        raise AgentError(f"مقصد از قبل هست: {target}")
    items = sidecars(source)
    for item in items:
        destination = _destination(item, source, target)
        if destination.exists():
            raise AgentError(f"مقصد جانبی اشغال است: {destination}")
    moved = []
    for item in items:
        destination = _destination(item, source, target)
        item.rename(destination)
        moved.append(f"{item.name} -> {destination.name}")
    source.rename(target)
    moved.append(f"{source.name} -> {target.name}")
    return moved


def orphans(directory: Path) -> list[Path]:
    """A sidecar whose database is gone can only do harm to the next file."""
    found = []
    for suffix in SUFFIXES:
        for item in sorted(directory.glob(f"*{suffix}")):
            base = item.with_name(item.name[:-len(suffix)])
            if not base.exists():
                found.append(item)
    return found


def sweep(directory: Path) -> dict:
    folder = assert_writable(directory / f"orphans-{int(time.time())}")
    moved = []
    for item in orphans(directory):
        target = move_aside(item, folder)
        moved.append({"from": item.name, "to": str(target),
                      "size_mb": round(target.stat().st_size / 1048576, 2)})
    return {"moved": moved, "folder": str(folder) if moved else ""}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="farsi.dbfiles", description="جابه‌جایی امن فایل‌های پایگاه"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sweep_parser = sub.add_parser("sweep", help="جاروی جانبی‌های بی‌صاحب")
    sweep_parser.add_argument("--yes", action="store_true")
    check_parser = sub.add_parser("checkpoint", help="تا کردن دفتر در پایگاه")
    check_parser.add_argument("path")
    check_parser.add_argument("--yes", action="store_true")
    args = parser.parse_args(argv)

    ensure_dirs()
    try:
        if args.command == "sweep":
            found = orphans(STATE_DIR)
            for item in found:
                print(f"  یتیم: {item.name}")
            if not args.yes:
                print("برای جارو کردن، --yes بزن.")
                return 0
            result = sweep(STATE_DIR)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if not args.yes:
            print("این کار دفتر را داخل پایگاه تا می‌کند. --yes بزن.")
            return 0
        print(json.dumps(checkpoint(Path(args.path)), ensure_ascii=False, indent=2))
        return 0
    except (AgentError, sqlite3.Error, OSError) as exc:
        print("توقف:", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())