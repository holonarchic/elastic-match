"""Spike: probe YC company job stories (HN "Company (YC W21) Is Hiring") through the ported fetcher.

Access method: the official HN Algolia API, search_by_date?tags=job (30 a page, newest first,
numericFilters=created_at_i>cutoff), then for each story whose role passes the profile, its job page
(usually ycombinator.com/companies/{c}/jobs/{id}-{slug}) as plain HTML for the text and location.
Recon: robots.txt on ycombinator.com, and how the job stories split by URL host and age; which apply URLs
name an ATS board (board_of) and whether the registry (read-only) already has it.
The fetcher runs against a scratch DB: 0.2 s between Algolia calls, 3 s between job pages. Its include
calls are recorded ("filter_saw": title, scope, reason, page-text length) so every drop can be checked.
Posts on a fetched ATS go to the board registry (decision 7); here that is the scratch DB's boards table.

Usage: python spikes/ycombinator_probe.py
Writes spikes/results/ycombinator_probe.json.
"""
import collections
import sqlite3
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
hits, seen, pages_read = [], set(), 0
for page in range(ycombinator.MAX_PAGES):   # same stop rule as the fetcher: a page with no new objectID
    d = http.get(ycombinator.ALGOLIA, params={"tags": "job", "hitsPerPage": ycombinator.PAGE_SIZE, "page": page,
                                              "numericFilters": f"created_at_i>{cutoff}"}, headers=lib.UA, timeout=30).json()
    pages_read += 1
    fresh = [h for h in d["hits"] if h["objectID"] not in seen]
    if not fresh:
        break
    seen.update(h["objectID"] for h in fresh)
    hits += fresh
recon["algolia_month"] = {"nbHits": d.get("nbHits"), "nbPages": d.get("nbPages"), "read": len(hits),
                          "pages_requested": pages_read}
hosts = collections.Counter((urlsplit(h.get("url") or "").hostname or "(no url)").removeprefix("www.") for h in hits)
recon["job_story_hosts"] = dict(hosts.most_common(8))
titles = [ycombinator.title_from_yc_url(h.get("url") or "") or ycombinator.parse_hn_title(h.get("title") or "")["title"]
          for h in hits]
recon["role_pass_month_raw_title"] = sum(bool(prof.match_title(t)) for t in titles)
recon["role_pass_month"] = sum(bool(prof.match_title(ycombinator.match_text(t))) for t in titles)
recon["role_from_url_slug"] = sum(bool(ycombinator.title_from_yc_url(h.get("url") or "")) for h in hits)
if hits:
    ts = sorted(h["created_at_i"] for h in hits)
    recon["stories_per_week"] = round(len(ts) / max((time.time() - ts[0]) / 604800, 1), 1)
    ages = sorted((time.time() - x) / 86400 for x in ts)
    recon["story_age_days"] = {"median": round(ages[len(ages) // 2], 1), "max": round(ages[-1], 1)}
recon["role_pass_titles"] = [t[:70] for t in titles if prof.match_title(ycombinator.match_text(t))][:12]
recon["role_fail_titles"] = [t[:70] for t in titles if not prof.match_title(ycombinator.match_text(t))][:12]

# Discovery value: ATS boards named by the apply URLs, and whether the registry already has them.
boards = collections.Counter()
tokens = set()
for h in hits:
    kind, token = lib.board_of(h["url"]) if h.get("url") else ("no url", None)
    boards[kind if token else f"{kind} (no board token)"] += 1
    if token:
        tokens.add((kind, token))
recon["apply_url_boards"] = dict(boards)
reg = next((x for x in lib.REGISTRY_DBS if x.exists()), None)
if reg is not None:
    c = sqlite3.connect(f"file:{reg.as_posix()}?mode=ro", uri=True)
    have = {(a, k) for a, k in c.execute("SELECT ats, board_key FROM boards")}
    c.close()
    recon["ats_boards"] = {"registry": reg.name, "found": len(tokens), "already_in_registry": len(tokens & have),
                           "new": sorted(f"{a}:{k}" for a, k in tokens - have)}
else:
    recon["ats_boards"] = {"found": len(tokens), "registry": None, "note": "no registry DB found; overlap unmeasured"}

# The fetcher itself over the last month.
conn = lib.scratch_db(NAME)
p = lib.narrowed_profile(NAME, recency="month")
filter_saw = []
real_include = p.include


def include(title, text):   # record what the location rule read for each post that passed the role rule
    m = real_include(title, text)
    filter_saw.append({"title": title[:70], "text_chars": len(text or ""), "scope": m.scope, "reason": m.reason,
                       "read_only_title": text == title or len(text or "") < 500})
    return m


p.include = include
res = lib.run_fetch(ycombinator, p, conn=conn, session=http)
# Decision 7 routing writes boards to the scratch DB only (lib.scratch_db), never data/.
routed = [{"id": r["id"], "company": r["company"], "discovered_from": r["discovered_from"]}
          for r in conn.execute("SELECT id, company, discovered_from FROM boards")]
lib.write(NAME, {"recon": recon, "fetch": res, "filter_saw": filter_saw, "routed_boards_scratch_db": routed,
                 "requests": http.summary(), "measured": lib.measure(conn)})
