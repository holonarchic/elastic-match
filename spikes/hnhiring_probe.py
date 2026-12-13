"""Spike: probe hnhiring.com (HN "Who is hiring?" month pages) through the ported fetcher.

Access method: plain HTTP. The homepage's first /month-yyyy link names the month it shows; that one
server-rendered page holds every post (ul.jobs li.job). Recon compares that month with the newest
"Ask HN: Who is hiring?" thread on the HN Algolia API (the 2026-11 probe saw hnhiring.com lagging).
Then elastic_match.sources.hnhiring.fetch runs against a scratch DB (3 s between requests).

A 403/429 on the homepage is a finding, not a crash: the probe records what the block page holds (status,
server, title, whether month links or ul.jobs are present), still reads the HN thread from Algolia, and skips
the fetcher run rather than sending hnhiring.com another request. The 2026-12-13 run met BunnyCDN's
"Bunny Shield" JS challenge (HTTP 403) on every path, robots.txt included.

Usage: python spikes/hnhiring_probe.py
Writes spikes/results/hnhiring_probe.json.
"""
import re

import ported_probe_lib as lib
from elastic_match.sources import _browser as br
from elastic_match.sources import hnhiring

NAME = "hnhiring"


class ProbeSession(lib.CountingSession):
    """CountingSession that can hand back one blocked response (to record what the block page holds)
    instead of stopping; stop_on_block goes straight back on afterwards."""
    stop_on_block = True

    def send(self, request, **kw):
        self._resp = super().send(request, **kw)
        return self._resp

    def request(self, method, url, *a, **kw):
        try:
            return super().request(method, url, *a, **kw)
        except lib.Stop:
            if self.stop_on_block:
                raise
            return self._resp


recon = {"robots": lib.robots("https://hnhiring.com", ["/", "/december-2026", "/november-2026"])}
http = ProbeSession(delay=3, api_hosts=("hn.algolia.com",))

# Which month does hnhiring.com show, and how many posts are on it?
http.stop_on_block = False   # see the homepage even when blocked; nothing else goes to a blocked host
home = http.get(hnhiring.BASE_URL, headers=lib.UA, timeout=30)
http.stop_on_block = True
blocked = home.status_code in (403, 429)
months = [a["href"].strip("/") for a in br.soup(home.text).select("a[href]") if re.match(r"^/[a-z]+-\d{4}$", a["href"])]
recon["homepage"] = {"status": home.status_code, "server": home.headers.get("server"), "bytes": len(home.content),
                     "title": (br.soup(home.text).title.get_text(strip=True) if br.soup(home.text).title else None),
                     "bunny_shield": "bunny-shield" in home.text, "month_links": len(months),
                     "has_ul_jobs": br.soup(home.text).select_one("ul.jobs") is not None}
recon["site_months_linked"] = months[:6]
recon["site_current_month"] = hnhiring.month_slug(home.text)

# Newest "Who is hiring?" thread on HN.
hits = http.get("https://hn.algolia.com/api/v1/search_by_date",
                params={"tags": "story,author_whoishiring", "hitsPerPage": 10}, headers=lib.UA, timeout=30).json()["hits"]
threads = [h for h in hits if h["title"].startswith("Ask HN: Who is hiring?")]
if threads:
    t = threads[0]
    recon["hn_latest_thread"] = {"title": t["title"], "created_at": t["created_at"][:10],
                                 "num_comments": t.get("num_comments")}

if recon["site_current_month"] and not blocked:
    page = http.get(f"{hnhiring.BASE_URL}/{recon['site_current_month']}", headers=lib.UA, timeout=30)
    posts = hnhiring.parse_postings(page.text, page.url)
    s = br.soup(page.text)
    recon["month_page"] = {"status": page.status_code, "kb": len(page.content) // 1024,
                           "li_job": len(s.select("ul.jobs li.job")), "li_job_hidden": len(s.select("ul.jobs li.job.hidden")),
                           "parsed_posts": len(posts),
                           "posted_at_range": [min((p["posted_at"] for p in posts), default=None),
                                               max((p["posted_at"] for p in posts), default=None)],
                           "with_resolved_domain": sum(bool(p["resolved_domain"]) for p in posts),
                           "with_location": sum(bool(p["location"]) for p in posts)}
    # how the include rule cuts the whole month (no network)
    prof = lib.load(lib.PROFILE)
    kept = [p for p in posts if prof.include(p["title"], p["location_text"]).keep]
    role_ok = [p for p in posts if prof.match_title(p["title"])]
    recon["month_page"]["role_pass"] = len(role_ok)
    recon["month_page"]["include_pass"] = len(kept)
    # titles hnhiring couldn't split ("Company | Role | Location" missing)
    recon["month_page"]["no_pipe_first_line"] = sum("|" not in p["raw_text"].split("\n")[0] for p in posts)

# The fetcher itself, full month (since=None), into a scratch DB; skipped when the homepage was blocked.
conn = lib.scratch_db(NAME)
if blocked:
    res = {"status": "blocked", "error": f"HTTP {home.status_code} on the homepage (recon); fetcher not run",
           "skipped": True}
else:
    res = lib.run_fetch(hnhiring, lib.load(lib.PROFILE), conn=conn, session=http)
lib.write(NAME, {"recon": recon, "fetch": res, "requests": http.summary(), "measured": lib.measure(conn)})
