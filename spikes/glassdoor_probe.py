"""Spike: probe Glassdoor's job search through the ported browser fetcher (logged out).

Access method: a visible Playwright Chromium opens glassdoor's job search (about 30 cards a page), then each
kept card's job page for description, pay and rating (3 s apart). Kept small: one phrase, one search
(Vancouver, BC), max_results 10, logged out. Challenge wait 60 s, scratch browser profile and scratch DB
(see ported_probe_lib). A security check or sign-in wall is the finding: stop.

Usage: python spikes/glassdoor_probe.py
Writes spikes/results/glassdoor_probe.json.
"""
import ported_probe_lib as lib
from elastic_match.sources import glassdoor

NAME = "glassdoor"
PHRASES = ["software developer"]
SEARCH = {"location": "Vancouver, BC"}

recon = {"robots": lib.robots("https://www.glassdoor.com", ["/Job/", "/job-listing/", "/Jobs/"])}
nav: list = []
lib.patch_browser(NAME, nav)
prof = lib.narrowed_profile(NAME, PHRASES, SEARCH, max_results=10, recency="week")
recon["search_url"] = glassdoor.build_search_url(PHRASES[0], glassdoor.br.searches(prof, NAME, None)[0][1], 0)

conn = lib.scratch_db(NAME)
res = lib.run_fetch(glassdoor, prof, conn=conn)
lib.write(NAME, {"recon": recon, "fetch": res, "navigations": nav, "measured": lib.measure(conn)})
