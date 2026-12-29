"""Every job as a card in the bucket it has reached (docs/ui-design.md).

A bucket is named after the step that empties it, so "sort" is the bucket of jobs found and not yet sorted.
Where a card is comes only from SQLite, so the page shows what happened, never what should have. The page sees
a job move by comparing two answers.
"""
from __future__ import annotations

import json

from elastic_match import apply, codes, rank

SHOWN = 12          # cards sent per bucket; the count says how many there are

_BUCKET = """CASE
    WHEN p.stage IN ('fetched', 'normalized', 'deduped') OR (p.stage = 'tagged' AND p.hard_pass IS NULL) THEN 'sort'
    WHEN p.stage = 'needs_extraction' OR (p.stage = 'tagged' AND p.hard_pass = 1) THEN 'score'
    WHEN p.stage = 'scored' AND p.hard_pass = 1 THEN 'choose'
    ELSE 'aside' END"""
_APP = {"ready": "send", "submitting": "send", "submitted": "mail", "ghosted": "mail", "parked": "you", "unconfirmed": "you",
        "interviewing": "done", "offer": "done", "rejected": "done"}        # anything else is over: set aside
_RULE = {"role": "not a role you look for", "location": "outside your places", "seniority": "wrong seniority",
         "banned_company": "a company you ruled out", "banned_domain": "a site you ruled out",
         "missing_keyword": "missing a word you require", "excluded_keyword": "has a word you exclude"}
_PARKED = {"missing_answer": "It asks something only you can answer", "bot_check": "The site asked if you're human",
           "no_resume": "It has no resume yet", "fill_failed": "The form couldn't be filled in"}
_STATE = {"unconfirmed": "It isn't clear if this one went through", "ghosted": "No reply so far", "interviewing": "They want to talk",
          "offer": "They made an offer", "rejected": "They said no", "closed": "The posting has closed", "failed": "It wasn't sent",
          "withdrawn": "You removed it"}


def _why_aside(p) -> str:
    if p["stage"] == "duplicate":
        return "The same job was already here"
    if p["stage"] == "dropped":
        return "The posting was missing something it needs"
    return "; ".join(_RULE.get(r, r.replace("_", " ")) for r in (p["hard_reason"] or "").split(",") if r).capitalize()


def _card(conn, p, bucket: str) -> dict:
    read = conn.execute("SELECT score, explanation, must_haves_missing FROM fit_scores WHERE post_id = ? "
                        "ORDER BY scored_at DESC, rowid DESC LIMIT 1", (p["id"],)).fetchone()
    try:
        missing = json.loads(read["must_haves_missing"] or "[]") if read else []
    except ValueError:
        missing = []
    return {"id": p["id"], "bucket": bucket, "title": p["title"] or "Untitled job", "company": p["company"] or "Unknown company",
            "place": p["location_raw"] or "", "pay": rank._comp(p) or "", "url": p["apply_url"] or p["url"] or "",
            "score": round(read["score"]) if read else None, "fit": (read["explanation"] or "") if read else "",
            "missing": [str(m) for m in missing][:6] if isinstance(missing, list) else [], "note": "", "app": None}


def buckets(conn) -> dict:
    """{"counts": {bucket: n}, "cards": [...]}, the cards of each bucket in the order the page shows them."""
    counts: dict[str, int] = {}
    cards: list[dict] = []

    def add(card: dict) -> None:
        counts[card["bucket"]] = counts.get(card["bucket"], 0) + 1
        if counts[card["bucket"]] <= SHOWN:
            cards.append(card)

    asked = {c["app_id"] for c in codes.waiting(conn)}
    read = {r[0] for r in conn.execute("SELECT application_id FROM application_forms")}
    for a in conn.execute("SELECT * FROM applications ORDER BY queued_at DESC, id DESC").fetchall():
        state = apply.state(conn, a)
        bucket = "you" if a["id"] in asked else ("write" if a["id"] in read else "check") if state == "queued" else _APP.get(state, "aside")
        if counts.get(bucket, 0) >= SHOWN:
            counts[bucket] += 1
            continue
        p = conn.execute("SELECT * FROM posts WHERE id = ?", (a["post_id"],)).fetchone()
        card = _card(conn, p, bucket)
        card["note"] = ("They emailed you a security code" if a["id"] in asked else
                        _PARKED.get(a["parked_reason"], a["parked_reason"] or "") if state == "parked" else _STATE.get(state, ""))
        card["app"] = {"id": a["id"], "state": state, "channel": a["channel"], "resume": a["resume_variant_id"] is not None,
                       "code": a["id"] in asked, "asks": a["parked_reason"] == "missing_answer" and state == "parked"}
        add(card)

    free = "FROM posts p WHERE NOT EXISTS (SELECT 1 FROM applications a WHERE a.post_id = p.id)"
    totals = {r[0]: r[1] for r in conn.execute(f"SELECT {_BUCKET} b, COUNT(*) {free} GROUP BY b")}
    for bucket, n in totals.items():
        room = SHOWN - min(SHOWN, counts.get(bucket, 0))
        order = "p.rank_score DESC, p.id" if bucket == "choose" else "p.updated_at DESC, p.rowid"
        for p in conn.execute(f"SELECT p.* {free} AND {_BUCKET} = ? ORDER BY {order} LIMIT ?", (bucket, room)).fetchall():
            card = _card(conn, p, bucket)
            card["note"] = _why_aside(p) if bucket == "aside" else ""
            cards.append(card)
        counts[bucket] = counts.get(bucket, 0) + n
    return {"counts": counts, "cards": cards}
