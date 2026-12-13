"""Spike: probe YC company job stories (HN "Company (YC W21) Is Hiring") through the ported fetcher.

Access method: the official HN Algolia API, search_by_date?tags=job (30 a page, newest first,
numericFilters=created_at_i>cutoff), then for each story whose role passes the profile, its job page
(usually ycombinator.com/companies/{c}/jobs/{id}-{slug}) as plain HTML for the text and location.
Recon: robots.txt on ycombinator.com, and how the job stories split by URL host and age.
The fetcher runs against a scratch DB: 0.2 s between Algolia calls, 3 s between job pages.

Usage: python spikes/ycombinator_probe.py
Writes spikes/results/ycombinator_probe.json.
"""
import collections
import time
from urllib.parse import urlsplit

import ported_probe_lib as lib
from elastic_match.sources import ycombinator

NAME = "ycombinator"
API = ("hn.algolia.com",)

recon = {"robots": lib.robots("https://www.ycombinator.com", ["/companies/acme/jobs/abc-software-engineer", "/jobs"])}
http = lib.CountingSession(delay=3, api_hosts=API)

# The month of job stories: hosts, title shapes, and how many pass the role rule (no job pages fetched).
prof = lib.load(lib.PROFILE)
cutoff = ycombinator.recency_cutoff_ts("month")
hits = []
for page in range(3):
    d = http.get(ycombinator.ALGOLIA, params={"tags": "job", "hitsPerPage": 30, "page": page,
                                              "numericFilters": f"created_at_i>{cutoff}"}, headers=lib.UA, timeout=30).json()
    hits += d["hits"]
    if page + 1 >= d.get("nbPages", 0):
        break
recon["algolia_month"] = {"nbHits": d.get("nbHits"), "read": len(hits)}
hosts = collections.Counter((urlsplit(h.get("url") or "").hostname or "(no url)").removeprefix("www.") for h in hits)
recon["job_story_hosts"] = dict(hosts.most_common(8))
titles = [ycombinator.title_from_yc_url(h.get("url") or "") or ycombinator.parse_hn_title(h.get("title") or "")["title"]
          for h in hits]
recon["role_pass_month"] = sum(bool(prof.match_title(t)) for t in titles)
recon["role_from_url_slug"] = sum(bool(ycombinator.title_from_yc_url(h.get("url") or "")) for h in hits)
if hits:
    ts = sorted(h["created_at_i"] for h in hits)
    recon["stories_per_week"] = round(len(ts) / max((time.time() - ts[0]) / 604800, 1), 1)
recon["role_pass_titles"] = [t[:70] for t in titles if prof.match_title(t)][:12]

# The fetcher itself over the last month.
conn = lib.scratch_db(NAME)
p = lib.narrowed_profile(NAME, recency="month")
res = lib.run_fetch(ycombinator, p, conn=conn, session=http)
lib.write(NAME, {"recon": recon, "fetch": res, "requests": http.summary(), "measured": lib.measure(conn)})
