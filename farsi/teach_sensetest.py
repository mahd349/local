# D:\Python\farsi\teach_sensetest.py
"""Offline check of the teaching workflow."""
from __future__ import annotations

import argparse
import json
import sqlite3
import time
import uuid
from pathlib import Path

from agent.config import TMP_DIR, ensure_dirs

from . import teach_sense


def _build_corpus(path: Path) -> None:
    db = sqlite3.connect(str(path))
    db.execute("""
        CREATE TABLE docs(
            id INTEGER PRIMARY KEY, raw TEXT, source TEXT, speaker TEXT,
            ts REAL, quality REAL
        )
    """)
    db.execute("INSERT INTO docs VALUES(1, 'شیر خوراکی خوشمزه است', 'wiki', 'a', 0, 0.9)")
    db.execute("INSERT INTO docs VALUES(2, 'شیر جنگل شکار کرد', 'wiki', 'a', 0, 0.9)")
    db.commit()
    db.close()


def run() -> int:
    ensure_dirs()
    corpus_path = TMP_DIR / f"teach-corpus-{uuid.uuid4().hex}.db"
    graph_path = TMP_DIR / f"teach-graph-{uuid.uuid4().hex}.db"
    failures = 0

    def check(name: str, condition: bool) -> None:
        nonlocal failures
        if condition:
            print(f"  ✓ {name}")
        else:
            failures += 1
            print(f"  ✗ {name}")

    try:
        _build_corpus(corpus_path)
        check("پایگاه پیکره ساخته شد", corpus_path.exists())

        # Test add_sentences
        sentences = ["شیر حمام چکه می کند", "شیر آب را بستم"]
        teach_sense.CORPUS = corpus_path
        result = teach_sense.add_sentences(sentences)
        check("جمله‌ها اضافه شدند", result["added"] == 2)

        # Test duplicate prevention
        result2 = teach_sense.add_sentences(sentences)
        check("تکراری‌ها رد شدند", result2["added"] == 0)

        # Test verify_sense (will fail without real graph, but should not crash)
        teach_sense.GRAPH_PATH = graph_path
        verify = teach_sense.verify_sense("شیر", "حمام")
        check("verify بدون گراف کار می‌کند", "found" in verify)

        # Test dry run
        dry = teach_sense.teach("شیر", "حمام", sentences, dry_run=True)
        check("dry run کار می‌کند", dry["dry_run"] is True)

        # Test history
        hist = teach_sense.history()
        check("history خالی است", hist == [])

        # Test backup
        backup_path = teach_sense._backup(corpus_path)
        check("پشتیبان ساخته شد", backup_path.exists())

        # Test rollback
        restored = teach_sense._rollback(corpus_path)
        check("بازگشت کار می‌کند", restored is True)

    finally:
        for path in (corpus_path, graph_path):
            for suffix in ("", "-wal", "-shm", "-journal"):
                Path(str(path) + suffix).unlink(missing_ok=True)
        if teach_sense.BACKUP_DIR.exists():
            import shutil
            shutil.rmtree(teach_sense.BACKUP_DIR)
        if teach_sense.TEACH_LOG.exists():
            teach_sense.TEACH_LOG.unlink()

    print("نتیجه:", "سالم" if failures == 0 else f"{failures} مورد ناموفق")
    return 0 if failures == 0 else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="farsi.teach_sensetest", description="تست آفلاین آموزش هدفمند"
    )
    parser.parse_args(argv)
    return run()


if __name__ == "__main__":
    raise SystemExit(main())