# D:\Python\farsi\benchtest.py
"""Offline check of the benchmark machinery on synthetic items."""
from __future__ import annotations

import argparse
import json
import uuid
from pathlib import Path

from agent.config import TMP_DIR, ensure_dirs

from . import bench


def run() -> int:
    ensure_dirs()
    db_path = TMP_DIR / f"bench-{uuid.uuid4().hex}.db"
    items_path = TMP_DIR / f"bench-items-{uuid.uuid4().hex}.json"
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
        items = [
            {"id": 1, "kind": "route", "text": "فایل مالیات را پیدا کن", "expect": "find_files"},
            {"id": 2, "kind": "route", "text": "معنی شیر را بگو", "expect": "sense"},
            {"id": 3, "kind": "route", "text": "سلام", "expect": "find_files"},
            {"id": 4, "kind": "relation", "text": "اگر باران ببارد آنگاه زمین خیس می شود", "expect": "condition"},
            {"id": 5, "kind": "relation", "text": "هوا صاف است", "expect": "condition"},
        ]
        items_path.write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
        loaded = bench.load_items(items_path)
        check("پرسش‌ها بارگذاری شد", len(loaded) == 5)
        report = bench.run(loaded)
        check("شمار پرسش‌ها درست است", report["items"] == 5)
        check("دقت کلی محاسبه شد", report["accuracy"] == 0.6)
        check("گلوگاه پیدا شد", report["bottleneck"] in ("route", "relation"))
        route = next(c for c in report["components"] if c["kind"] == "route")
        check("خطای فرمان‌رو شمرده شد", route["correct"] == 2 and len(route["failures"]) == 1)
        relation = next(c for c in report["components"] if c["kind"] == "relation")
        check("خطای رابطه شمرده شد", relation["correct"] == 1)
        db = bench.connect(db_path)
        run_id = bench.store(db, report)
        check("اجرا ذخیره شد", run_id > 0)
        check("تاریخچه کار می‌کند", len(bench.history(db)) == 1)
        bad = [{"id": 9, "kind": "unknown", "text": "x", "expect": "y"}]
        try:
            bench.run(bad)
            check("نوع ناشناخته رد شد", False)
        except Exception:
            check("نوع ناشناخته رد شد", True)
    finally:
        if db is not None:
            db.close()
        for item in (db_path, items_path):
            for suffix in ("", "-wal", "-shm", "-journal"):
                Path(str(item) + suffix).unlink(missing_ok=True)
    print("نتیجه:", "سالم" if failures == 0 else f"{failures} مورد ناموفق")
    return 0 if failures == 0 else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="farsi.benchtest", description="تست آفلاین بنچمارک"
    )
    parser.parse_args(argv)
    return run()


if __name__ == "__main__":
    raise SystemExit(main())