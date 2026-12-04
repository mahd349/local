# D:\Python\farsi\contexttest.py
"""Offline check of follow-up resolution."""
from __future__ import annotations

import argparse
import uuid
from pathlib import Path

from agent.config import TMP_DIR, ensure_dirs

from . import context, session

ANCHOR = "فایل‌های مالیاتی پارسال را پیدا کن"
FOLLOWUP = "اونو خلاصه کن"


def run() -> int:
    ensure_dirs()
    db_path = TMP_DIR / f"contexttest-{uuid.uuid4().hex}.db"
    failures = 0
    db = session.connect(db_path)

    def check(name: str, condition: bool) -> None:
        nonlocal failures
        if condition:
            print(f"  ✓ {name}")
        else:
            failures += 1
            print(f"  ✗ {name}")

    try:
        chat = session.create_session(db)
        check("پیام بلند مستقل است",
              context.resolve(db, chat["id"], ANCHOR)["reason"] == "standalone")
        check("ارجاع بدون تاریخچه لنگر ندارد",
              context.resolve(db, chat["id"], FOLLOWUP)["reason"] == "no-anchor")
        session.add_message(db, chat["id"], "user", ANCHOR)
        first = context.resolve(db, chat["id"], FOLLOWUP)
        check("ارجاع به لنگر وصل شد", first["used"] and first["anchor"] == ANCHOR)
        check("متن مؤثر با لنگر شروع می‌شود", first["text"].startswith(ANCHOR))
        session.add_message(db, chat["id"], "user", FOLLOWUP)
        chain = context.resolve(db, chat["id"], "چرا؟")
        check("زنجیرهٔ ارجاع لنگر اصلی را نگه می‌دارد", chain["anchor"] == ANCHOR)
        check("سلام کوتاه ارجاع نیست",
              context.resolve(db, chat["id"], "سلام")["reason"] == "standalone")
        other = session.create_session(db)
        session.add_message(db, other["id"], "assistant", ANCHOR)
        check("پاسخ دستیار لنگر نمی‌شود",
              context.resolve(db, other["id"], FOLLOWUP)["reason"] == "no-anchor")
    finally:
        db.close()
        for suffix in ("", "-wal", "-shm"):
            Path(str(db_path) + suffix).unlink(missing_ok=True)
    print("نتیجه:", "سالم" if failures == 0 else f"{failures} مورد ناموفق")
    return 0 if failures == 0 else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="farsi.contexttest", description="تست آفلاین زمینهٔ گفت‌وگو"
    )
    parser.parse_args(argv)
    return run()


if __name__ == "__main__":
    raise SystemExit(main())