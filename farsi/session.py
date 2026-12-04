# D:\Python\farsi\session.py
"""Chat sessions, turn history and the shared workbench state.

History is what makes a reply depend on earlier turns instead of treating every
message as a fresh conversation. The mode firewall is enforced here as well, so
a network-bound message cannot be recorded inside an answer-mode session.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import time
from pathlib import Path

from agent.config import STATE_DIR, assert_writable, ensure_dirs, get_logger
from agent.errors import AgentError

from . import bus
from .text import normalize

log = get_logger("farsi.session")

CHAT_DB = STATE_DIR / "chat.db"
ROLES = ("user", "assistant", "system", "tool")
MAX_TEXT = 20000
TITLE_LEN = 48
DEFAULT_TURNS = 12
DEFAULT_CHARS = 6000

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'answer',
    created_ts REAL NOT NULL,
    updated_ts REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS messages(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    text TEXT NOT NULL,
    ts REAL NOT NULL,
    meta TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, id);
CREATE TABLE IF NOT EXISTS context(
    session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    updated_ts REAL NOT NULL,
    PRIMARY KEY(session_id, key)
);
"""


def connect(path: str | Path | None = None) -> sqlite3.Connection:
    ensure_dirs()
    target = assert_writable(Path(path) if path else CHAT_DB)
    target.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(target))
    db.row_factory = sqlite3.Row
    # The interface thread and the worker threads share one file.
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript(_SCHEMA)
    return db


def _title(raw: str) -> str:
    flat = " ".join(str(raw or "").split())
    return flat[:TITLE_LEN] or "گفت‌وگوی تازه"


def create_session(db: sqlite3.Connection, *, title: str = "",
                   mode: str = bus.MODE_ANSWER) -> dict:
    if mode not in bus.MODES:
        raise AgentError("حالت نشست باید پاسخ یا یادگیری باشد")
    now = time.time()
    cursor = db.execute(
        "INSERT INTO sessions(title, mode, created_ts, updated_ts) "
        "VALUES(?,?,?,?)",
        (_title(title), mode, now, now),
    )
    db.commit()
    return get_session(db, int(cursor.lastrowid))


def get_session(db: sqlite3.Connection, session_id: int) -> dict:
    row = db.execute(
        "SELECT * FROM sessions WHERE id=?", (int(session_id),)
    ).fetchone()
    if row is None:
        raise AgentError("گفت‌وگو پیدا نشد")
    return dict(row)


def list_sessions(db: sqlite3.Connection, limit: int = 50) -> list[dict]:
    rows = db.execute(
        "SELECT s.*, (SELECT COUNT(*) FROM messages m WHERE m.session_id=s.id) "
        "AS turns FROM sessions s ORDER BY s.updated_ts DESC, s.id DESC LIMIT ?",
        (max(1, int(limit)),),
    ).fetchall()
    return [dict(row) for row in rows]


def touch_session(db: sqlite3.Connection, session_id: int) -> None:
    db.execute(
        "UPDATE sessions SET updated_ts=? WHERE id=?",
        (time.time(), int(session_id)),
    )
    db.commit()


def rename_session(db: sqlite3.Connection, session_id: int, title: str) -> dict:
    get_session(db, session_id)
    db.execute(
        "UPDATE sessions SET title=?, updated_ts=? WHERE id=?",
        (_title(title), time.time(), int(session_id)),
    )
    db.commit()
    return get_session(db, session_id)


def delete_session(db: sqlite3.Connection, session_id: int) -> None:
    """Messages and workbench state go with it; the caller confirms first."""
    get_session(db, session_id)
    db.execute("DELETE FROM sessions WHERE id=?", (int(session_id),))
    db.commit()


def add_message(db: sqlite3.Connection, session_id: int, role: str, text: str,
                *, meta: dict | None = None) -> dict:
    session = get_session(db, session_id)
    if role not in ROLES:
        raise AgentError("نقش پیام ناشناخته است")
    body = str(text or "").strip()[:MAX_TEXT]
    if not body:
        raise AgentError("متن پیام خالی است")
    info = dict(meta or {})
    kind = info.get("kind")
    if kind is not None:
        if kind not in bus.KINDS:
            raise AgentError("نوع پیام در فراداده ناشناخته است")
        if kind in bus.NETWORK_KINDS and session["mode"] != bus.MODE_LEARN:
            raise AgentError("در حالت پاسخ پیام شبکه‌ای ثبت نمی‌شود")
    now = time.time()
    cursor = db.execute(
        "INSERT INTO messages(session_id, role, text, ts, meta) VALUES(?,?,?,?,?)",
        (int(session_id), role, body, now,
         json.dumps(info, ensure_ascii=False, separators=(",", ":"))),
    )
    if normalize(session["title"]) == normalize("گفت‌وگوی تازه") and role == "user":
        db.execute(
            "UPDATE sessions SET title=?, updated_ts=? WHERE id=?",
            (_title(body), now, int(session_id)),
        )
    else:
        db.execute(
            "UPDATE sessions SET updated_ts=? WHERE id=?", (now, int(session_id))
        )
    db.commit()
    return {"id": int(cursor.lastrowid), "session_id": int(session_id),
            "role": role, "text": body, "ts": now, "meta": info}


