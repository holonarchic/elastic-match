"""Spike: probe hnhiring.com (HN "Who is hiring?" month pages) through the ported fetcher's browser route.

Access method: plain HTTP gets BunnyCDN's "Bunny Shield" JS challenge (HTTP 403 on every path, robots.txt
included; probe run 1, 2026-12-13). So elastic_match.sources.hnhiring.fetch opens a visible Chromium: the
homepage's newest non-freelancer /month-yyyy link, then that month page ~3 s later, read in one page-JS
pass (ITEMS_JS, trimmed fields only). A Bunny Shield page goes to the owner wait (60 s here), then Blocked.

The probe (see ported_probe_lib): scratch browser profile, scratch DB, every navigation logged, screenshots
and the window kept open on failure. One month, max_results 30 kept. Recon: robots.txt by plain HTTP (records
the block), the newest HN thread on the Algolia API (to compare months), and on the month page the child
structure of the first 3 li (STRUCTURE_JS) to pin the markup, plus counts of how the li parsed.

Usage: python spikes/hnhiring_probe.py
Writes spikes/results/hnhiring_probe.json.
"""
import re

import ported_probe_lib as lib
from elastic_match.sources import hnhiring

NAME = "hnhiring"
MAX_KEPT = 30
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")


def redact(text: str) -> str:
    """No email addresses in the results."""
    return EMAIL.sub("<email>", text or "")


def when_shape(w: str) -> str:
    """'2026-12-11' -> '9999-99-99', 'about 16 hours ago' -> 'about 99 hours ago': one entry per format."""
    return re.sub(r"\d", "9", re.sub(r"\d+", lambda m: "9" * min(len(m.group()), 4), w or ""))

recon = {"robots": lib.robots("https://hnhiring.com", ["/", "/december-2026", "/november-2026"])}
http = lib.CountingSession(delay=3, api_hosts=("hn.algolia.com",))

# Newest "Who is hiring?" thread on HN.
hits = http.get("https://hn.algolia.com/api/v1/search_by_date",
                params={"tags": "story,author_whoishiring", "hitsPerPage": 10}, headers=lib.UA, timeout=30).json()["hits"]
threads = [h for h in hits if h["title"].startswith("Ask HN: Who is hiring?")]
if threads:
    t = threads[0]
    recon["hn_latest_thread"] = {"title": t["title"], "created_at": t["created_at"][:10],
                                 "num_comments": t.get("num_comments")}

# Record what the fetcher sees, without changing what it does.
_newest = hnhiring.newest_month


def newest_month(hrefs):
    hrefs = list(hrefs or [])
    recon["home_month_links"] = sorted({h for h in hrefs if h and re.search(r"[a-z]+-\d{4}/?$", h)})[:10]
    recon["site_current_month"] = _newest(hrefs)
    return recon["site_current_month"]


hnhiring.newest_month = newest_month
_read = hnhiring._read_items


def read_items(page):
    items = _read(page)
    recon["li_structure_first3"] = page.evaluate(hnhiring.STRUCTURE_JS)
    skipped: dict = {}
    posts = hnhiring.posts_from_items(items, page.url, skipped=skipped)
    shapes: dict = {}
    for i in items:
        shapes[when_shape(i["when"])] = shapes.get(when_shape(i["when"]), 0) + 1
    prof = lib.load(lib.PROFILE)
    dates = [p["posted_at"] for p in posts]
    recon["month_page"] = {
        "url": page.url, "li": len(items), "hidden": sum(bool(i.get("hidden")) for i in items),
        "with_body": sum(i["has_body"] for i in items), "with_user": sum(i["has_user"] for i in items),
        "with_when": sum(bool(i["when"]) for i in items), "first_line_empty": sum(not i["first"] for i in items),
        "first_line_no_pipe": sum(bool(i["first"]) and "|" not in i["first"] for i in items),
        "seeking": sum(hnhiring.is_seeker(i["first"], i["text"]) for i in items),
        "skipped": skipped,
        "when_formats": shapes,     # every `when` format on the page, with counts
        "when_samples": [i["when"] for i in items[:8]],
        "first_line_samples": [redact(i["first"][:100]) for i in items[:5]],
        "no_pipe_first_line_samples": [redact(i["first"][:80]) for i in items
                                       if i["first"] and "|" not in i["first"]
                                       and not hnhiring.is_seeker(i["first"], i["text"])][:8],
        "parsed_posts": len(posts),
        "posted_at_range": [min(dates, default=None), max(dates, default=None)],
        "newest_first": dates == sorted(dates, reverse=True),
        "posted_at_by_day": {d: dates.count(d) for d in sorted(set(dates), reverse=True)},
        "with_resolved_domain": sum(bool(p["resolved_domain"]) for p in posts),
        "with_location": sum(bool(p["location"]) for p in posts),
        "duplicate_ids": len(posts) - len({p["url"] for p in posts}),
        "role_pass": sum(bool(prof.match_title(p["title"])) for p in posts),
        "include_pass": sum(prof.include(p["title"], p["location_text"]).keep for p in posts),
    }
    print("month page:", {k: v for k, v in recon["month_page"].items() if not k.endswith("samples")}, flush=True)
    return items


hnhiring._read_items = read_items

nav: list = []
lib.patch_browser(NAME, nav)
prof = lib.narrowed_profile(NAME, max_results=MAX_KEPT)
conn = lib.scratch_db(NAME)
res = lib.run_fetch(hnhiring, prof, conn=conn)
print("fetch:", res, flush=True)
lib.write(NAME, {"recon": recon, "fetch": res, "navigations": nav, "requests_plain_http": http.summary(),
                 "measured": lib.measure(conn)})
