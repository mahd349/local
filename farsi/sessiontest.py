# D:\Python\farsi\sessiontest.py
"""Offline check of the message envelope, the mode firewall and session memory."""
from __future__ import annotations

import argparse
import time
import uuid
from pathlib import Path

from agent.config import TMP_DIR, ensure_dirs
from agent.errors import AgentError

from . import bus, session

CASES: list[tuple[str, object]] = []


def case(name: str):
    def wrap(func):
        CASES.append((name, func))
        return func
    return wrap


def _raises(func, *args, **kwargs) -> None:
    try:
        func(*args, **kwargs)
    except AgentError:
        return
    raise AssertionError(f"{func.__name__} باید خطا می‌داد ولی نداد")


@case("قالب پیام سالم")
def _envelope() -> None:
    message = bus.new_message("ui", "farsi", "user_message", payload={"text": "سلام"})
    assert bus.loads(bus.dumps(message))["id"] == message["id"], "رفت‌وبرگشت جیسون"
    answer = bus.reply(message, "farsi", "reply", payload={"text": "علیک"})
    assert answer["trace_id"] == message["trace_id"], "ردپا باید یکی بماند"
    assert answer["target"] == "ui", "گیرندهٔ پاسخ"


@case("قالب پیام ناسالم رد می‌شود")
def _bad_envelope() -> None:
    _raises(bus.new_message, "ui", "ghost", "reply")
    _raises(bus.new_message, "ui", "farsi", "unknown_kind")
    _raises(bus.new_message, "ui", "farsi", "reply", mode="chat")
    _raises(bus.loads, "{not json}")


@case("دیوار حالت پاسخ")
def _firewall() -> None:
    _raises(bus.guard, bus.new_message("farsi", "agent", "learn_request"))
    bus.guard(bus.new_message("farsi", "agent", "learn_request", mode=bus.MODE_LEARN))
    reading = bus.new_message("farsi", "agent", "web_fetch", mode=bus.MODE_LEARN)
    _raises(bus.guard, reading)
    reading["approved"] = True
    bus.guard(reading)


@case("نشست و ترتیب فهرست")
def _sessions(db_path: Path) -> None:
    db = session.connect(db_path)
    try:
        first = session.create_session(db, title="یکم")
        time.sleep(0.01)
        second = session.create_session(db, title="دوم", mode=bus.MODE_LEARN)
        rows = session.list_sessions(db)
        assert [r["id"] for r in rows] == [second["id"], first["id"]], "ترتیب فهرست"
        assert session.get_session(db, second["id"])["mode"] == bus.MODE_LEARN, "حالت نشست"
        _raises(session.create_session, db, mode="chat")
        _raises(session.get_session, db, 999999)
    finally:
        db.close()


@case("تاریخچهٔ چند‌نوبتی و بودجهٔ نویسه")
def _history(db_path: Path) -> None:
    db = session.connect(db_path)
    try:
        chat = session.create_session(db)
        for index in range(6):
            session.add_message(db, chat["id"],
                                "user" if index % 2 == 0 else "assistant",
                                f"پیام {index} " + "ک" * 40)
        turns = session.history(db, chat["id"], limit=4)
        assert len(turns) == 4, f"چهار نوبت خواستم، {len(turns)} گرفتم"
        assert turns[0]["text"].startswith("پیام 2"), "قدیمی‌ترینِ بازه"
        assert turns[-1]["text"].startswith("پیام 5"), "تازه‌ترینِ بازه"
        # The budget is derived from the stored length so the check cannot rot.
        size = len(turns[0]["text"])
        tight = session.history(db, chat["id"], limit=6, max_chars=size * 2)
        assert len(tight) == 2, f"با بودجهٔ {size * 2} باید دو نوبت جا شود، {len(tight)} شد"
        tiny = session.history(db, chat["id"], limit=6, max_chars=1)
        assert len(tiny) == 1, "بودجهٔ خیلی کم هم باید آخرین پیام را نگه دارد"
        assert session.get_session(db, chat["id"])["title"].startswith("پیام 0"), "نام خودکار"
        _raises(session.add_message, db, chat["id"], "robot", "سلام")
        _raises(session.add_message, db, chat["id"], "user", "   ")
    finally:
        db.close()


