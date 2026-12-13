"""Spike: probe Glassdoor's job search through the ported browser fetcher (logged out).

Access method: a visible Playwright Chromium opens glassdoor.com/Job/jobs.htm?sc.keyword=&locKeyword=&fromAge=&p=
(about 30 cards a page; page n by the p= URL parameter, never the pager), then each kept card's job page for
description, pay and rating (2.5 s apart plus jitter). Challenge wait 60 s, scratch browser profile and
scratch DB (see ported_probe_lib). The owner watches the window; on a failure it stays open.

Default (small), two passes:
  (a) "small": one phrase, one search (Vancouver, BC), max_results 10, recency week: one results page plus
      up to 10 job pages.
  (b) "paging": the same phrase and search, no max_results, job pages skipped (cards only): up to 3 results
      pages, so the log shows whether p=2 / p=3 bring new job IDs and keep the location.
--full: the profile's real search shape (every intent phrase x both searches), capped at max_results 10 per
search (one results page each), as linkedin_probe.py --full. Writes spikes/results/glassdoor_full_probe.json.

Each results page is logged in "pages": the URL asked for, the URL the browser ended on (a redirect that loses
the location shows here), the card count, new job IDs, and every card's location (what the include rule saw).

Usage: python spikes/glassdoor_probe.py [--full]
Writes spikes/results/glassdoor_probe.json.
"""
import sys
from urllib.parse import parse_qs, urlsplit

import ported_probe_lib as lib
from elastic_match.sources import glassdoor

FULL = "--full" in sys.argv
NAME = "glassdoor"
OUT = "glassdoor_full" if FULL else NAME
PHRASES = ["software developer"]
SEARCH = {"location": "Vancouver, BC"}

recon = {"robots": lib.robots("https://www.glassdoor.com", ["/Job/", "/job-listing/", "/Jobs/", "/partner/"])}
nav: list = []
lib.patch_browser(NAME, nav)

# --- page log: wrap the fetcher's results reader and card parser (in memory only) ----------------------
pages: list = []
_results, _extract = glassdoor._results, glassdoor.extract_cards


def _short(url: str) -> str:
    u = urlsplit(url or "")
    return (u.path + ("?" + u.query if u.query else ""))[:200]


def results(sp, url, t):
    if "user_agent" not in recon:
        try:
            recon["user_agent"] = sp.evaluate("navigator.userAgent")
        except Exception:  # noqa: BLE001
            pass
    entry = {"asked": _short(url)}
    pages.append(entry)
    html = _results(sp, url, t)
    entry["ended_on"] = _short(sp.url)
    entry["listings"] = html is not None
    return html


def extract_cards(html):
    cards = _extract(html)
    if pages:
        e = pages[-1]
        e["cards"] = len(cards)
        e["card_locations"] = [(c["location"] or "")[:50] for c in cards]
        ids = [glassdoor.job_id(glassdoor.clean_job_url(c["href"])) for c in cards if c["href"]]
        e["job_ids"] = ids
    return cards


glassdoor._results, glassdoor.extract_cards = results, extract_cards


def summarize(page_log: list) -> list:
    """New job IDs per page within each search (a search restarts at an `asked` URL without p=)."""
    seen: set = set()
    out = []
    for e in page_log:
        if "p" not in parse_qs(urlsplit(e["asked"]).query):   # page 1 (or the no-location retry of it)
            seen = set()
        ids = e.get("job_ids", [])
        out.append({"asked": e["asked"][:120], "ended_on": e.get("ended_on", "")[:120], "cards": e.get("cards", 0),
                    "new_ids": len(set(ids) - seen)})
        seen |= set(ids)
    return out


def nav_summary(conn, entries: list) -> dict:
    navs = [n for n in entries if "host" in n]
    blocks = [i for i, n in enumerate(navs) if "error" in n and ("429" in n["error"] or "403" in n["error"])]
    desc = conn.execute("SELECT count(*), sum(description_text IS NOT NULL) FROM posts").fetchone()
    return {
        "navigations": len(navs),
        "search_pages": sum(n["path"].startswith("/Job/") for n in navs),
        "job_pages": sum(not n["path"].startswith("/Job/") for n in navs),
        "status_200": sum(n.get("status") == 200 for n in navs),
        "blocked_status": len(blocks),
        "first_block_at_nav": blocks[0] + 1 if blocks else None,
        "owner_waits": sum("owner_wait" in n for n in entries),
        "minutes": round((navs[-1]["t"] - navs[0]["t"]) / 60, 1) if navs else 0,
        "posts_with_description": f"{desc[1] or 0}/{desc[0]}",
    }


def one(label: str, prof, *, skip_job_pages: bool = False) -> dict:
    pages.clear()
    start = len(nav)
    real = glassdoor._detail, glassdoor.DELAY, glassdoor.JITTER
    if skip_job_pages:   # a failed job page keeps the card data: cards only, no job-page requests, no per-card wait
        def no_detail(*a, **kw):
            raise RuntimeError("probe: job pages skipped in this pass")
        glassdoor._detail, glassdoor.DELAY, glassdoor.JITTER = no_detail, 0, 0
    conn = lib.scratch_db(f"{NAME}_{label}" if not FULL else OUT)
    try:
        res = lib.run_fetch(glassdoor, prof, conn=conn)
    finally:
        glassdoor._detail, glassdoor.DELAY, glassdoor.JITTER = real
    res["nav_summary"] = nav_summary(conn, nav[start:])
    res["pages_summary"] = summarize(pages)
    out = {"fetch": res, "pages": list(pages), "measured": lib.measure(conn)}
    print(label, {k: v for k, v in res.items() if k != "pages_summary"}, flush=True)
    return out


if FULL:
    prof = lib.narrowed_profile(NAME, max_results=10, recency="week")
    plan = glassdoor.br.searches(prof, NAME, None)
    recon["searches"] = len(plan)
    recon["search_url"] = glassdoor.build_search_url(plan[0][0], plan[0][1], 0)
    r = one("full", prof)
    lib.write(OUT, {"recon": recon, "fetch": r["fetch"], "pages": r["pages"], "navigations": nav,
                    "measured": r["measured"]})
else:
    passes = {}
    prof = lib.narrowed_profile(NAME, PHRASES, SEARCH, max_results=10, recency="week")
    recon["search_url"] = glassdoor.build_search_url(PHRASES[0], glassdoor.br.searches(prof, NAME, None)[0][1], 0)
    passes["small"] = one("small", prof)
    if passes["small"]["fetch"]["status"] != "blocked":
        paging = lib.narrowed_profile(NAME, PHRASES, SEARCH, recency="week")
        passes["paging"] = one("paging", paging, skip_job_pages=True)
    lib.write(NAME, {"recon": recon, "passes": passes, "navigations": nav,
                     "fetch": {k: v["fetch"]["status"] for k, v in passes.items()},
                     "measured": passes["small"]["measured"]})
