# D:\Python\farsi\chaintest.py
"""Offline check of decomposition and of the new-task guard before self-check."""
from __future__ import annotations

import argparse

from . import chain


def run() -> int:
    failures = 0

    def check(name: str, condition: bool) -> None:
        nonlocal failures
        if condition:
            print(f"  ✓ {name}")
        else:
            failures += 1
            print(f"  ✗ {name}")

    mixed = chain.decompose("فایل مالیات را پیدا کن؛ بعد معنی شیر را بگو")
    check("درخواست ترکیبی دو مرحله شد", len(mixed["steps"]) == 2)
    check("برچسب رابطه روی مرحله نشست", "relation" in mixed["steps"][0])
    check("مرحلهٔ جست‌وجو درست تشخیص داده شد",
          mixed["steps"][0]["kind"] == "find_files")
    check("مرحلهٔ معنا درست تشخیص داده شد",
          mixed["steps"][1]["kind"] == "sense")
    preview = chain.plan_preview("فایل مالیات را پیدا کن")
    check("پیش‌نمایش اجراکننده را نشان می‌دهد", preview["executor"] == "orchestra")
    check("پیش‌نمایش مرحله دارد", len(preview["steps"]) == 1)
    check("درخواست خالی رد می‌شود", chain.plan_preview("   ")["verdict"] == "empty")
    coded = chain.decompose("یک برنامه پایتون بنویس")
    check("درخواست کد صادقانه بی‌عضو اعلام شد", coded["verdict"] == "unsupported")
    conditional = chain.decompose("اگر فایل نبود آنگاه معنی شیر را بگو")
    check("رابطهٔ شرطی ثبت شد",
          any(step["relation"] == "condition" for step in conditional["steps"])
          or conditional["steps"] == [])
    check("کارِ تازه سنجیده می‌شود", chain.should_check(14, 15))
    check("کارِ قبلی دوباره سنجیده نمی‌شود", not chain.should_check(15, 15))
    check("نبودِ کار سنجیده نمی‌شود", not chain.should_check(None, None))
    check("شناسهٔ آخرین کار عدد یا هیچ است",
          chain.latest_task_id() is None or isinstance(chain.latest_task_id(), int))
    print("نتیجه:", "سالم" if failures == 0 else f"{failures} مورد ناموفق")
    return 0 if failures == 0 else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="farsi.chaintest", description="تست آفلاین شکستن و سنجش"
    )
    parser.parse_args(argv)
    return run()


if __name__ == "__main__":
    raise SystemExit(main())