# D:\Python\farsi\hotset.py
"""A small resident working set built on the association graph.

Weights come from assoc rather than raw co-occurrence counts: raw counts rank و
and در above every content word, so a hot set built on them answers fast and
wrong. The corpus stays cold and complete; only a few thousand useful terms,
chosen by document frequency, are kept hot.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import time
from pathlib import Path

from agent.config import STATE_DIR, assert_writable, ensure_dirs, get_logger
from agent.errors import AgentError

log = get_logger("farsi.hotset")

GRAPH_PATH = STATE_DIR / "farsi_usage-graph.db"
CORPUS_PATH = STATE_DIR / "farsi.db"
HOT_PATH = STATE_DIR / "farsi_hot.json"

VERSION = 2
DEFAULT_LIMIT = 8000
DEFAULT_K = 24
MAX_DF_RATIO = 0.20
BUILD_BUDGET = 120.0
MEMO_CAP = 20000
VM_OPCODES = 20000


def _ro(path: Path) -> sqlite3.Connection:
    if not path.exists():
        raise AgentError(f"پایگاه پیدا نشد: {path}")
    db = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def _budget(db: sqlite3.Connection, seconds: float) -> None:
    started = time.monotonic()

    def tick() -> int:
        return 1 if time.monotonic() - started > seconds else 0

    db.set_progress_handler(tick, VM_OPCODES)


def total_docs() -> int:
    db = _ro(CORPUS_PATH)
    try:
        return int(db.execute("SELECT COUNT(*) FROM docs").fetchone()[0])
    finally:
        db.close()


def select_terms(gdb: sqlite3.Connection, *, total: int, limit: int,
                 max_df_ratio: float, seeds: list[str]) -> list[str]:
    ceiling = max(1, int(total)) * float(max_df_ratio)
    chosen: list[str] = []
    seen: set[str] = set()
    for word in seeds:
        row = gdb.execute("SELECT docs FROM terms WHERE term=?", (word,)).fetchone()
        if row is not None and word not in seen:
            chosen.append(word)
            seen.add(word)
    for row in gdb.execute("SELECT term, docs FROM terms ORDER BY docs DESC"):
        if len(chosen) >= int(limit):
            break
        word = row["term"]
        if word in seen or int(row["docs"]) > ceiling:
            continue
        chosen.append(word)
        seen.add(word)
    return chosen


def build(*, limit: int, k: int, max_df_ratio: float, seeds: list[str],
          budget: float) -> dict:
    started = time.time()
    total = total_docs()
    gdb = _ro(GRAPH_PATH)
    graph: dict[str, list] = {}
    try:
        _budget(gdb, budget)
        terms = select_terms(gdb, total=total, limit=limit,
                             max_df_ratio=max_df_ratio, seeds=seeds)
        for word in terms:
            rows = gdb.execute(
                "SELECT b, w FROM assoc WHERE a=? ORDER BY w DESC LIMIT ?",
                (word, int(k))).fetchall()
            if rows:
                graph[word] = [[row["b"], float(row["w"])] for row in rows]
        payload = {"version": VERSION, "k": int(k), "total_docs": total,
                   "max_df_ratio": float(max_df_ratio), "terms": graph,
                   "built_ts": time.time()}
        target = assert_writable(HOT_PATH)
        target.write_text(json.dumps(payload, ensure_ascii=False,
                                     separators=(",", ":")), encoding="utf-8")
        return {"version": VERSION, "terms": len(graph),
                "edges": sum(len(v) for v in graph.values()),
                "size_mb": round(target.stat().st_size / 1048576, 2),
                "seconds": round(time.time() - started, 2),
                "path": str(target)}
    except sqlite3.OperationalError as exc:
        raise AgentError(f"بودجهٔ زمانی تمام شد: {exc}") from exc
    finally:
        gdb.set_progress_handler(None, 0)
        gdb.close()


class HotSet:
    """Memory first, graph only for what the working set does not cover."""

    def __init__(self, payload: dict, db: sqlite3.Connection | None = None):
        self.terms: dict[str, list] = payload.get("terms") or {}
        self.k = int(payload.get("k") or DEFAULT_K)
        self.total_docs = int(payload.get("total_docs") or 0)
        self.db = db
        self._index = {word: dict(items) for word, items in self.terms.items()}
        self._memo: dict[tuple[str, str], float] = {}
        self.hits = 0
        self.misses = 0

    @classmethod
    def load(cls, path: Path | None = None,
             db: sqlite3.Connection | None = None) -> "HotSet":
        target = path or HOT_PATH
        if not target.exists():
            raise AgentError("مجموعهٔ گرم ساخته نشده؛ اول build را اجرا کن.")
        try:
            payload = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise AgentError(f"مجموعهٔ گرم خوانده نشد: {exc}") from exc
        if payload.get("version") != VERSION:
            raise AgentError("نسخهٔ مجموعهٔ گرم قدیمی است؛ build را دوباره اجرا کن.")
        return cls(payload, db)

    def has(self, word: str) -> bool:
        return word in self._index

    def neighbors(self, word: str, limit: int = 10) -> list[dict]:
        items = self.terms.get(word)
        if items is not None:
            self.hits += 1
            return [{"term": name, "w": value} for name, value in items[:limit]]
        self.misses += 1
        if self.db is None:
            return []
        rows = self.db.execute(
            "SELECT b, w FROM assoc WHERE a=? ORDER BY w DESC LIMIT ?",
            (word, int(limit))).fetchall()
        return [{"term": row["b"], "w": float(row["w"])} for row in rows]

    def weight(self, a: str, b: str) -> float:
        if a == b:
            return 0.0
        direct = self._index.get(a, {}).get(b)
        if direct is not None:
            return float(direct)
        reverse = self._index.get(b, {}).get(a)
        if reverse is not None:
            return float(reverse)
        key = (a, b) if a <= b else (b, a)
        if key in self._memo:
            return self._memo[key]
        value = 0.0
        if self.db is not None:
            row = self.db.execute("SELECT w FROM assoc WHERE a=? AND b=?",
                                  (a, b)).fetchone()
            if row is None:
                row = self.db.execute("SELECT w FROM assoc WHERE a=? AND b=?",
                                      (b, a)).fetchone()
            value = float(row["w"]) if row is not None else 0.0
        if len(self._memo) >= MEMO_CAP:
            self._memo.clear()
        self._memo[key] = value
        return value

    def stats(self) -> dict:
        return {"version": VERSION, "terms": len(self.terms),
                "edges": sum(len(v) for v in self.terms.values()),
                "k": self.k, "hits": self.hits, "misses": self.misses,
                "memo": len(self._memo)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="farsi.hotset", description="مجموعهٔ کارِ گرم در حافظه"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    build_parser = sub.add_parser("build", help="ساختن مجموعهٔ گرم")
    build_parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    build_parser.add_argument("--k", type=int, default=DEFAULT_K)
    build_parser.add_argument("--max-df-ratio", type=float, default=MAX_DF_RATIO)
    build_parser.add_argument("--seeds", default="")
    build_parser.add_argument("--budget", type=float, default=BUILD_BUDGET)
    build_parser.add_argument("--yes", action="store_true")
    sub.add_parser("stats", help="آمار مجموعهٔ گرم")
    probe = sub.add_parser("probe", help="همسایه‌های یک واژه از حافظه")
    probe.add_argument("term")
    probe.add_argument("--limit", type=int, default=10)
    args = parser.parse_args(argv)

    ensure_dirs()
    try:
        if args.command == "build":
            if not args.yes:
                print("این کار فایل مجموعهٔ گرم را می‌سازد. --yes بزن.")
                return 0
            seeds = [s.strip() for s in args.seeds.split(",") if s.strip()]
            result = build(limit=args.limit, k=args.k,
                           max_df_ratio=args.max_df_ratio, seeds=seeds,
                           budget=args.budget)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.command == "stats":
            print(json.dumps(HotSet.load().stats(), ensure_ascii=False, indent=2))
            return 0
        hot = HotSet.load()
        started = time.perf_counter()
        found = hot.neighbors(args.term, args.limit)
        elapsed = time.perf_counter() - started
        print(f"واژه: {args.term} | در مجموعه: {hot.has(args.term)} | "
              f"{round(elapsed * 1000, 3)} هزارم ثانیه")
        for item in found:
            print(f"  {item['term']}  {round(item['w'], 4)}")
        return 0
    except (AgentError, sqlite3.Error, OSError) as exc:
        print("توقف:", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())