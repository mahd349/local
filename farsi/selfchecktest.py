# D:\Python\farsi\selfchecktest.py
"""Offline check that queued steps and stale files never count as success."""
from __future__ import annotations

import argparse
import os
import sqlite3
import time
import uuid
from pathlib import Path

from agent.config import TMP_DIR, ensure_dirs

from . import selfcheck

SCHEMA = """
CREATE TABLE tasks(id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, request TEXT,
                   recipe TEXT, status TEXT, detail TEXT);
CREATE TABLE steps(id INTEGER PRIMARY KEY AUTOINCREMENT, task_id INTEGER,
                   idx INTEGER, skill TEXT, args TEXT, status TEXT,
                   output TEXT, detail TEXT, seconds REAL);
CREATE TABLE board(id INTEGER PRIMARY KEY AUTOINCREMENT, task_id INTEGER,
                   idx INTEGER, name TEXT, type TEXT, value TEXT,
                   member TEXT, ts REAL);
"""


def _task(db, *, status="ok", request="متن را یادداشت کن", steps=(), board=(),
          ts=None):
    started = time.time() if ts is None else ts
    cursor = db.execute(
        "INSERT INTO tasks(ts, request, recipe, status) VALUES(?,?,?,?)",
        (started, request, "web_to_note", status))
    task_id = int(cursor.lastrowid)
    for idx, skill, state, output, detail in steps:
        db.execute(
            "INSERT INTO steps(task_id, idx, skill, args, status, output, detail) "
            "VALUES(?,?,?,?,?,?,?)",
            (task_id, idx, skill, "{}", state, output, detail))
    for idx, name, value in board:
        db.execute(
            "INSERT INTO board(task_id, idx, name, type, value, member, ts) "
            "VALUES(?,?,?,?,?,?,?)",
            (task_id, idx, name, "path", value, "web", started))
    db.commit()
    return task_id, started


def run() -> int:
    ensure_dirs()
    path = TMP_DIR / f"selfcheck-{uuid.uuid4().hex}.db"
    good = TMP_DIR / f"note-good-{uuid.uuid4().hex}.txt"
    empty = TMP_DIR / f"note-empty-{uuid.uuid4().hex}.txt"
    stale = TMP_DIR / f"note-stale-{uuid.uuid4().hex}.txt"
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
        good.write_text("یادداشت واقعی", encoding="utf-8")
        empty.write_text("", encoding="utf-8")
        stale.write_text("قدیمی", encoding="utf-8")
        old = time.time() - 10000
        os.utime(stale, (old, old))
        check("مسیر از متن بیرون کشیده شد",
              selfcheck.paths_in("saved D:/Work/note.txt done") == ["D:/Work/note.txt"])
        check("فایلِ تازه و پر پذیرفته شد",
              selfcheck.artifact(str(good), time.time() - 5)["ok"])
        check("فایلِ خالی رد شد", not selfcheck.artifact(str(empty), 0)["ok"])
        check("فایلِ کهنه رد شد",
              not selfcheck.artifact(str(stale), time.time())["ok"])
        check("فایلِ ناموجود رد شد",
              not selfcheck.artifact(str(TMP_DIR / "missing-xyz.txt"), 0)["ok"])
        db = sqlite3.connect(str(path))
        db.row_factory = sqlite3.Row
        db.executescript(SCHEMA)
        queued, _ = _task(db, steps=[(1, "ahk.google", "ok", "", "queued"),
                                     (2, "sys.wait", "ok", "", "waited")])
        rows = db.execute("SELECT * FROM steps WHERE task_id=?", (queued,)).fetchall()
        task = db.execute("SELECT * FROM tasks WHERE id=?", (queued,)).fetchone()
        judged = selfcheck.judge({"task": dict(task),
                                  "steps": [dict(r) for r in rows], "board": []})
        check("کارِ فقط صف‌شده تأیید نشد", judged["verdict"] == "unverified")
        real, started = _task(db, steps=[(1, "note.append", "ok", str(good), "exit=0")])
        rows = db.execute("SELECT * FROM steps WHERE task_id=?", (real,)).fetchall()
        task = db.execute("SELECT * FROM tasks WHERE id=?", (real,)).fetchone()
        judged = selfcheck.judge({"task": dict(task),
                                  "steps": [dict(r) for r in rows], "board": []})
        check("فایلِ واقعی تأیید شد", judged["verdict"] == "verified")
        broken, _ = _task(db, steps=[(1, "note.append", "ok", str(empty), "exit=0")])
        rows = db.execute("SELECT * FROM steps WHERE task_id=?", (broken,)).fetchall()
        task = db.execute("SELECT * FROM tasks WHERE id=?", (broken,)).fetchone()
        judged = selfcheck.judge({"task": dict(task),
                                  "steps": [dict(r) for r in rows], "board": []})
        check("فایلِ خالی ناهم‌خوان شد", judged["verdict"] == "mismatch")
        aged, _ = _task(db, steps=[(1, "note.append", "ok", str(stale), "exit=0")])
        rows = db.execute("SELECT * FROM steps WHERE task_id=?", (aged,)).fetchall()
        task = db.execute("SELECT * FROM tasks WHERE id=?", (aged,)).fetchone()
        judged = selfcheck.judge({"task": dict(task),
                                  "steps": [dict(r) for r in rows], "board": []})
        check("فایلِ کهنه ناهم‌خوان شد", judged["verdict"] == "mismatch")
        failed, _ = _task(db, status="error",
                          steps=[(1, "web.search", "error", "", "exit=1")])
        rows = db.execute("SELECT * FROM steps WHERE task_id=?", (failed,)).fetchall()
        task = db.execute("SELECT * FROM tasks WHERE id=?", (failed,)).fetchone()
        judged = selfcheck.judge({"task": dict(task),
                                  "steps": [dict(r) for r in rows], "board": []})
        check("کارِ شکست‌خورده رد شد", judged["verdict"] == "failed")
        search, _ = _task(db, request="فایل های مالیاتی را پیدا کن",
                          steps=[(1, "index.fts", "ok", "D:/a.txt", "exit=0")])
        rows = db.execute("SELECT * FROM steps WHERE task_id=?", (search,)).fetchall()
        task = db.execute("SELECT * FROM tasks WHERE id=?", (search,)).fetchone()
        judged = selfcheck.judge({"task": dict(task),
                                  "steps": [dict(r) for r in rows], "board": []})
        check("جست‌وجو با خروجی تأیید شد", judged["verdict"] == "verified")
        check("خواستهٔ یادداشت فایل می‌خواهد",
              selfcheck.requirement("متن را یادداشت کن") == "artifact")
        check("خواستهٔ جست‌وجو خروجی می‌خواهد",
              selfcheck.requirement("فایل مالیات را پیدا کن") == "output")
    finally:
        if db is not None:
            db.close()
        for item in (path, good, empty, stale):
            for suffix in ("", "-wal", "-shm", "-journal"):
                Path(str(item) + suffix).unlink(missing_ok=True)
    print("نتیجه:", "سالم" if failures == 0 else f"{failures} مورد ناموفق")
    return 0 if failures == 0 else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="farsi.selfchecktest", description="تست آفلاین خودسنجی"
    )
    parser.parse_args(argv)
    return run()


if __name__ == "__main__":
    raise SystemExit(main())