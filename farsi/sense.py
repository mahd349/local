# D:\Python\farsi\sense.py
"""Whole-sentence context instead of a single keyword.

A word like شیر has more than one use, and the sentence around it decides which
one. Neighbours of the word are grouped by how strongly they co-occur with each
other, then the group matching the rest of the sentence wins. Function words are
dropped by document frequency rather than a hand-written list, so the filter
adapts as the corpus grows.
"""
from __future__ import annotations

import math
import sqlite3

from .text import tokens

MAX_DF_RATIO = 0.20
MAX_CONTEXT = 8
MAX_FOCUS = 4
NEIGHBOR_POOL = 32
SENSE_GROUPS = 3
GROUP_LINK = 0.15
MATCH_BONUS = 3.0


def total_docs(cdb: sqlite3.Connection) -> int:
    return int(cdb.execute("SELECT COUNT(*) FROM docs").fetchone()[0])


def _df_map(ldb: sqlite3.Connection, words: list[str]) -> dict[str, int]:
    found: dict[str, int] = {}
    for word in words:
        row = ldb.execute("SELECT n FROM df WHERE term=?", (word,)).fetchone()
        if row is not None:
            found[word] = int(row["n"])
    return found


def content_terms(ldb: sqlite3.Connection, text: str, *, total: int,
                  max_df_ratio: float = MAX_DF_RATIO,
                  limit: int = MAX_CONTEXT) -> list[dict]:
    words: list[str] = []
    for word in tokens(text):
        if word not in words:
            words.append(word)
    counts = _df_map(ldb, words)
    ceiling = max(1, int(total)) * float(max_df_ratio)
    kept = []
    for word in words:
        count = counts.get(word, 0)
        if count <= 0 or count > ceiling:
            continue
        idf = math.log((int(total) + 1) / (count + 1)) + 1.0
        kept.append({"term": word, "df": count, "idf": round(idf, 4)})
    kept.sort(key=lambda item: (-item["idf"], item["term"]))
    return kept[:limit]


def _pair(udb: sqlite3.Connection, a: str, b: str) -> float:
    row = udb.execute("SELECT n FROM pairs WHERE a=? AND b=?", (a, b)).fetchone()
    if row is not None:
        return float(row["n"])
    row = udb.execute("SELECT n FROM pairs WHERE a=? AND b=?", (b, a)).fetchone()
    return float(row["n"]) if row is not None else 0.0


def _adjacent(udb: sqlite3.Connection, a: str, b: str) -> float:
    forward = udb.execute("SELECT n FROM grams WHERE prev=? AND nxt=?",
                          (a, b)).fetchone()
    backward = udb.execute("SELECT n FROM grams WHERE prev=? AND nxt=?",
                           (b, a)).fetchone()
    return (float(forward["n"]) if forward else 0.0) + \
           (float(backward["n"]) if backward else 0.0)


def context_score(udb: sqlite3.Connection, term: str, others: list[str],
                  idf: dict[str, float]) -> float:
    score = 0.0
    for other in others:
        if other == term:
            continue
        weight = idf.get(other, 1.0)
        score += math.log1p(_pair(udb, term, other)) * weight
        score += 0.5 * math.log1p(_adjacent(udb, term, other)) * weight
    return round(score, 4)


def neighbor_pool(udb: sqlite3.Connection, term: str, *,
                  pool: int = NEIGHBOR_POOL) -> list[tuple[str, float]]:
    rows = udb.execute(
        "SELECT b, n FROM pairs WHERE a=? ORDER BY n DESC LIMIT ?",
        (term, int(pool))).fetchall()
    return [(row["b"], float(row["n"])) for row in rows]


def sense_groups(udb: sqlite3.Connection, term: str, *,
                 pool: int = NEIGHBOR_POOL, groups: int = SENSE_GROUPS,
                 link: float = GROUP_LINK) -> list[dict]:
    """Greedy grouping: a neighbour joins the seed when the two co-occur."""
    remaining = neighbor_pool(udb, term, pool=pool)
    out: list[dict] = []
    while remaining and len(out) < int(groups):
        seed, seed_n = remaining.pop(0)
        members = [seed]
        kept: list[tuple[str, float]] = []
        for name, count in remaining:
            shared = _pair(udb, seed, name)
            if shared >= float(link) * min(seed_n, count):
                members.append(name)
            else:
                kept.append((name, count))
        remaining = kept
        out.append({"seed": seed, "members": members})
    return out


def group_score(udb: sqlite3.Connection, members: list[str],
                others: list[str], idf: dict[str, float]) -> tuple[float, int]:
    score = 0.0
    hits = 0
    for member in members:
        for other in others:
            weight = idf.get(other, 1.0)
            if member == other:
                score += MATCH_BONUS * weight
                hits += 1
                continue
            score += math.log1p(_pair(udb, member, other)) * weight
    return round(score, 4), hits


def disambiguate(udb: sqlite3.Connection, ldb: sqlite3.Connection, text: str,
                 *, total: int) -> dict:
    terms = content_terms(ldb, text, total=total)
    if not terms:
        return {"focus": "", "peers": [], "context": [], "groups": [],
                "reason": "no-content-word"}
    idf = {item["term"]: item["idf"] for item in terms}
    ranked = []
    for item in terms[:MAX_FOCUS]:
        others = [x["term"] for x in terms if x["term"] != item["term"]]
        groups = sense_groups(udb, item["term"])
        wide = sum(1 for group in groups if len(group["members"]) > 1)
        ranked.append({
            "term": item["term"],
            "idf": item["idf"],
            "ambiguity": wide,
            "fit": context_score(udb, item["term"], others, idf),
            "groups": groups,
        })
    # The word that actually needs resolving is the one with several senses.
    ranked.sort(key=lambda item: (-item["ambiguity"], -item["idf"], item["term"]))
    chosen = ranked[0]
    focus = chosen["term"]
    others = [item["term"] for item in terms if item["term"] != focus]
    if not chosen["groups"]:
        return {"focus": focus, "peers": [], "context": others, "groups": [],
                "reason": "no-neighbors"}
    scored = []
    for group in chosen["groups"]:
        value, hits = group_score(udb, group["members"], others, idf)
        scored.append({"seed": group["seed"], "members": group["members"],
                       "fit": value, "hits": hits})
    scored.sort(key=lambda group: (-group["fit"], -len(group["members"]),
                                   group["seed"]))
    best = scored[0]
    reason = "context-sense" if best["hits"] or best["fit"] > 0 else "default-sense"
    return {"focus": focus, "peers": best["members"], "context": others,
            "groups": scored, "reason": reason, "ranked": ranked}