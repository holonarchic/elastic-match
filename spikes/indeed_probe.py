"""Spike: probe Indeed's job search through the ported browser fetcher (logged out).

Access method: a visible Playwright Chromium opens {host}/jobs?q=&l=&fromage=&start= (a country location
goes to that country's host: Vancouver, BC -> ca.indeed.com), reads the cards in one pass, then clicks each
kept card for the inline description (3 s apart). Kept small: one phrase, one search (Vancouver, BC),
max_results 10, logged out (1 page). Three passes: (a) the profile's "Vancouver, BC" as the fetcher builds
it (www.indeed.com), (b) the same city with the host patched to ca.indeed.com in memory, (c) the profile's
"Canada" + remote search. Card locations are logged to show what the include rule saw. Challenge wait 60 s, scratch browser profile and scratch DB
(see ported_probe_lib). A security check or sign-in wall is the finding: stop.

Usage: python spikes/indeed_probe.py
Writes spikes/results/indeed_probe.json.
"""
import ported_probe_lib as lib
from elastic_match.sources import indeed

NAME = "indeed"
PHRASES = ["software developer"]
SEARCH = {"location": "Vancouver, BC"}

recon = {"robots": lib.robots("https://ca.indeed.com", ["/jobs", "/viewjob", "/cmp/"])}
nav: list = []
lib.patch_browser(NAME, nav)
prof = lib.narrowed_profile(NAME, PHRASES, SEARCH, max_results=10, recency="week")
card_locs: list = []
_extract = indeed.extract_cards
def extract_cards(html):
    cards = _extract(html)
    card_locs.extend(c["location"][:50] for c in cards)
    return cards
indeed.extract_cards = extract_cards
_build = indeed.build_search_url
passes = {}

def one(label, search, host=None):
    card_locs.clear()
    indeed.build_search_url = (lambda t, f, st: _build(t, f, st).replace("www.indeed.com", host)) if host else _build
    prof = lib.narrowed_profile(NAME, PHRASES, search, max_results=10, recency="week")
    url = indeed.build_search_url(PHRASES[0], indeed.br.searches(prof, NAME, None)[0][1], 0)
    conn = lib.scratch_db(f"{NAME}_{label}")
    res = lib.run_fetch(indeed, prof, conn=conn)
    passes[label] = {"search_url": url, "fetch": res, "card_locations": list(card_locs), "measured": lib.measure(conn)}
    print(label, res)
    return res

for label, search, host in [("city_www", SEARCH, None), ("city_ca", SEARCH, "ca.indeed.com"),
                            ("canada_remote", {"location": "Canada", "work_types": ["remote"]}, None)]:
    if one(label, search, host)["status"] == "blocked":
        break
lib.write(NAME, {"recon": recon, "passes": passes, "navigations": nav,
                 "fetch": {k: v["fetch"]["status"] for k, v in passes.items()},
                 "measured": passes.get("city_ca", {}).get("measured", {})})
