# D:\Python\farsi\maintenancetest.py
"""Offline check of slimming and compaction on a synthetic database."""
from __future__ import annotations

import argparse
import sqlite3
import uuid
from pathlib import Path

from agent.config import TMP_DIR, ensure_dirs

from . import maintenance

SCHEMA = """
CREATE TABLE terms(term TEXT PRIMARY KEY, freq REAL, docs INTEGER, updated_ts REAL);
CREATE TABLE pairs(a TEXT, b TEXT, n REAL, PRIMARY KEY(a,b));
CREATE INDEX idx_pairs_a ON pairs(a, n DESC);
CREATE INDEX idx_pairs_b ON pairs(b, n DESC);
CREATE TABLE grams(prev TEXT, nxt TEXT, n REAL, PRIMARY KEY(prev,nxt));
CREATE TABLE meta(mkey TEXT PRIMARY KEY, mvalue TEXT);
"""


def _build(path: Path) -> None:
    db = sqlite3.connect(str(path))
    db.executescript(SCHEMA)
    db.execute("INSERT INTO terms VALUES('x', 100, 10, 0)")
    db.execute("INSERT INTO meta VALUES('totals', '{}')")
    for index in range(10):
        db.execute("INSERT INTO pairs VALUES('x', ?, ?)",
                   (f"strong{index}", 100.0 - index))
    for index in range(5):
        db.execute("INSERT INTO pairs VALUES('x', ?, 1.0)", (f"weak{index}",))
    db.execute("INSERT INTO pairs VALUES('y', 'z', 1.0)")
    db.execute("INSERT INTO grams VALUES('x', 'y', 1.0)")
    db.execute("INSERT INTO grams VALUES('y', 'z', 9.0)")
    db.commit()
    db.close()


def run() -> int:
    ensure_dirs()
    path = TMP_DIR / f"maint-{uuid.uuid4().hex}.db"
    failures = 0

    def check(name: str, condition: bool) -> None:
        nonlocal failures
        if condition:
            print(f"  ✓ {name}")
        else:
            failures += 1
            print(f"  ✗ {name}")

    try:
        _build(path)
        info = maintenance.preview(path, min_pair=2.0, keep=4)
        check("پیش‌نمایش جفت ضعیف", info["pairs_weak"] == 6)
        check("پیش‌نمایش گرم ضعیف", info["grams_weak"] == 1)
        result = maintenance.slim(path, min_pair=2.0, keep=4, batch=2)
        check("جفت‌های ضعیف حذف شد", result["pairs_weak_removed"] == 6)
        check("سقف همسایه اعمال شد", result["pairs_trimmed"] == 6)
        check("باقی‌مانده درست", result["pairs_after"] == 4)
        db = sqlite3.connect(str(path))
        kept = {row[0] for row in db.execute("SELECT b FROM pairs WHERE a='x'")}
        db.close()
        check("قوی‌ترین‌ها ماندند",
              kept == {"strong0", "strong1", "strong2", "strong3"})
        packed = maintenance.compact(path, drop_old=True)
        check("فایل فشرده جایگزین شد", path.exists() and packed["size_mb"] >= 0)
        check("پشتیبان موقت پاک شد", not path.with_name(f"{path.stem}-old.db").exists())
    finally:
        for suffix in ("", "-wal", "-shm", "-journal"):
            Path(str(path) + suffix).unlink(missing_ok=True)
        path.with_name(f"{path.stem}-compact.db").unlink(missing_ok=True)
    print("نتیجه:", "سالم" if failures == 0 else f"{failures} مورد ناموفق")
    return 0 if failures == 0 else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="farsi.maintenancetest", description="تست آفلاین سبک‌سازی"
    )
    parser.parse_args(argv)
    return run()


if __name__ == "__main__":
    raise SystemExit(main())