
# D:\Python\farsi\mindstest.py
"""Offline check that a coherent but unrelated sense cannot pass the warden."""
from __future__ import annotations

import argparse
import sqlite3
import uuid
from pathlib import Path

from agent.config import TMP_DIR, ensure_dirs

from . import minds

GRAPH_SCHEMA = """
CREATE TABLE terms(term TEXT PRIMARY KEY, freq REAL, docs INTEGER, updated_ts REAL);
CREATE TABLE assoc(a TEXT, b TEXT, w REAL, n REAL, PRIMARY KEY(a,b));
CREATE INDEX idx_assoc_a ON assoc(a, w DESC);
"""
MORPH_SCHEMA = "CREATE TABLE cache(term TEXT PRIMARY KEY, stem TEXT, lemma TEXT, pos TEXT);"


def _graph(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(str(path))
    db.row_factory = sqlite3.Row
    db.executescript(GRAPH_SCHEMA)
    rows = [("شیر", 50), ("حمام", 10), ("لوله", 8), ("جنگل", 9), ("غرش", 6),
            ("و", 900), ("او", 800)]
    for term, docs in rows:
        db.execute("INSERT INTO terms VALUES(?,?,?,0)", (term, float(docs), docs))
    links = [("شیر", "و", 0.90), ("شیر", "او", 0.50), ("شیر", "حمام", 0.40),
             ("شیر", "لوله", 0.35), ("شیر", "جنگل", 0.30), ("شیر", "غرش", 0.28),
             ("حمام", "لوله", 0.45), ("جنگل", "غرش", 0.42)]
    for a, b, w in links:
        db.execute("INSERT INTO assoc VALUES(?,?,?,1)", (a, b, w))
    db.commit()
    return db


def run() -> int:
    ensure_dirs()
    graph_path = TMP_DIR / f"minds-g-{uuid.uuid4().hex}.db"
    morph_path = TMP_DIR / f"minds-m-{uuid.uuid4().hex}.db"
    minds_path = TMP_DIR / f"minds-{uuid.uuid4().hex}.db"
    failures = 0

    def check(name: str, condition: bool) -> None:
        nonlocal failures
        if condition:
            print(f"  ✓ {name}")
        else:
            failures += 1
            print(f"  ✗ {name}")

    gdb = mdb = db = None
    try:
        gdb = _graph(graph_path)
        mdb = sqlite3.connect(str(morph_path))
        mdb.row_factory = sqlite3.Row
        mdb.executescript(MORPH_SCHEMA)
        mdb.execute("INSERT INTO cache VALUES('شیرها','شیر','شیر','N')")
        mdb.commit()
        check("واژهٔ موجود خودش برمی‌گردد", minds.resolve(gdb, mdb, "شیر") == "شیر")
        check("شباهت از راهِ بن کار می‌کند", minds.resolve(gdb, mdb, "شیرها") == "شیر")
        check("واژهٔ ناشناخته رد می‌شود", minds.resolve(gdb, mdb, "نامعلوم") == "")
        groups = minds.groups_for(gdb, "شیر", 1000)
        members = {name for group in groups for name in group["members"]}
        check("عضوِ پربسامد پالایش شد", "و" not in members and "او" not in members)
        check("خوشهٔ شیرآلات ساخته شد", {"حمام", "لوله"} <= members)
        check("پیوندِ واژهٔ درونِ خوشه کامل است",
              minds.link_of(gdb, ["حمام", "لوله"], "حمام") == 1.0)
        candidates, terms = minds.wander(gdb, mdb, "شیر حمام را بستم", 1000)
        check("واژه‌های محتوایی ماندند",
              {item["term"] for item in terms} == {"شیر", "حمام"})
        db = minds.connect(minds_path)
        judged = minds.warden(gdb, db, candidates)
        best = judged.get("best") or {}
        check("معنای درست انتخاب شد", best.get("sense") == "حمام")
        check("ناظر پاسخ داد", judged["verdict"] == "answer")
        unrelated = [item for item in judged.get("ranked", [])
                     if item["sense"] == "جنگل"]
        check("خوشهٔ منسجمِ بی‌ربط امتیاز نگرفت",
              all(item["score"] == 0.0 for item in unrelated))
        wild = minds.warden(gdb, db, [{"focus": "شیر", "sense": "جنگل",
                                      "members": ["جنگل", "غرش"],
                                      "context": ["حمام"]}])
        check("بی‌ربطِ منسجم رد می‌شود", wild["verdict"] == "insufficient")
        animal, _ = minds.wander(gdb, mdb, "شیر جنگل غرش کرد", 1000)
        picked = minds.warden(gdb, db, animal)
        check("معنای حیوان در جملهٔ خودش",
              (picked.get("best") or {}).get("sense") == "جنگل")
        lonely, _ = minds.wander(gdb, mdb, "شیر", 1000)
        check("جملهٔ تک‌واژه سؤال می‌گیرد",
              minds.warden(gdb, db, lonely)["verdict"] == "ask")
        empty, _ = minds.wander(gdb, mdb, "و را", 1000)
        check("بی‌محتوا صادقانه رد می‌شود",
              minds.warden(gdb, db, empty)["verdict"] == "insufficient")
        db.execute(
            "INSERT INTO predictions(ts, text, focus, sense, confidence, verdict, detail) "
            "VALUES(0,'t','شیر','جنگل',0.2,'answer','{}')")
        db.commit()
        pid = db.execute("SELECT MAX(id) FROM predictions").fetchone()[0]
        minds.correct(db, pid, accepted=False, note="غلط بود")
        check("بازخورد منفی ثبت شد", minds._penalty(db, "شیر", "جنگل") > 0)
        minds.correct(db, pid, accepted=True)
        check("بازخورد مثبت هم ثبت شد",
              db.execute("SELECT positive FROM weights WHERE term='شیر' "
                         "AND context='جنگل'").fetchone()[0] == 1)
    finally:
        for handle in (gdb, mdb, db):
            if handle is not None:
                handle.close()
        for item in (graph_path, morph_path, minds_path):
            for suffix in ("", "-wal", "-shm", "-journal"):
                Path(str(item) + suffix).unlink(missing_ok=True)
    print("نتیجه:", "سالم" if failures == 0 else f"{failures} مورد ناموفق")
    return 0 if failures == 0 else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="farsi.mindstest", description="تست آفلاین ولگرد و ناظر"
    )
    parser.parse_args(argv)
    return run()


if __name__ == "__main__":
    raise SystemExit(main())