"""Merge identical postings after normalization (decision 17).

    python -m elastic_match.dedupe [--run-id ID] [--source S]

Works on posts at stage `normalized`. Two posts are the same job when they have the same
company and either the same title + location, or the same description hash (a repost under
a new ID). The canonical post is the one from the most preferred source
(`[dedupe] source_priority` in config/settings.toml, e.g. the employer's own ATS before an
aggregator), then the earliest seen. Posts already past `normalized` stay canonical so work
done on them isn't thrown away; when a copy from a more preferred source arrives later, the
canonical post takes over that copy's apply_url, ats and board_key, so applications still go
to the employer directly. The canonical post fills its empty fields from the duplicates;
duplicates move to `duplicate`, get a dup_links row, and get no LLM work. Canonical normalized
posts move on to `deduped`, the hand-off from acquisition to matching (decision 20).
Prints counts only.
"""
from __future__ import annotations

import argparse
import json
import re
import sys

from elastic_match import db
from elastic_match.search_map import normalize_title

_SUFFIX = re.compile(r"\b(inc|incorporated|ltd|limited|llc|corp|corporation|co|company|plc|gmbh|ulc)\b\.?")
MERGE_FIELDS = ("apply_url", "ats", "board_key", "comp_min", "comp_max", "currency", "comp_period", "posted_at",
                "workplace", "remote_scope", "description_text", "content_hash")
LATER = ("deduped", "tagged", "scored", "queued")
ROUTING_FIELDS = ("apply_url", "ats", "board_key")   # where an application goes


def norm_company(s: str | None) -> str:
    s = re.sub(r"[^\w\s]", " ", (s or "").lower())
    return " ".join(_SUFFIX.sub(" ", s).split())


def norm_text(s: str | None) -> str:
    return " ".join(normalize_title(s or "").split())


def place(p) -> str:
    """Where the job is, from the normalized fields: every named city/country plus the remote scope.
    Falls back to the raw location string for posts without parsed places."""
    try:
        locs = json.loads(p["locations"]) if p["locations"] else []
    except ValueError:
        locs = []
    places = sorted({f"{norm_text(loc.get('city'))}|{loc.get('country') or ''}" for loc in locs
                     if loc.get("city") or loc.get("country")})
    if places or p["remote_scope"]:
        return f"{p['remote_scope'] or ''}#{';'.join(places)}"
    return norm_text(p["location_raw"])


def keys(p) -> list[tuple]:
    company = norm_company(p["company"])
    if not company:
        return []
    out = []
    if p["title"]:
        out.append(("tl", company, norm_text(p["title"]), place(p)))
    if p["content_hash"]:
        out.append(("ch", company, p["content_hash"]))
    return out


def why(a, b) -> str:
    ka, kb = set(keys(a)), set(keys(b))
    return "same_title_location" if any(k[0] == "tl" for k in ka & kb) else (
        "same_description" if ka & kb else "transitive")


def dedupe(conn, run_id: str | None = None, source: str | None = None) -> dict:
    priority = db.settings().get("dedupe", {}).get("source_priority", [])
    prio = lambda p: priority.index(p["source"]) if p["source"] in priority else len(priority)  # noqa: E731
    rank = lambda p: (0 if p["stage"] in LATER else 1, prio(p), p["first_seen_at"], p["id"])  # noqa: E731 - keep work done
    pending = conn.execute("SELECT * FROM posts WHERE stage = 'normalized' AND (? IS NULL OR run_id = ?) "
                           "AND (? IS NULL OR source = ?)", (run_id, run_id, source, source)).fetchall()
    if not pending:
        return {"stage": "dedupe", "run_id": run_id, "checked": 0, "duplicates": 0, "canonical": 0}

    # Candidates: the pending posts plus every live canonical post they could match.
    pool = {p["id"]: p for p in pending}
    for p in conn.execute(f"SELECT * FROM posts WHERE stage IN ({','.join('?' * len(LATER))})", LATER):
        pool.setdefault(p["id"], p)
    for p in conn.execute("SELECT * FROM posts WHERE stage = 'normalized'"):
        pool.setdefault(p["id"], p)

    # Union-find over shared keys.
    parent = {pid: pid for pid in pool}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    first: dict = {}
    for pid, p in pool.items():
        for k in keys(p):
            if k in first:
                a, b = find(first[k]), find(pid)
                if a != b:
                    parent[b] = a
            else:
                first[k] = pid

    groups: dict = {}
    for pid in pool:
        groups.setdefault(find(pid), []).append(pool[pid])

    t, dups, canon, rerouted = db.now(), 0, 0, 0
    pending_ids = {p["id"] for p in pending}
    for members in groups.values():
        members.sort(key=rank)
        head, rest = members[0], members[1:]
        fill = {f: next((m[f] for m in rest if m[f] is not None), None) for f in MERGE_FIELDS if head[f] is None}
        fill = {k: v for k, v in fill.items() if v is not None}
        better = sorted((m for m in rest if prio(m) < prio(head) and m["apply_url"]), key=prio)
        if better:  # a more preferred source's copy arrived after head was processed: route through it
            fill |= {f: better[0][f] for f in ROUTING_FIELDS if better[0][f] is not None}
            rerouted += 1
        if fill:
            conn.execute(f"UPDATE posts SET {', '.join(f'{k} = ?' for k in fill)}, updated_at = ? WHERE id = ?",
                         (*fill.values(), t, head["id"]))
        if head["id"] in pending_ids:
            conn.execute("UPDATE posts SET stage = 'deduped', updated_at = ? WHERE id = ?", (t, head["id"]))
            canon += 1
        for m in rest:
            if m["stage"] in LATER:  # two already-processed posts: leave them, they were judged apart earlier
                continue
            conn.execute("UPDATE posts SET stage = 'duplicate', updated_at = ? WHERE id = ?", (t, m["id"]))
            conn.execute("INSERT OR REPLACE INTO dup_links (post_id, canonical_id, reason, linked_at) VALUES (?,?,?,?)",
                         (m["id"], head["id"], why(m, head), t))
            dups += 1
    db.record_stage(conn, run_id=run_id, source=source, stage="dedupe", n_in=len(pending), n_out=canon, n_failed=0,
                    notes=f"{dups} duplicates, {rerouted} rerouted")
    conn.commit()
    return {"stage": "dedupe", "run_id": run_id, "checked": len(pending), "duplicates": dups, "canonical": canon}


def main(argv=None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="python -m elastic_match.dedupe")
    ap.add_argument("--run-id")
    ap.add_argument("--source")
    ap.add_argument("--db")
    a = ap.parse_args(argv)
    print(json.dumps(dedupe(db.connect(a.db), a.run_id, a.source)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
