"""Matching: the code hard filter, the rule score and the LLM ranking hand-off (decision 20).

    python -m elastic_match.rank filter [--run-id ID] [--source S]     # hard filter + rule score on `tagged` posts
    python -m elastic_match.rank pull [--limit 20] [--shard i/n]       # post-ranker subagent: a batch to read (needs the brand)
    python -m elastic_match.rank save --model M < scores.json          # post-ranker subagent: store its scores
    python -m elastic_match.rank top [--profile P] [--limit 20]        # the ranked shortlist: IDs + one-line summaries

Nothing here drops a post. `filter` checks each tagged post against the profile's [hard] rules:
a post that fails gets no LLM read, moves straight to `scored` and ranks at the bottom (prune
clears it in time); a post that passes stays `tagged` with hard_pass = 1 until a post-ranker
reads it. Every post gets a rule score from the profile's [rank] weights, so the shortlist is
ordered even before (or without) an LLM read. An LLM score replaces the rule score in
rank_score once saved. Ordering: hard_pass first, then posts an LLM has read (the two scores
are on different scales), then rank_score.

The LLM step reads the compact brand inventory (brand/inventory.md, decision 15), never raw
references/. Without it, `pull` answers {"status": "no_brand"}. This module never calls a model; elastic_match.score does.

Scores are versioned by a hash of the inventory. When it changes, `pull` also returns the
hard-passed `scored` posts last read against another version, after the never-read ones. A stale
post keeps its stage, score and rank until the new score is saved; `top` marks it "stale": true.
Older versions' rows stay in fit_scores as history. `queued` posts are never re-read.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import pycountry

from elastic_match import db
from elastic_match.search_map import load
from elastic_match.tag import get_tags

BRAND = db.ROOT / "brand" / "inventory.md"
TEXT_LIMIT = 4000
_BOILERPLATE = re.compile(
    r"equal (employment )?opportunity|\beeo\b|affirmative action|reasonable accommodation|accommodations? (are|is) "
    r"available|without regard to (race|age|sex)|privacy (notice|policy)|e-?verify|benefits (include|package)|"
    r"\bperks\b|what we offer|why you('ll| will) love|our benefits", re.I)


# --- pure helpers ----------------------------------------------------------------------------

def trim_description(text: str | None, limit: int = TEXT_LIMIT) -> str:
    """Role text without benefits/EEO boilerplate, capped for the token budget."""
    if not text:
        return ""
    paras = [p for p in re.split(r"\n\s*\n", text) if p.strip() and not _BOILERPLATE.search(p)]
    out = "\n\n".join(paras)
    return out if len(out) <= limit else out[:limit].rsplit(" ", 1)[0] + " …"


def _keyword(k: str) -> re.Pattern:
    """A keyword rule: `re:` prefix = case-insensitive regex, else the literal word or phrase (not inside another word)."""
    if k.startswith("re:"):
        return re.compile(k[3:], re.I)
    return re.compile(r"(?<!\w)" + re.escape(k) + r"(?!\w)", re.I)


def _domain(url: str | None) -> str | None:
    host = urlparse(url or "").hostname
    return host.lower().removeprefix("www.") if host else None


def hard_check(row, tags: dict, profile) -> list[str]:
    """Reasons the post fails the profile's hard rules ([] = passes).

    [hard] keys (all optional): include_rule, exclude_seniority, ban_companies (regex on company),
    ban_domains (exact host of apply_url or url, also matches subdomains), require_keywords (any one
    must match), exclude_keywords (none may match), keyword_fields (post columns to search; default title).
    """
    hard = profile.cfg.get("hard", {})
    col = lambda k: (row[k] if k in row.keys() else None) or ""   # noqa: E731  (sqlite3.Row or a plain dict)
    reasons = []
    if hard.get("include_rule", True):
        m = profile.include(row["title"] or "", row["location_raw"] or "")
        if not m.keep:
            reasons.append(m.reason)
    if set(tags.get("seniority", [])) & set(hard.get("exclude_seniority", [])):
        reasons.append("seniority")
    if any(re.search(p, col("company"), re.I) for p in hard.get("ban_companies", [])):
        reasons.append("banned_company")
    bans = {d.lower().removeprefix("www.") for d in hard.get("ban_domains", [])}
    hosts = {h for h in (_domain(col("apply_url")), _domain(col("url"))) if h}
    if any(h == d or h.endswith("." + d) for h in hosts for d in bans):
        reasons.append("banned_domain")
    text = "\n".join(col(f) for f in hard.get("keyword_fields", ["title"]))
    req = hard.get("require_keywords", [])
    if req and not any(_keyword(k).search(text) for k in req):
        reasons.append("missing_keyword")
    if any(_keyword(k).search(text) for k in hard.get("exclude_keywords", [])):
        reasons.append("excluded_keyword")
    return reasons


def _days_since(posted_at: str | None, now: datetime) -> float | None:
    if not posted_at:
        return None
    try:
        d = datetime.fromisoformat(posted_at if "T" in posted_at else posted_at + "T00:00:00+00:00")
    except ValueError:
        return None
    return (now - (d if d.tzinfo else d.replace(tzinfo=timezone.utc))).total_seconds() / 86400


def rule_score(row, tags: dict, profile, now: datetime | None = None) -> float:
    cfg = profile.cfg.get("rank", {})
    now = now or datetime.now(timezone.utc)
    tiers = [profile.intents[i].get("tier") for i in tags.get("role", []) if i in profile.intents]
    s = max((cfg.get("tier", {}).get(t, 0) for t in tiers), default=0)
    s += max((cfg.get("scope", {}).get(v, 0) for v in tags.get("scope", [])), default=0)
    s += max((cfg.get("seniority", {}).get(v, 0) for v in tags.get("seniority", [])), default=0)
    if "years_max" in cfg:
        ys = [int(v) for v in tags.get("years_min", [])]
        if not ys or min(ys) <= cfg["years_max"]:
            s += 10
    if "fresh_days" in cfg:
        age = _days_since(row["posted_at"], now)
        if age is not None and age <= cfg["fresh_days"]:
            s += 5
    return float(min(100, s))


def _brand_label() -> str:
    try:
        return BRAND.relative_to(db.ROOT).as_posix()
    except ValueError:
        return str(BRAND)


def brand_version() -> str | None:
    return hashlib.sha1(BRAND.read_bytes()).hexdigest()[:12] if BRAND.exists() else None


# The newest LLM read of a post `p` for its own profile (rowid breaks ties within a second).
_LATEST = ("(SELECT f.{col} FROM fit_scores f WHERE f.post_id = p.id AND f.profile = COALESCE(p.profile, '') "
           "ORDER BY f.scored_at DESC, f.rowid DESC LIMIT 1)")
_UNREAD = "(p.stage = 'tagged' AND p.hard_pass = 1)"
_STALE = f"(p.stage = 'scored' AND p.hard_pass = 1 AND {_LATEST.format(col='brand_version')} <> ?)"   # ? = current version


def current_score(conn, post_id: str) -> float | None:
    """The post's LLM score for its own profile and the current brand version; None if there isn't one."""
    r = conn.execute("SELECT f.score FROM fit_scores f JOIN posts p ON p.id = f.post_id AND f.profile = COALESCE(p.profile, '') "
                     "WHERE p.id = ? AND f.brand_version = ?", (post_id, brand_version())).fetchone()
    return r["score"] if r else None


def awaiting(conn, profile: str | None = None) -> dict:
    """What `pull` has left to hand out: posts never read, and posts read against another brand version."""
    version = brand_version()
    if version is None:
        return {"unread": 0, "stale": 0}
    count = lambda where, *args: conn.execute(   # noqa: E731
        f"SELECT COUNT(*) FROM posts p WHERE {where} AND (? IS NULL OR p.profile = ?)", (*args, profile, profile)).fetchone()[0]
    return {"unread": count(_UNREAD), "stale": count(_STALE, version)}


def _comp(r) -> str | None:
    if r["comp_min"] is None and r["comp_max"] is None:
        return None
    lo, hi = r["comp_min"], r["comp_max"]
    amt = f"{lo:,.0f}" if lo == hi or hi is None else (f"up to {hi:,.0f}" if lo is None else f"{lo:,.0f}-{hi:,.0f}")
    return " ".join(x for x in (amt, r["currency"], f"/{r['comp_period']}" if r["comp_period"] else None) if x)


def _place(loc: dict) -> str:
    return ", ".join(x for x in (loc.get("city"), loc.get("region"), loc.get("country")) if x)


def _spelled(loc: dict) -> str:
    """A parsed place as words for the profile's location rules, which match names ("Canada"), not ISO codes."""
    country = loc.get("country")
    if country:
        c = pycountry.countries.get(alpha_2=country)
        country = c.name if c else country
    return _place({**loc, "country": country})


