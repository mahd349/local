# D:\Python\farsi\discoursetest.py
"""Offline check of clause relations and pattern mining."""
from __future__ import annotations

import argparse
import sqlite3
import uuid
from pathlib import Path

from agent.config import TMP_DIR, ensure_dirs

from . import discourse


def run() -> int:
    ensure_dirs()
    path = TMP_DIR / f"discourse-{uuid.uuid4().hex}.db"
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
        conditional = discourse.relations("اگر باران ببارد آنگاه زمین خیس می شود")
        check("شرط تشخیص داده شد",
              len(conditional) == 1 and conditional[0]["relation"] == "condition")
        check("حرفِ ربط جفت ثبت شد", conditional[0]["paired"] == "انگاه"
              or conditional[0]["paired"] == "آنگاه")
        check("دو طرف پر است",
              bool(conditional[0]["left"]) and bool(conditional[0]["right"]))
        contrast = discourse.relations("هوا سرد است اما آفتاب می تابد")
        check("تضاد تشخیص داده شد",
              any(item["relation"] == "contrast" for item in contrast))
        sequence = discourse.relations("اول فایل را باز کن سپس آن را بخوان")
        check("ترتیب تشخیص داده شد",
              any(item["relation"] == "sequence" for item in sequence))
        cause = discourse.relations("زمین خیس است زیرا باران باریده است")
        check("علت تشخیص داده شد",
              any(item["relation"] == "cause" for item in cause))
        addition = discourse.relations("گزارش آماده است همچنین نمودار ساخته شد")
        check("افزودن تشخیص داده شد",
              any(item["relation"] == "addition" for item in addition))
        check("پس از نتیجه شمرده نمی‌شود",
              not any(item["relation"] == "condition"
                      for item in discourse.relations("پس از ظهر به خانه رسیدم")))
        check("طرفِ کوتاه رد می‌شود",
              discourse.relations("اما برو") == [])
        check("جملهٔ بی‌رابطه خالی است",
              discourse.relations("هوا امروز صاف است") == [])
        read = lambda word: 0 if word != "__ceiling__" else 100
        words = discourse.side_terms("باران ببارد زمین خیس", read)
        check("واژهٔ محتوایی گرفته شد", "باران" in words and "زمین" in words)
        check("حرفِ ربط به‌عنوان محتوا نمی‌آید",
              "اما" not in discourse.side_terms("اما باران زمین", read))
        db = discourse.connect(path)
        item = conditional[0]
        discourse._record(db, item, 1, "اگر باران ببارد آنگاه زمین خیس می شود", read)
        discourse._record(db, item, 2, "اگر باران ببارد آنگاه زمین خیس می شود", read)
        db.commit()
        row = db.execute("SELECT n, first_doc, last_doc FROM patterns").fetchone()
        check("شمار الگو زیاد شد", row["n"] == 2)
        check("نخستین و آخرین سند ثبت شد",
              row["first_doc"] == 1 and row["last_doc"] == 2)
        counted = db.execute("SELECT COUNT(*) FROM pattern_terms").fetchone()[0]
        check("واژه‌های دو طرف ذخیره شد", counted > 0)
        discourse._meta_set(db, "last_doc", "2")
        db.commit()
        check("مکان‌نما برای ادامه ذخیره شد",
              discourse._meta_get(db, "last_doc", "0") == "2")
    finally:
        if db is not None:
            db.close()
        for suffix in ("", "-wal", "-shm", "-journal"):
            Path(str(path) + suffix).unlink(missing_ok=True)
    print("نتیجه:", "سالم" if failures == 0 else f"{failures} مورد ناموفق")
    return 0 if failures == 0 else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="farsi.discoursetest", description="تست آفلاین اسکلت چندجمله‌ای"
    )
    parser.parse_args(argv)
    return run()


if __name__ == "__main__":
    raise SystemExit(main())