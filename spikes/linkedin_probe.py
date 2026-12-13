"""Spike: probe LinkedIn's logged-out public job search through the ported browser fetcher.

Access method: a visible Playwright Chromium opens linkedin.com/jobs/search/?keywords=&location=&f_TPR=&start=
(25 server-rendered cards a page, ul.jobs-search__results-list), then each kept card's /jobs/view/{id}/ page
for the description (3 s apart). The probe keeps it small: one phrase, one search (Vancouver), max_results
10 (one results page plus up to 10 detail pages). Plain Chromium, challenge wait 60 s, scratch browser
profile and scratch DB (see ported_probe_lib). A security check or sign-in wall is the finding: stop.

--full: the profile's real search shape (every intent phrase x both searches), capped at max_results 10 per
search, to find where LinkedIn's limit lands at volume. Writes spikes/results/linkedin_full_probe.json.

Usage: python spikes/linkedin_probe.py [--full]
Writes spikes/results/linkedin_probe.json.
"""
import sys

import ported_probe_lib as lib
from elastic_match.sources import linkedin

FULL = "--full" in sys.argv
NAME = "linkedin"
OUT = "linkedin_full" if FULL else NAME
PHRASES = ["software developer"]
SEARCH = {"location": "Vancouver, British Columbia, Canada"}

recon = {"robots": lib.robots("https://www.linkedin.com", ["/jobs/search/", "/jobs/view/123/", "/jobs/"])}
nav: list = []
lib.patch_browser(NAME, nav)
prof = (lib.narrowed_profile(NAME, max_results=10, recency="week") if FULL
        else lib.narrowed_profile(NAME, PHRASES, SEARCH, max_results=10, recency="week"))
recon["searches"] = len(linkedin.br.searches(prof, NAME, None))
recon["search_url"] = linkedin.build_search_url(PHRASES[0], linkedin.br.searches(prof, NAME, None)[0][1], 0)

conn = lib.scratch_db(OUT)
res = lib.run_fetch(linkedin, prof, conn=conn)
navs = [n for n in nav if "host" in n]
blocks = [i for i, n in enumerate(navs) if "error" in n and ("429" in n["error"] or "403" in n["error"])]
res["nav_summary"] = {
    "navigations": len(navs),
    "search_pages": sum(n["path"].startswith("/jobs/search") for n in navs),
    "job_pages": sum(n["path"].startswith("/jobs/view") for n in navs),
    "status_200": sum(n.get("status") == 200 for n in navs),
    "blocked_status": len(blocks),
    "first_block_at_nav": blocks[0] + 1 if blocks else None,
    "minutes": round((navs[-1]["t"] - navs[0]["t"]) / 60, 1) if navs else 0,
}
desc = conn.execute("SELECT count(*), sum(description_text IS NOT NULL) FROM posts").fetchone()
res["posts_with_description"] = f"{desc[1] or 0}/{desc[0]}"
lib.write(OUT, {"recon": recon, "fetch": res, "navigations": nav, "measured": lib.measure(conn)})
