# D:\Python\farsi\routertest.py
"""Offline check of clause splitting, routing and safe query building."""
from __future__ import annotations

import argparse
import sqlite3
import uuid
from pathlib import Path

from agent.config import TMP_DIR, ensure_dirs

from . import router

SCHEMA = """
CREATE TABLE files(path TEXT PRIMARY KEY, name TEXT, ext TEXT, size INTEGER,
                   mtime REAL, kind TEXT, quality TEXT, indexed_ts REAL);
CREATE VIRTUAL TABLE fts USING fts5(path UNINDEXED, name, content,
    tokenize='unicode61 remove_diacritics 2');
"""


def run() -> int:
    ensure_dirs()
    path = TMP_DIR / f"router-{uuid.uuid4().hex}.db"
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
        check("جملهٔ ساده یک مرحله است",
              len(router.split_clauses("سلام چطوری")) == 1)
        check("نقطه‌ویرگول جدا می‌کند",
              len(router.split_clauses("فایل را پیدا کن؛ بعد خلاصه کن")) == 2)
        check("سپس جدا می‌کند",
              len(router.split_clauses("اول بگرد سپس بگو")) == 2)
        check("متن خالی مرحله ندارد", router.split_clauses("   ") == [])
        check("درخواست فایل درست تشخیص داده شد",
              router.classify("فایل های مالیاتی را پیدا کن")[0] == "find_files")
        check("درخواست معنا درست تشخیص داده شد",
              router.classify("شیر یعنی چه")[0] == "sense")
        check("گفت‌وگوی ساده پیش‌فرض است",
              router.classify("سلام چطوری")[0] == "talk")
        coded = router.plan("یک برنامه پایتون بنویس")
        check("درخواست کد صادقانه بی‌عضو اعلام شد",
              coded["verdict"] == "unsupported"
              and coded["unsupported"][0]["kind"] == "code")
        mixed = router.plan("فایل مالیات را پیدا کن؛ بعد معنی شیر را بگو")
        check("درخواست ترکیبی چند مرحله شد", len(mixed["plan"]["steps"]) == 2
              if "plan" in mixed else len(mixed["steps"]) == 2)
        check("متن خالی رد می‌شود", router.plan("")["verdict"] == "empty")
        words = router.query_terms("فایل های مالیاتی پارسال را پیدا کن",
                                   ["فایل", "پیدا"])
        check("واژهٔ راهنما از پرس‌وجو حذف شد",
              "فایل" not in words and "پیدا" not in words)
        check("واژهٔ کوتاه حذف شد", "را" not in words)
        check("واژهٔ محتوایی ماند", "مالیاتی" in words and "پارسال" in words)
        check("نقل‌قول فرار داده شد",
              router.fts_query(['a"b']) == '"a""b"')
        wrapped = router.envelope("سلام")
        check("پاکت پیام معتبر است",
              len(wrapped["message_id"]) == 32 and wrapped["plan"]["steps"])
        db = sqlite3.connect(str(path))
        db.row_factory = sqlite3.Row
        db.executescript(SCHEMA)
        db.execute("INSERT INTO fts(path, name, content) VALUES(?,?,?)",
                   ("D:/Books/base10.txt", "base10", "مالیاتی پارسال گزارش"))
        db.commit()
        rows = db.execute(
            "SELECT path FROM fts WHERE fts MATCH ? ORDER BY rank LIMIT ?",
            (router.fts_query(["مالیاتی"]), 5)).fetchall()
        check("جست‌وجوی فهرست کار می‌کند",
              len(rows) == 1 and rows[0]["path"] == "D:/Books/base10.txt")
        check("پرس‌وجوی خالی جست‌وجو نمی‌کند",
              router.search("")["reason"] == "empty-query")
    finally:
        if db is not None:
            db.close()
        for suffix in ("", "-wal", "-shm", "-journal"):
            Path(str(path) + suffix).unlink(missing_ok=True)
    print("نتیجه:", "سالم" if failures == 0 else f"{failures} مورد ناموفق")
    return 0 if failures == 0 else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="farsi.routertest", description="تست آفلاین فرمان‌رو"
    )
    parser.parse_args(argv)
    return run()


if __name__ == "__main__":
    raise SystemExit(main())