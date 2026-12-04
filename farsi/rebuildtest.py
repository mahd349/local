# D:\Python\farsi\rebuildtest.py
"""Offline check of the one-pass rebuild, its filters and its resume point."""
from __future__ import annotations

import argparse
import sqlite3
import uuid
import time
from pathlib import Path

from agent.config import TMP_DIR, ensure_dirs

from . import rebuild

SCHEMA = """
CREATE TABLE terms(term TEXT PRIMARY KEY, freq REAL, docs INTEGER, updated_ts REAL);
CREATE TABLE pairs(a TEXT, b TEXT, n REAL, PRIMARY KEY(a,b));
CREATE INDEX idx_pairs_a ON pairs(a, n DESC);
CREATE TABLE grams(prev TEXT, nxt TEXT, n REAL, PRIMARY KEY(prev,nxt));
CREATE TABLE phrases(phrase TEXT PRIMARY KEY, n REAL, npmi REAL, updated_ts REAL);
CREATE TABLE meta(mkey TEXT PRIMARY KEY, mvalue TEXT);
"""


def _build(path: Path) -> None:
    db = sqlite3.connect(str(path))
    db.executescript(SCHEMA)
    db.execute("INSERT INTO terms VALUES('a', 10, 5, 0)")
    db.execute("INSERT INTO meta VALUES('totals', '{\"tokens\": 999}')")
    for index in range(6):
        db.execute("INSERT INTO pairs VALUES('a', ?, ?)",
                   (f"a{index}", 50.0 - index))
    for index in range(4):
        db.execute("INSERT INTO pairs VALUES('a', ?, 1.0)", (f"weak{index}",))
    for index in range(3):
        db.execute("INSERT INTO pairs VALUES('b', ?, ?)",
                   (f"b{index}", 30.0 - index))
    db.execute("INSERT INTO grams VALUES('a', 'b', 9.0)")
    db.execute("INSERT INTO grams VALUES('a', 'c', 1.0)")
    db.commit()
    db.close()


def run() -> int:
    ensure_dirs()
    path = TMP_DIR / f"rebuild-{uuid.uuid4().hex}.db"
    out = path.with_name(path.stem + "-new.db")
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
        db = sqlite3.connect(str(path))
        db.row_factory = sqlite3.Row
        rows = list(rebuild.iter_pairs(db, min_pair=2.0, keep=3))
        check("ضعیف‌ها رد شدند", all(n >= 2.0 for _, _, n in rows))
        check("سقف هر واژه اعمال شد",
              sum(1 for a, _, _ in rows if a == "a") == 3)
        check("قوی‌ترین‌ها ماندند",
              [b for a, b, _ in rows if a == "a"] == ["a0", "a1", "a2"])
        check("واژهٔ دیگر کامل ماند",
              sum(1 for a, _, _ in rows if a == "b") == 3)
        resumed = list(rebuild.iter_pairs(db, min_pair=2.0, keep=3, start="b"))
        check("ادامه از نقطهٔ ذخیره", {a for a, _, _ in resumed} == {"b"})
        grams = list(rebuild.iter_grams(db, min_pair=2.0))
        check("دوتایی ضعیف رد شد", grams == [("a", "b", 9.0)])
        db.close()

        target = sqlite3.connect(str(out))
        target.row_factory = sqlite3.Row
        source = sqlite3.connect(str(path))
        source.row_factory = sqlite3.Row
        rebuild._prepare(target, source)
        rebuild._copy_small(target, source, "terms", "term,freq,docs,updated_ts")
        rebuild._copy_small(target, source, "meta", "mkey,mvalue")
        rebuild._drain(target, rebuild.iter_pairs(source, min_pair=2.0, keep=3), "pairs", "a,b,n", 	"pairs", 2, 600.0, time.time())
        kept = target.execute("SELECT COUNT(*) FROM pairs").fetchone()[0]
        totals = target.execute(
            "SELECT mvalue FROM meta WHERE mkey='totals'").fetchone()[0]
        check("فایل نو درست پر شد", kept == 6)
        check("آمار پیکره دست‌نخورده ماند", "999" in totals)
        target.close()
        source.close()
    finally:
        for item in (path, out):
            for suffix in ("", "-wal", "-shm", "-journal"):
                Path(str(item) + suffix).unlink(missing_ok=True)
    print("نتیجه:", "سالم" if failures == 0 else f"{failures} مورد ناموفق")
    return 0 if failures == 0 else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="farsi.rebuildtest", description="تست آفلاین بازسازی"
    )
    parser.parse_args(argv)
    return run()


if __name__ == "__main__":
    raise SystemExit(main())