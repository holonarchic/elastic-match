"""Spike: probe HN "Who is hiring?" through the HN Algolia API with the hn_whoishiring fetcher (ELM-17).

Access method: plain HTTP to the official Algolia API (0.2 s apart). search_by_date?tags=story,author_whoishiring
finds the newest thread; search_by_date?tags=comment,story_{id} at a fixed hitsPerPage, paged until a page
brings no new objectID, gives its comments; top-level ones (parent_id == story id) are the posts.
elastic_match.sources.hn_whoishiring.fetch runs once, full month (since=None), into a scratch DB.

Also compares with the hnhiring.com browser run (spikes/results/hnhiring_probe.json / .db, if present): the
thread's top-level comments vs hnhiring's li count, parse counts, and overlap of kept posts by company+title.

Usage: python spikes/hn_whoishiring_probe.py
Writes spikes/results/hn_whoishiring_probe.json.
"""
import json
import re
import sqlite3
from collections import Counter

import ported_probe_lib as lib
from elastic_match.sources import hn_whoishiring as hw

NAME = "hn_whoishiring"
recon: dict = {"robots": lib.robots("https://hn.algolia.com", ["/api/v1/search_by_date"])}
http = lib.CountingSession(delay=3, api_hosts=("hn.algolia.com",))

# See every top-level comment the fetcher reads, without extra requests.
_tlc = hw.top_level_comments
seen_threads: list = []


def top_level_comments(h, story, cutoff):
    hits, pages = _tlc(h, story, cutoff)
    prof = lib.load(lib.PROFILE)
    skipped: dict = {}
    posts = [p for p in (hw.parse_comment(x, skipped) for x in hits) if p]
    days = Counter(p["posted_at"][:10] for p in posts)
    seen_threads.append({
        "title": story.get("title"), "created_at": (story.get("created_at") or "")[:10],
        "num_comments": story.get("num_comments"), "comment_pages": pages, "top_level": len(hits),
        "parsed_posts": len(posts), "skipped": skipped,
        "posted_at_range": [min(days, default=None), max(days, default=None)],
        "posts_by_day": dict(sorted(days.items(), reverse=True)),
        "with_resolved_domain": sum(bool(p["resolved_domain"]) for p in posts),
        "with_location": sum(bool(p["location"]) for p in posts),
        "duplicate_ids": len(posts) - len({p["id"] for p in posts}),
        "role_pass": sum(bool(prof.match_title(p["title"])) for p in posts),
        "include_pass": sum(prof.include(p["title"], p["location_text"]).keep for p in posts),
    })
    return hits, pages


hw.top_level_comments = top_level_comments

conn = lib.scratch_db(NAME)
res = lib.run_fetch(hw, lib.narrowed_profile(NAME), conn=conn, session=http)


def key(company, title):
    return re.sub(r"[^a-z0-9]+", "", f"{company}|{title}".lower())


compare: dict = {}
hh_json, hh_db = lib.RESULTS / "hnhiring_probe.json", lib.RESULTS / "hnhiring_probe.db"
if hh_json.exists():
    mp = json.loads(hh_json.read_text(encoding="utf-8")).get("recon", {}).get("month_page", {})
    compare["hnhiring_month_page"] = {k: mp.get(k) for k in ("url", "li", "parsed_posts", "seeking", "skipped",
                                                             "role_pass", "include_pass", "posted_at_range",
                                                             "with_resolved_domain")}
if hh_db.exists():
    c = sqlite3.connect(f"file:{hh_db.as_posix()}?mode=ro", uri=True)
    hh = {key(a, b) for a, b in c.execute("SELECT company, title FROM posts")}
    c.close()
    hw_kept = {key(a, b) for a, b in conn.execute("SELECT company, title FROM posts")}
    compare["kept_overlap"] = {"hnhiring_kept": len(hh), "hn_whoishiring_kept": len(hw_kept),
                               "both": len(hh & hw_kept), "only_hnhiring": len(hh - hw_kept),
                               "only_hn_whoishiring": len(hw_kept - hh)}
    compare["only_hnhiring_titles"] = sorted(hh - hw_kept)[:10]
    compare["only_hn_whoishiring_titles"] = sorted(hw_kept - hh)[:10]

lib.write(NAME, {"recon": recon, "threads": seen_threads, "fetch": res, "requests": http.summary(),
                 "compare_hnhiring": compare, "measured": lib.measure(conn)})
print(json.dumps({"threads": seen_threads, "compare": compare}, ensure_ascii=False, indent=1))
