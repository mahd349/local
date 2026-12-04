# D:\Python\farsi\graphtest.py
"""Offline check that rare-event inflation is damped, not rewarded."""
from __future__ import annotations

import argparse
import sqlite3
import uuid
from pathlib import Path

from agent.config import TMP_DIR, ensure_dirs

from . import graph

SCHEMA = """
CREATE TABLE terms(term TEXT PRIMARY KEY, freq REAL, docs INTEGER, updated_ts REAL);
CREATE TABLE pairs(a TEXT, b TEXT, n REAL, PRIMARY KEY(a,b));
CREATE INDEX idx_pairs_a ON pairs(a, n DESC);
"""
TOTALS = {"tokens": 10000.0, "windows": 5000.0}


def _build(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(str(path))
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    rows = [("شیر", 200.0, 50), ("موز", 100.0, 20), ("خواستیم", 5.0, 2),
            ("و", 9000.0, 900), ("پنیر", 80.0, 15)]
    for term, freq, docs in rows:
        db.execute("INSERT INTO terms VALUES(?,?,?,0)", (term, freq, docs))
    links = [("شیر", "خواستیم", 3.0), ("شیر", "موز", 20.0),
             ("شیر", "پنیر", 12.0), ("شیر", "و", 500.0), ("شیر", "شیر", 16.0)]
    for a, b, n in links:
        db.execute("INSERT INTO pairs VALUES(?,?,?)", (a, b, n))
    db.commit()
    return db


def run() -> int:
    ensure_dirs()
    path = TMP_DIR / f"graph-{uuid.uuid4().hex}.db"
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
        db = _build(path)
        terms = graph.load_terms(db)
        mass = graph.smoothed_mass(terms)
        check("جرمِ هموارشده مثبت است", mass > 0)
        solid, solid_pmi = graph.association(20.0, 200.0, 100.0, TOTALS, mass)
        rare, rare_pmi = graph.association(3.0, 200.0, 5.0, TOTALS, mass)
        check("اطلاعاتِ خام واژهٔ نادر را بالا می‌برد", rare_pmi > solid_pmi)
        check("امتیازِ نهایی واژهٔ نادر را پایین می‌آورد", solid > rare)
        check("امتیاز در بازهٔ صفر و یک است", 0.0 <= solid <= 1.0)
        at_chance, _ = graph.association(80.0, 200.0, 9000.0, TOTALS, mass)
        check("هم‌رخدادی در حدِ شانس امتیاز ندارد", at_chance == 0.0)
        check("شمارِ صفر امتیاز ندارد",
              graph.association(0.0, 200.0, 100.0, TOTALS, mass)[0] == 0.0)
        rows = list(graph.iter_assoc(db, terms, TOTALS, total_docs=1000,
                                     max_df_ratio=0.20, keep=8, min_pair=2.0,
                                     alpha=graph.ALPHA, k=graph.RELIABILITY_K))
        names = [b for _a, b, _w, _n in rows]
        check("یالِ خودارجاع حذف شد", "شیر" not in names)
        check("حرفِ ربط حذف شد", "و" not in names)
        check("همسایهٔ محتوایی ماند", set(names) == {"موز", "پنیر", "خواستیم"})
        check("هم‌نشینیِ محکم اول است", names[0] == "موز")
        check("واژهٔ نادر آخر است", names[-1] == "خواستیم")
        capped = list(graph.iter_assoc(db, terms, TOTALS, total_docs=1000,
                                       max_df_ratio=0.20, keep=2, min_pair=2.0,
                                       alpha=graph.ALPHA, k=graph.RELIABILITY_K))
        check("سقف هر واژه اعمال شد", len(capped) == 2)
    finally:
        if db is not None:
            db.close()
        for suffix in ("", "-wal", "-shm", "-journal"):
            Path(str(path) + suffix).unlink(missing_ok=True)
    print("نتیجه:", "سالم" if failures == 0 else f"{failures} مورد ناموفق")
    return 0 if failures == 0 else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="farsi.graphtest", description="تست آفلاین گراف ربط"
    )
    parser.parse_args(argv)
    return run()


if __name__ == "__main__":
    raise SystemExit(main())