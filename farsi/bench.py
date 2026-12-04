# D:\Python\farsi\bench.py
"""Offline benchmark: accuracy and latency per layer, plus a bottleneck report.

Only deterministic layers are measured here (router and discourse), so the score
is reproducible and needs no network. Each run is stored so weekly drift is
visible. The bottleneck is the layer with the lowest accuracy, then the slowest.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import time
from pathlib import Path

from agent.config import STATE_DIR, assert_writable, ensure_dirs, get_logger
from agent.errors import AgentError

from . import discourse, router

log = get_logger("farsi.bench")

BENCH_DB = STATE_DIR / "farsi_bench.db"
ITEMS_PATH = Path(__file__).resolve().parent / "bench_items.json"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL, items INTEGER NOT NULL,
    accuracy REAL NOT NULL, seconds REAL NOT NULL, report TEXT NOT NULL);
"""


def connect(path: Path | None = None) -> sqlite3.Connection:
    ensure_dirs()
    target = assert_writable(path or BENCH_DB)
    target.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(target))
    db.row_factory = sqlite3.Row
    db.executescript(_SCHEMA)
    return db


def load_items(path: Path | None = None) -> list[dict]:
    target = path or ITEMS_PATH
    if not target.exists():
        raise AgentError(f"فایل پرسش‌ها پیدا نشد: {target}")
    data = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise AgentError("فایل پرسش‌ها باید فهرست باشد")
    return data


def _check(item: dict) -> tuple[bool, str, float]:
    text = str(item.get("text", ""))
    kind = item.get("kind")
    started = time.perf_counter()
    if kind == "route":
        got, _cues = router.classify(text)
        ok = got == item.get("expect")
        return ok, got, time.perf_counter() - started
    if kind == "relation":
        found = discourse.relations(text)
        got = found[0]["relation"] if found else ""
        ok = got == item.get("expect", "")
        return ok, got, time.perf_counter() - started
    raise AgentError(f"نوع پرسش ناشناخته: {kind}")


def run(items: list[dict]) -> dict:
    results = []
    for item in items:
        ok, got, seconds = _check(item)
        results.append({"id": item.get("id"), "kind": item.get("kind"),
                        "text": item.get("text"), "expect": item.get("expect", ""),
                        "got": got, "ok": ok, "seconds": round(seconds, 5)})
    return _report(results)


def _report(results: list[dict]) -> dict:
    groups: dict[str, list[dict]] = {}
    for item in results:
        groups.setdefault(item["kind"], []).append(item)
    components = []
    for kind, items in groups.items():
        correct = sum(1 for item in items if item["ok"])
        total = len(items)
        components.append({
            "kind": kind, "items": total, "correct": correct,
            "accuracy": round(correct / total, 4) if total else 0.0,
            "avg_ms": round(1000 * sum(i["seconds"] for i in items) / total, 3)
            if total else 0.0,
            "max_ms": round(1000 * max(i["seconds"] for i in items), 3)
            if total else 0.0,
            "failures": [i for i in items if not i["ok"]],
        })
    components.sort(key=lambda c: (c["accuracy"], -c["avg_ms"]))
    overall = (round(sum(1 for r in results if r["ok"]) / len(results), 4)
               if results else 0.0)
    return {"items": len(results), "accuracy": overall,
            "seconds": round(sum(r["seconds"] for r in results), 4),
            "components": components,
            "bottleneck": components[0]["kind"] if components else "",
            "results": results}


def store(db: sqlite3.Connection, report: dict) -> int:
    cursor = db.execute(
        "INSERT INTO runs(ts, items, accuracy, seconds, report) VALUES(?,?,?,?,?)",
        (time.time(), report["items"], report["accuracy"], report["seconds"],
         json.dumps(report, ensure_ascii=False)))
    db.commit()
    return int(cursor.lastrowid)


def history(db: sqlite3.Connection, limit: int = 10) -> list[dict]:
    rows = db.execute(
        "SELECT id, ts, items, accuracy, seconds FROM runs ORDER BY id DESC LIMIT ?",
        (int(limit),)).fetchall()
    return [dict(row) for row in rows]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="farsi.bench", description="بنچمارک دقت و کندی لایه‌ها"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    run_p = sub.add_parser("run", help="اجرای بنچمارک")
    run_p.add_argument("--items", default="")
    sub.add_parser("report", help="گزارش آخرین اجرا")
    sub.add_parser("history", help="روند اجراها")
    args = parser.parse_args(argv)

    db = connect()
    try:
        if args.command == "run":
            path = Path(args.items) if args.items else None
            items = load_items(path)
            report = run(items)
            run_id = store(db, report)
            report["run_id"] = run_id
            print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
            return 0
        if args.command == "report":
            row = db.execute(
                "SELECT report FROM runs ORDER BY id DESC LIMIT 1").fetchone()
            if row is None:
                print("هنوز اجرایی ثبت نشده.", flush=True)
                return 1
            print(row["report"], flush=True)
            return 0
        print(json.dumps(history(db), ensure_ascii=False, indent=2), flush=True)
        return 0
    except (AgentError, sqlite3.Error, OSError, ValueError) as exc:
        print("توقف:", exc, flush=True)
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())