def _matched_place(r, scope: str | None, profile) -> str:
    """The post's place to show: the first parsed location that falls in the scope the profile matched
    (a "Toronto; Vancouver" post kept for Vancouver shows Vancouver), with "+N" for the other places."""
    locs = [l for l in (json.loads(r["locations"]) if r["locations"] else []) if _place(l)]
    if not locs:
        return _place({"city": r["city"], "region": r["region"], "country": r["country"]})
    pick = locs[0]
    if profile is not None and scope:
        suffix = " remote" if r["workplace"] == "remote" else ""   # remote scopes need the remote word to apply
        pick = next((l for l in locs if profile.location_scope(_spelled(l) + suffix) == scope), pick)
    return _place(pick) + (f" +{len(locs) - 1}" if len(locs) > 1 else "")


def _where(r, scope: str | None = None, profile=None) -> str:
    place = _matched_place(r, scope, profile)
    parts = [place] if place else []
    if r["workplace"]:
        scope = json.loads(r["remote_scope"]) if r["remote_scope"] else []
        parts.append(r["workplace"] + (f" ({'/'.join(scope)})" if scope else ""))
    return "; ".join(p for p in parts if p) or (r["location_raw"] or "")


# --- stages ----------------------------------------------------------------------------------

def run_filter(conn, run_id: str | None = None, source: str | None = None) -> dict:
    rows = conn.execute("SELECT * FROM posts WHERE stage = 'tagged' AND hard_pass IS NULL AND (? IS NULL OR run_id = ?) "
                        "AND (? IS NULL OR source = ?)", (run_id, run_id, source, source)).fetchall()
    passed = 0
    reasons: dict[str, int] = {}
    t = db.now()
    for r in rows:
        p, tags = load(r["profile"]), get_tags(conn, r["id"])
        fails, score = hard_check(r, tags, p), rule_score(r, tags, p)
        for x in fails:
            reasons[x] = reasons.get(x, 0) + 1
        passed += not fails
        conn.execute("UPDATE posts SET hard_pass = ?, hard_reason = ?, rule_score = ?, rank_score = ?, stage = ?, "
                     "updated_at = ? WHERE id = ?", (int(not fails), ",".join(fails) or None, score, score,
                                                     "tagged" if not fails else "scored", t, r["id"]))
    if rows:
        db.record_stage(conn, run_id=run_id, source=source, stage="hard_filter", n_in=len(rows), n_out=passed,
                        n_failed=len(rows) - passed, notes=json.dumps(reasons))
    conn.commit()
    waiting = conn.execute(f"SELECT COUNT(*) FROM posts p WHERE {_UNREAD}").fetchone()[0] + awaiting(conn)["stale"]
    return {"stage": "hard_filter", "run_id": run_id, "source": source, "checked": len(rows), "passed": passed,
            "failed": len(rows) - passed, "reasons": reasons, "awaiting_llm": waiting, "brand": BRAND.exists()}


