# D:\Python\farsi\selfcheck.py
"""Task-level self-check: did the result actually match the request?

A step is marked ok when a line is merely queued to the assistant, and a sleep
counts as success too. So success is judged from artifacts and captured output,
never from the status label. The orchestra database is read only.
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import time
from pathlib import Path

from agent.config import STATE_DIR, assert_writable, ensure_dirs, get_logger
from agent.errors import AgentError

from . import router
from .text import tokens

log = get_logger("farsi.selfcheck")

ORCHESTRA = STATE_DIR / "orchestra.db"
CHECK_DB = STATE_DIR / "farsi_selfcheck.db"
PATH_RE = re.compile(r"[A-Za-z]:[\\/][^\s\"'<>|]+")
NO_EVIDENCE = frozenset({"queued", "waited"})
NOTE_CUES = frozenset({"یادداشت", "ذخیره", "ثبت"})
MTIME_TOLERANCE = 1.0

_SCHEMA = """
CREATE TABLE IF NOT EXISTS checks(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL, task_id INTEGER NOT NULL, request TEXT NOT NULL,
    verdict TEXT NOT NULL, reasons TEXT NOT NULL, evidence TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_checks_task ON checks(task_id);
"""


def connect(path: Path | None = None) -> sqlite3.Connection:
    ensure_dirs()
    target = assert_writable(path or CHECK_DB)
    target.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(target))
    db.row_factory = sqlite3.Row
    db.executescript(_SCHEMA)
    return db


def _ro(path: Path) -> sqlite3.Connection:
    if not path.exists():
        raise AgentError(f"پایگاه پیدا نشد: {path}")
    db = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def paths_in(text: str) -> list[str]:
    return [match.group(0).rstrip(".,؛") for match in PATH_RE.finditer(str(text or ""))]


def artifact(path: str, since: float) -> dict:
    target = Path(path)
    info = {"path": path, "exists": target.exists(), "bytes": 0,
            "fresh": False, "ok": False}
    if not info["exists"]:
        return info
    try:
        stat = target.stat()
    except OSError:
        return info
    info["bytes"] = int(stat.st_size)
    info["fresh"] = stat.st_mtime >= float(since) - MTIME_TOLERANCE
    info["ok"] = info["bytes"] > 0 and info["fresh"]
    return info


def load_task(task_id: int) -> dict:
    db = _ro(ORCHESTRA)
    try:
        task = db.execute("SELECT * FROM tasks WHERE id=?",
                          (int(task_id),)).fetchone()
        if task is None:
            raise AgentError("کار پیدا نشد")
        steps = db.execute(
            "SELECT idx, skill, args, status, output, detail, seconds "
            "FROM steps WHERE task_id=? ORDER BY idx", (int(task_id),)).fetchall()
        board = db.execute(
            "SELECT idx, name, type, value, member FROM board "
            "WHERE task_id=? ORDER BY id", (int(task_id),)).fetchall()
        return {"task": dict(task), "steps": [dict(row) for row in steps],
                "board": [dict(row) for row in board]}
    finally:
        db.close()


def last_task_id() -> int:
    db = _ro(ORCHESTRA)
    try:
        row = db.execute("SELECT MAX(id) FROM tasks").fetchone()
        value = row[0]
        if value is None:
            raise AgentError("هیچ کاری ثبت نشده است")
        return int(value)
    finally:
        db.close()


def requirement(request: str) -> str:
    kind, _cues = router.classify(request)
    words = set(tokens(request))
    if kind in ("web_research", "note") and words & NOTE_CUES:
        return "artifact"
    if kind == "find_files":
        return "output"
    return "evidence"


def judge(data: dict) -> dict:
    task, steps = data["task"], data["steps"]
    since = float(task["ts"] or 0)
    evidence = []
    for step in steps:
        detail = str(step["detail"] or "").strip()
        output = str(step["output"] or "").strip()
        if step["status"] != "ok":
            label = "failed"
        elif detail in NO_EVIDENCE:
            label = "queued"
        elif output:
            label = "evidenced"
        else:
            label = "weak"
        evidence.append({"idx": step["idx"], "skill": step["skill"],
                         "status": step["status"], "label": label,
                         "detail": detail[:120]})
    artifacts = []
    seen: set[str] = set()
    sources = [str(step["output"] or "") for step in steps]
    sources += [str(item["value"] or "") for item in data["board"]]
    for text in sources:
        for path in paths_in(text):
            if path not in seen:
                seen.add(path)
                artifacts.append(artifact(path, since))

    reasons: list[str] = []
    need = requirement(task["request"])
    fresh = [item for item in artifacts if item["ok"]]
    if task["status"] == "running":
        verdict = "unfinished"
        reasons.append("کار هنوز در حالت اجراست؛ ناتمام یا رهاشده")
    elif task["status"] != "ok":
        verdict = "failed"
        reasons.append(f"وضعیت کار: {task['status']}")
    elif not steps:
        verdict = "failed"
        reasons.append("هیچ مرحله‌ای ثبت نشده")
    elif any(item["label"] == "failed" for item in evidence):
        verdict = "failed"
        reasons.append("دست‌کم یک مرحله شکست خورد")
    elif need == "artifact":
        if fresh:
            verdict = "verified"
        elif artifacts:
            verdict = "mismatch"
            reasons.append("فایلِ خواسته‌شده نبود، خالی بود یا تازه نبود")
        else:
            verdict = "unverified"
            reasons.append("هیچ فایلِ قابل بررسی در خروجی دیده نشد")
    elif need == "output":
        if any(item["label"] == "evidenced" for item in evidence):
            verdict = "verified"
        else:
            verdict = "unverified"
            reasons.append("جست‌وجو خروجیِ قابل بررسی نداشت")
    elif any(item["label"] == "evidenced" for item in evidence):
        verdict = "verified"
    elif all(item["label"] == "queued" for item in evidence):
        verdict = "unverified"
        reasons.append("همهٔ مرحله‌ها فقط صف شدند")
    else:
        verdict = "unverified"
        reasons.append("شاهدِ کافی در خروجی نیست")

    return {"task_id": int(task["id"]), "request": task["request"],
            "task_status": task["status"], "recipe": task["recipe"],
            "requirement": need, "verdict": verdict, "reasons": reasons,
            "steps": evidence, "artifacts": artifacts}


def check(task_id: int) -> dict:
    result = judge(load_task(task_id))
    db = connect()
    try:
        cursor = db.execute(
            "INSERT INTO checks(ts, task_id, request, verdict, reasons, evidence) "
            "VALUES(?,?,?,?,?,?)",
            (time.time(), result["task_id"], result["request"], result["verdict"],
             json.dumps(result["reasons"], ensure_ascii=False),
             json.dumps({"steps": result["steps"],
                         "artifacts": result["artifacts"]}, ensure_ascii=False)))
        db.commit()
        result["check_id"] = int(cursor.lastrowid)
    finally:
        db.close()
    return result


def stats() -> dict:
    db = connect()
    try:
        rows = db.execute(
            "SELECT verdict, COUNT(*) AS n FROM checks GROUP BY verdict "
            "ORDER BY n DESC").fetchall()
        return {"checks": [dict(row) for row in rows],
                "total": db.execute("SELECT COUNT(*) FROM checks").fetchone()[0]}
    finally:
        db.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="farsi.selfcheck", description="سنجش نتیجه با خواستهٔ کاربر"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    one = sub.add_parser("check", help="سنجش یک کار")
    one.add_argument("task_id", type=int)
    sub.add_parser("last", help="سنجش آخرین کار")
    sub.add_parser("stats", help="آمار سنجش‌ها")
    args = parser.parse_args(argv)

    try:
        if args.command == "stats":
            print(json.dumps(stats(), ensure_ascii=False, indent=2))
            return 0
        task_id = args.task_id if args.command == "check" else last_task_id()
        result = check(task_id)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["verdict"] in ("verified", "unfinished") else 1
    except (AgentError, sqlite3.Error, OSError) as exc:
        print("توقف:", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())