def history(db: sqlite3.Connection, session_id: int, *,
            limit: int = DEFAULT_TURNS,
            max_chars: int = DEFAULT_CHARS) -> list[dict]:
    """Newest turns that fit the budget, returned oldest first."""
    get_session(db, session_id)
    rows = db.execute(
        "SELECT id, role, text, ts, meta FROM messages WHERE session_id=? "
        "ORDER BY id DESC LIMIT ?",
        (int(session_id), max(1, int(limit))),
    ).fetchall()
    kept: list[dict] = []
    budget = max(0, int(max_chars))
    for row in rows:
        item = dict(row)
        item["meta"] = json.loads(item["meta"] or "{}")
        cost = len(item["text"])
        if kept and cost > budget:
            break
        kept.append(item)
        budget -= cost
    kept.reverse()
    return kept


def context_set(db: sqlite3.Connection, session_id: int, key: str, value) -> None:
    get_session(db, session_id)
    name = str(key or "").strip()
    if not name:
        raise AgentError("کلید حالت خالی است")
    db.execute(
        "INSERT INTO context(session_id, key, value, updated_ts) VALUES(?,?,?,?) "
        "ON CONFLICT(session_id, key) DO UPDATE SET "
        "value=excluded.value, updated_ts=excluded.updated_ts",
        (int(session_id), name,
         json.dumps(value, ensure_ascii=False, separators=(",", ":")), time.time()),
    )
    db.commit()


def context_get(db: sqlite3.Connection, session_id: int, key: str, default=None):
    row = db.execute(
        "SELECT value FROM context WHERE session_id=? AND key=?",
        (int(session_id), str(key)),
    ).fetchone()
    return default if row is None else json.loads(row["value"])


def context_all(db: sqlite3.Connection, session_id: int) -> dict:
    rows = db.execute(
        "SELECT key, value FROM context WHERE session_id=? ORDER BY key",
        (int(session_id),),
    ).fetchall()
    return {row["key"]: json.loads(row["value"]) for row in rows}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="farsi.session", description="حافظهٔ گفت‌وگوهای محلی"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    list_parser = sub.add_parser("list", help="فهرست گفت‌وگوها")
    list_parser.add_argument("--limit", type=int, default=20)
    new_parser = sub.add_parser("new", help="ساخت گفت‌وگوی تازه")
    new_parser.add_argument("--title", default="")
    new_parser.add_argument("--mode", default=bus.MODE_ANSWER, choices=bus.MODES)
    show_parser = sub.add_parser("show", help="نمایش تاریخچه")
    show_parser.add_argument("session_id", type=int)
    show_parser.add_argument("--limit", type=int, default=DEFAULT_TURNS)
    rename_parser = sub.add_parser("rename", help="تغییر نام گفت‌وگو")
    rename_parser.add_argument("session_id", type=int)
    rename_parser.add_argument("title")
    drop_parser = sub.add_parser("delete", help="حذف گفت‌وگو و پیام‌هایش")
    drop_parser.add_argument("session_id", type=int)
    drop_parser.add_argument("--yes", action="store_true")
    args = parser.parse_args(argv)

    db = connect()
    try:
        if args.command == "list":
            for item in list_sessions(db, args.limit):
                print(f"#{item['id']} [{item['mode']}] {item['title']} "
                      f"| پیام‌ها: {item['turns']}")
            return 0
        if args.command == "new":
            item = create_session(db, title=args.title, mode=args.mode)
            print(f"گفت‌وگوی #{item['id']} ساخته شد ({item['mode']}).")
            return 0
        if args.command == "show":
            for item in history(db, args.session_id, limit=args.limit):
                print(f"[{item['role']}] {item['text']}")
            return 0
        if args.command == "rename":
            item = rename_session(db, args.session_id, args.title)
            print(f"نام گفت‌وگوی #{item['id']} شد: {item['title']}")
            return 0
        if not args.yes:
            print("این کار گفت‌وگو و همهٔ پیام‌هایش را پاک می‌کند و بازگشتی ندارد.")
            print("برای تأیید، همان دستور را با --yes اجرا کن.")
            return 1
        delete_session(db, args.session_id)
        print(f"گفت‌وگوی #{args.session_id} پاک شد.")
        return 0
    except (AgentError, sqlite3.Error, ValueError) as exc:
        print("توقف:", exc)
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())