def _shard(s: str | None) -> tuple[int, int]:
    i, n = (int(x) for x in (s or "0/1").split("/"))
    if not 0 <= i < n:
        raise ValueError(f"bad shard {s}")
    return i, n


def pull(conn, limit: int = 20, shard: str | None = None) -> dict:
    """A batch for the post-ranker: hard-passed posts not yet read, then those last read against
    another brand version, best rank_score first within each.
    Shards (post id mod n) are disjoint, so parallel rankers never share a post; each ranker
    pulls again from the top of its shard after saving, since saved posts leave the queue."""
    i, n = _shard(shard)
    version = brand_version()
    if version is None:
        return {"status": "no_brand", "notes": f"{_brand_label()} not found; the brand inventory comes first (decision 15)"}
    rows = [r for r in conn.execute(f"SELECT p.* FROM posts p WHERE {_UNREAD} OR {_STALE} "
                                    "ORDER BY p.stage = 'scored', p.rank_score DESC, p.id", (version,))
            if int(r["id"], 16) % n == i][:limit]
    posts = []
    for r in rows:
        tags = get_tags(conn, r["id"])
        posts.append({"post_id": r["id"], "profile": r["profile"], "title": r["title"], "company": r["company"],
                      "where": _where(r), "comp": _comp(r), "seniority": (tags.get("seniority") or ["unknown"])[0],
                      "years_min": (tags.get("years_min") or [None])[0], "text": trim_description(r["description_text"])})
    return {"status": "ok", "brand": _brand_label(), "brand_version": version, "posts": posts}