@case("حالت مشترک میز کار")
def _context(db_path: Path) -> None:
    db = session.connect(db_path)
    try:
        chat = session.create_session(db)
        session.context_set(db, chat["id"], "found_files", ["a.csv", "b.csv"])
        session.context_set(db, chat["id"], "found_files", ["c.csv"])
        assert session.context_get(db, chat["id"], "found_files") == ["c.csv"], "بازنویسی کلید"
        assert session.context_get(db, chat["id"], "missing", 0) == 0, "مقدار پیش‌فرض"
        assert set(session.context_all(db, chat["id"])) == {"found_files"}, "فهرست کلیدها"
        _raises(session.context_set, db, chat["id"], "  ", 1)
    finally:
        db.close()


@case("دیوار روی نشست پاسخ")
def _session_firewall(db_path: Path) -> None:
    db = session.connect(db_path)
    try:
        chat = session.create_session(db)
        _raises(session.add_message, db, chat["id"], "tool", "درس",
                meta={"kind": "learn_request"})
        _raises(session.add_message, db, chat["id"], "tool", "درس",
                meta={"kind": "made_up"})
        learner = session.create_session(db, mode=bus.MODE_LEARN)
        stored = session.add_message(db, learner["id"], "tool", "درس",
                                     meta={"kind": "learn_request"})
        assert stored["meta"]["kind"] == "learn_request", "ثبت در حالت یادگیری"
    finally:
        db.close()


@case("حذف آبشاری فقط نشست خودش")
def _cascade(db_path: Path) -> None:
    db = session.connect(db_path)
    try:
        keeper = session.create_session(db, title="نگه‌دار")
        session.add_message(db, keeper["id"], "user", "می‌مانم")
        doomed = session.create_session(db, title="حذفی")
        session.add_message(db, doomed["id"], "user", "می‌روم")
        session.context_set(db, doomed["id"], "k", 1)
        session.delete_session(db, doomed["id"])
        left = db.execute("SELECT COUNT(*) FROM messages WHERE session_id=?",
                          (doomed["id"],)).fetchone()[0]
        assert left == 0, f"پیام‌های نشست حذف‌شده باید صفر شود، {left} ماند"
        state = db.execute("SELECT COUNT(*) FROM context WHERE session_id=?",
                           (doomed["id"],)).fetchone()[0]
        assert state == 0, f"حالت نشست حذف‌شده باید صفر شود، {state} ماند"
        kept = db.execute("SELECT COUNT(*) FROM messages WHERE session_id=?",
                          (keeper["id"],)).fetchone()[0]
        assert kept == 1, "نشست دیگر نباید آسیب ببیند"
        _raises(session.get_session, db, doomed["id"])
    finally:
        db.close()


def run() -> int:
    ensure_dirs()
    failures = 0
    for name, func in CASES:
        # One file per case: a shared file lets one test see another's rows.
        db_path = TMP_DIR / f"sessiontest-{uuid.uuid4().hex}.db"
        try:
            if func.__code__.co_argcount:
                func(db_path)
            else:
                func()
        except Exception as exc:
            failures += 1
            print(f"  ✗ {name}: {exc}")
        else:
            print(f"  ✓ {name}")
        finally:
            for suffix in ("", "-wal", "-shm"):
                Path(str(db_path) + suffix).unlink(missing_ok=True)
    print("نتیجه:", "سالم" if failures == 0 else f"{failures} مورد ناموفق")
    return 0 if failures == 0 else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="farsi.sessiontest", description="تست آفلاین حافظهٔ گفت‌وگو"
    )
    parser.parse_args(argv)
    return run()


if __name__ == "__main__":
    raise SystemExit(main())