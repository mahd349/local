# D:\Python\farsi\hotsettest.py
"""Offline check of hot-set selection, memory lookups and graph fallback."""
from __future__ import annotations

import argparse
import json
import sqlite3
import uuid
from pathlib import Path

from agent.config import TMP_DIR, ensure_dirs

from . import hotset

SCHEMA = """
CREATE TABLE terms(term TEXT PRIMARY KEY, freq REAL, docs INTEGER, updated_ts REAL);
CREATE TABLE assoc(a TEXT, b TEXT, w REAL, n REAL, PRIMARY KEY(a,b));
CREATE INDEX idx_assoc_a ON assoc(a, w DESC);
"""


def _build(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(str(path))
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    rows = [("در", 900), ("است", 850), ("شیر", 50), ("حمام", 10), ("جنگل", 8)]
    for term, docs in rows:
        db.execute("INSERT INTO terms VALUES(?,?,?,0)", (term, float(docs), docs))
    links = [("شیر", "حمام", 0.40), ("شیر", "جنگل", 0.30),
             ("حمام", "شیر", 0.40), ("جنگل", "شیر", 0.30),
             ("غرش", "شیر", 0.12)]
    for a, b, w in links:
        db.execute("INSERT INTO assoc VALUES(?,?,?,1)", (a, b, w))
    db.commit()
    return db


def run() -> int:
    ensure_dirs()
    path = TMP_DIR / f"hotset-{uuid.uuid4().hex}.db"
    failures = 0

    def check(name: str, condition: bool) -> None:
        nonlocal failures
        if condition:
            print(f"  ✓ {name}")
        else:
            failures += 1
            print(f"  ✗ {name}")

    db = None
    try:
        db = _build(path)
        chosen = hotset.select_terms(db, total=1000, limit=10,
                                     max_df_ratio=0.20, seeds=[])
        check("واژهٔ پربسامد کنار رفت", "در" not in chosen and "است" not in chosen)
        check("واژهٔ مفید ماند", "شیر" in chosen and "حمام" in chosen)
        seeded = hotset.select_terms(db, total=1000, limit=10,
                                     max_df_ratio=0.20, seeds=["در"])
        check("واژهٔ سفارشی جای خودش را دارد", seeded[0] == "در")
        graph = {}
        for word in chosen:
            rows = db.execute(
                "SELECT b, w FROM assoc WHERE a=? ORDER BY w DESC LIMIT ?",
                (word, 2)).fetchall()
            if rows:
                graph[word] = [[r["b"], float(r["w"])] for r in rows]
        payload = {"version": hotset.VERSION, "k": 2, "total_docs": 1000,
                   "terms": graph}
        hot = hotset.HotSet(payload, db)
        found = hot.neighbors("شیر", 2)
        check("همسایه از حافظه آمد", hot.hits == 1 and len(found) == 2)
        check("قوی‌ترین همسایه اول است", found[0]["term"] == "حمام")
        check("وزن معنایی است نه شمار خام", found[0]["w"] == 0.40)
        check("واژهٔ بیرونِ مجموعه به گراف رفت",
              hot.neighbors("غرش", 5)[0]["term"] == "شیر" and hot.misses == 1)
        check("وزنِ رفت درست است", hot.weight("شیر", "حمام") == 0.40)
        check("وزنِ برگشت هم پیدا می‌شود", hot.weight("حمام", "شیر") == 0.40)
        check("وزنِ غرش از گراف آمد", hot.weight("غرش", "شیر") == 0.12)
        check("جفتِ ناشناخته وزن ندارد", hot.weight("شیر", "نادیده") == 0.0)
        check("وزنِ واژه با خودش صفر است", hot.weight("شیر", "شیر") == 0.0)
        target = path.with_name(path.stem + ".json")
        target.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        check("بارگذاری از فایل کار می‌کند", hotset.HotSet.load(target).has("شیر"))
        target.unlink(missing_ok=True)
    finally:
        if db is not None:
            db.close()
        for suffix in ("", "-wal", "-shm", "-journal"):
            Path(str(path) + suffix).unlink(missing_ok=True)
    print("نتیجه:", "سالم" if failures == 0 else f"{failures} مورد ناموفق")
    return 0 if failures == 0 else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="farsi.hotsettest", description="تست آفلاین مجموعهٔ گرم"
    )
    parser.parse_args(argv)
    return run()


if __name__ == "__main__":
    raise SystemExit(main())