def save(conn, scores: list[dict], model: str | None) -> dict:
    version = brand_version()
    if version is None:
        return {"status": "no_brand"}
    saved, failed = 0, []
    t = db.now()
    for s in scores:
        pid = s.get("post_id")
        row = conn.execute("SELECT profile, stage FROM posts WHERE id = ?", (pid,)).fetchone()
        try:
            score = float(s["score"])
            assert 0 <= score <= 100 and row is not None
        except (KeyError, TypeError, ValueError, AssertionError):
            failed.append(pid)
            continue
        conn.execute("INSERT OR REPLACE INTO fit_scores (post_id, profile, brand_version, score, must_haves_met, "
                     "must_haves_missing, seniority_gap, explanation, model, scored_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (pid, row["profile"] or "", version, score, json.dumps(s.get("must_haves_met") or []),
                      json.dumps(s.get("must_haves_missing") or []), s.get("seniority_gap"),
                      (s.get("explanation") or "")[:600], model, t))
        conn.execute("UPDATE posts SET rank_score = ?, stage = CASE WHEN stage = 'tagged' THEN 'scored' ELSE stage END, "
                     "updated_at = ? WHERE id = ?", (score, t, pid))
        saved += 1
    db.record_stage(conn, run_id=None, source=None, stage="llm_rank", n_in=len(scores), n_out=saved,
                    n_failed=len(failed), notes=model)
    conn.commit()
    return {"status": "ok", "saved": saved, "failed": len(failed), "failed_ids": failed}


def top(conn, profile: str | None = None, limit: int = 20) -> list[dict]:
    """The ranked shortlist for the owner: IDs and one-line summaries, never post text."""
    version = brand_version()
    rows = conn.execute("SELECT * FROM posts WHERE stage IN ('tagged', 'scored') AND hard_pass IS NOT NULL "
                        "AND (? IS NULL OR profile = ?) ORDER BY hard_pass DESC, (hard_pass = 1 AND stage = 'scored') DESC, "
                        "rank_score DESC, posted_at DESC LIMIT ?",
                        (profile, profile, limit)).fetchall()
    out = []
    for r in rows:
        read = conn.execute(f"SELECT {_LATEST.format(col='brand_version')} FROM posts p WHERE p.id = ?",
                            (r["id"],)).fetchone()[0]           # the brand version last read against; None = rule score
        tags = get_tags(conn, r["id"])
        sen = (tags.get("seniority") or ["unknown"])[0]
        try:
            prof = load(r["profile"]) if r["profile"] else None
        except FileNotFoundError:
            prof = None
        where = _where(r, (tags.get("scope") or [None])[0], prof)
        out.append({"id": r["id"], "rank": r["rank_score"], "by": "llm" if read else "rule",
                    "pass": bool(r["hard_pass"]), **({"stale": True} if read and version and read != version else {}),
                    "summary": " · ".join(x for x in (f"{r['title']} @ {r['company']}", where, sen, _comp(r)) if x)})
    return out


def main(argv=None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stdin.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="python -m elastic_match.rank")
    ap.add_argument("cmd", choices=["filter", "pull", "save", "top"])
    ap.add_argument("--run-id")
    ap.add_argument("--source")
    ap.add_argument("--profile")
    ap.add_argument("--limit", type=int, default=20)
    ap.add_argument("--shard")
    ap.add_argument("--model")
    ap.add_argument("--db")
    ap.add_argument("--input", help="read the JSON from this file instead of stdin")
    a = ap.parse_args(argv)
    db.use_input(a.input)
    conn = db.connect(a.db)
    if a.cmd == "filter":
        print(json.dumps(run_filter(conn, a.run_id, a.source)))
    elif a.cmd == "pull":
        print(json.dumps(pull(conn, a.limit, a.shard), ensure_ascii=False, indent=1))
    elif a.cmd == "save":
        print(json.dumps(save(conn, json.load(sys.stdin), a.model)))
    else:
        print(json.dumps(top(conn, a.profile, a.limit), ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
