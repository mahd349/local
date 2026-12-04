# D:\Python\farsi\teach_sense.py
"""Targeted teaching of missing word senses.

When a word has a meaning that's absent from the corpus (like شیر as "tap"), this
tool adds a few example sentences, rebuilds the association graph, and verifies
the new sense is now reachable. Everything is reversible: the original files are
backed up before any change, and a --rollback flag restores them.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import time
from pathlib import Path

from agent.config import STATE_DIR, ensure_dirs, get_logger
from agent.errors import AgentError

from . import discourse, graph, rebuild

log = get_logger("farsi.teach_sense")

CORPUS = STATE_DIR / "farsi.db"
GRAPH_PATH = STATE_DIR / "farsi_usage-graph.db"
BACKUP_DIR = STATE_DIR / "teach-backup"
TEACH_LOG = STATE_DIR / "teach-history.json"


def _backup(path: Path) -> Path:
    """Copy a file to the backup directory with a timestamp."""
    ensure_dirs()
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    ts = int(time.time())
    target = BACKUP_DIR / f"{path.stem}-{ts}{path.suffix}"
    shutil.copy2(path, target)
    return target


def _rollback(path: Path) -> bool:
    """Restore the most recent backup of a file."""
    if not BACKUP_DIR.exists():
        return False
    candidates = sorted(BACKUP_DIR.glob(f"{path.stem}-*{path.suffix}"),
                       key=lambda p: p.stat().st_mtime, reverse=True)
    if not candidates:
        return False
    shutil.copy2(candidates[0], path)
    return True


def _log_teaching(word: str, sense: str, sentences: list[str], result: dict) -> None:
    """Append to the teaching history for audit."""
    ensure_dirs()
    history = []
    if TEACH_LOG.exists():
        try:
            history = json.loads(TEACH_LOG.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            history = []
    history.append({"ts": time.time(), "word": word, "sense": sense,
                    "sentences": sentences, "result": result})
    TEACH_LOG.write_text(json.dumps(history, ensure_ascii=False, indent=2),
                        encoding="utf-8")


def add_sentences(sentences: list[str], source: str = "teaching") -> dict:
    """Add sentences to the corpus with a teaching source tag."""
    db = sqlite3.connect(str(CORPUS))
    db.row_factory = sqlite3.Row
    try:
        added = 0
        for sentence in sentences:
            if not sentence.strip():
                continue
            # Check for duplicates
            row = db.execute("SELECT id FROM docs WHERE raw=?",
                           (sentence.strip(),)).fetchone()
            if row:
                continue
            db.execute(
                "INSERT INTO docs(raw, source, speaker, ts, quality) "
                "VALUES(?,?,?,?)",
                (sentence.strip(), source, "teacher", time.time(), 0.9))
            added += 1
        db.commit()
        return {"added": added, "total": len(sentences)}
    finally:
        db.close()


def rebuild_graph(*, budget: float) -> dict:
    """Rebuild the association graph from the updated corpus."""
    return rebuild.run(budget=budget)


def verify_sense(word: str, expected_sense: str, *, limit: int = 10) -> dict:
    """Check if the word now has the expected sense in its neighbors."""
    neighbors = graph.probe(word, limit=limit)
    if not neighbors:
        return {"found": False, "reason": "no-neighbors"}
    # Check if any expected sense word appears in top neighbors
    expected_tokens = set(expected_sense.split())
    found_words = []
    for neighbor in neighbors:
        neighbor_tokens = set(neighbor["term"].split())
        if expected_tokens & neighbor_tokens:
            found_words.append(neighbor["term"])
    if found_words:
        return {"found": True, "words": found_words, "neighbors": neighbors}
    return {"found": False, "reason": "sense-not-in-top", "neighbors": neighbors}


def teach(word: str, sense: str, sentences: list[str], *,
          budget: float = 900.0, dry_run: bool = False) -> dict:
    """Teach a missing sense with backup, rebuild, and verification."""
    ensure_dirs()
    CORPUS.parent.mkdir(parents=True, exist_ok=True)
    GRAPH_PATH.parent.mkdir(parents=True, exist_ok=True)

    if dry_run:
        return {"dry_run": True, "word": word, "sense": sense,
                "sentences": sentences, "would_add": len(sentences)}

    # Backup current state
    corpus_backup = _backup(CORPUS)
    graph_backup = _backup(GRAPH_PATH) if GRAPH_PATH.exists() else None

    try:
        # Add sentences
        added = add_sentences(sentences, source=f"teach-{word}-{sense}")

        # Rebuild graph
        rebuild_result = rebuild_graph(budget=budget)

        # Verify
        verify_result = verify_sense(word, sense)

        result = {"word": word, "sense": sense, "added": added,
                 "rebuild": rebuild_result, "verify": verify_result,
                 "corpus_backup": str(corpus_backup),
                 "graph_backup": str(graph_backup) if graph_backup else None}

        _log_teaching(word, sense, sentences, result)
        return result

    except Exception as exc:
        # Rollback on failure
        _rollback(CORPUS)
        if graph_backup:
            _rollback(GRAPH_PATH)
        raise AgentError(f"آموزش شکست خورد و بازگشت انجام شد: {exc}") from exc


def rollback(*, confirm: bool = False) -> dict:
    """Rollback the most recent teaching."""
    if not confirm:
        return {"confirm": "برای بازگشت، --confirm را بزن"}

    corpus_restored = _rollback(CORPUS)
    graph_restored = _rollback(GRAPH_PATH)

    return {"corpus_restored": corpus_restored, "graph_restored": graph_restored}


def history() -> list[dict]:
    """Show the teaching history."""
    if not TEACH_LOG.exists():
        return []
    try:
        return json.loads(TEACH_LOG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="farsi.teach_sense", description="آموزش هدفمند معنای غایب"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    teach_p = sub.add_parser("teach", help="آموزش یک معنای جدید")
    teach_p.add_argument("word", help="واژه‌ای که معنایش غایب است")
    teach_p.add_argument("sense", help="معنای مورد نظر (یک یا چند کلمه)")
    teach_p.add_argument("sentences", nargs="+", help="جمله‌های نمونه")
    teach_p.add_argument("--budget", type=float, default=900.0)
    teach_p.add_argument("--dry-run", action="store_true")

    roll_p = sub.add_parser("rollback", help="بازگشت به حالت قبل")
    roll_p.add_argument("--confirm", action="store_true")

    sub.add_parser("history", help="نمایش تاریخچه آموزش‌ها")

    args = parser.parse_args(argv)

    try:
        if args.command == "teach":
            result = teach(args.word, args.sense, args.sentences,
                          budget=args.budget, dry_run=args.dry_run)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.command == "rollback":
            result = rollback(confirm=args.confirm)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.command == "history":
            hist = history()
            print(json.dumps(hist, ensure_ascii=False, indent=2))
            return 0
    except (AgentError, OSError) as exc:
        print("توقف:", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())