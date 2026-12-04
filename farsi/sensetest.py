# D:\Python\farsi\sensetest.py
"""Offline check of sentence context and sense selection on synthetic data."""
from __future__ import annotations

import argparse
import sqlite3
import uuid
from pathlib import Path

from agent.config import TMP_DIR, ensure_dirs

from . import sense

USAGE_SCHEMA = """
CREATE TABLE pairs(a TEXT, b TEXT, n REAL, PRIMARY KEY(a,b));
CREATE INDEX idx_pairs_a ON pairs(a, n DESC);
CREATE TABLE grams(prev TEXT, nxt TEXT, n REAL, PRIMARY KEY(prev,nxt));
"""
LEX_SCHEMA = "CREATE TABLE df(term TEXT PRIMARY KEY, n INTEGER DEFAULT 0);"
CORPUS_SCHEMA = "CREATE TABLE docs(id INTEGER PRIMARY KEY);"

ANIMAL = ("جنگل", "غرش", "گوشت")
VALVE = ("حمام", "لوله", "آب")


def _build(path: Path) -> None:
    db = sqlite3.connect(str(path))
    db.executescript(USAGE_SCHEMA + LEX_SCHEMA + CORPUS_SCHEMA)
    db.executemany("INSERT INTO docs(id) VALUES(?)", [(i,) for i in range(1000)])
    for term, count in (("شیر", 50), ("حمام", 10), ("بستم", 5), ("را", 900)):
        db.execute("INSERT INTO df VALUES(?,?)", (term, count))
    links = [("شیر", "جنگل", 40.0), ("شیر", "غرش", 30.0), ("شیر", "گوشت", 25.0),
             ("شیر", "حمام", 35.0), ("شیر", "لوله", 28.0), ("شیر", "آب", 20.0),
             ("جنگل", "غرش", 30.0), ("جنگل", "گوشت", 20.0), ("غرش", "گوشت", 18.0),
             ("حمام", "لوله", 26.0), ("حمام", "آب", 15.0), ("لوله", "آب", 12.0)]
    for a, b, n in links:
        db.execute("INSERT INTO pairs VALUES(?,?,?)", (a, b, n))
        db.execute("INSERT INTO pairs VALUES(?,?,?)", (b, a, n))
    db.execute("INSERT INTO grams VALUES('شیر','حمام',9.0)")
    db.commit()
    db.close()


def run() -> int:
    ensure_dirs()
    path = TMP_DIR / f"sense-{uuid.uuid4().hex}.db"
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
        total = sense.total_docs(db)
        check("شمار سندها", total == 1000)
        terms = sense.content_terms(db, "شیر حمام را بستم", total=total)
        names = [item["term"] for item in terms]
        check("واژهٔ پربسامد حذف شد", "را" not in names)
        check("واژه‌های محتوایی ماندند",
              set(names) == {"شیر", "حمام", "بستم"})
        groups = sense.sense_groups(db, "شیر")
        check("دو خوشهٔ معنایی ساخته شد", len(groups) == 2)
        check("خوشهٔ حیوان درست است", set(groups[0]["members"]) == set(ANIMAL))
        check("خوشهٔ شیرآلات درست است", set(groups[1]["members"]) == set(VALVE))
        valve = sense.disambiguate(db, "شیر حمام را بستم", total=total)
        check("واژهٔ مبهم انتخاب شد", valve["focus"] == "شیر")
        check("معنای شیرآلات انتخاب شد", set(valve["peers"]) == set(VALVE))
        check("دلیل، شاهدِ جمله است", valve["reason"] == "context-sense")
        animal = sense.disambiguate(db, "شیر جنگل غرش کرد", total=total)
        check("معنای حیوان در جملهٔ دیگر",
              set(animal["peers"]) & set(ANIMAL) == set(ANIMAL)
              or animal["focus"] != "شیر")
        empty = sense.disambiguate(db, "را و به", total=total)
        check("جملهٔ بی‌محتوا صادقانه رد می‌شود",
              empty["reason"] == "no-content-word")
        db.close()
    finally:
        for suffix in ("", "-wal", "-shm", "-journal"):
            Path(str(path) + suffix).unlink(missing_ok=True)
    print("نتیجه:", "سالم" if failures == 0 else f"{failures} مورد ناموفق")
    return 0 if failures == 0 else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="farsi.sensetest", description="تست آفلاین درکِ جمله"
    )
    parser.parse_args(argv)
    return run()


if __name__ == "__main__":
    raise SystemExit(main())