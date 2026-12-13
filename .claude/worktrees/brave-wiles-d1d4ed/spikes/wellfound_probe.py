"""Spike: how much does Wellfound's public (no-login) role/location pages expose for the target?

Fetches a handful of public SEO pages (allowed by robots.txt), reads the embedded
Apollo state (__NEXT_DATA__), and summarizes the job listings: location, remote scope,
years asked, comp, age, and whether the post came from an ATS.

Usage: python -I spikes/wellfound_probe.py
Writes spikes/results/wellfound_probe.json.
"""
import json
import re
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import requests

HERE = Path(__file__).parent
UA = {"User-Agent": "Mozilla/5.0 (compatible; elastic-match-probe/0.1)"}
ROLES = [
    "software-engineer", "full-stack-engineer", "backend-engineer", "frontend-engineer",
    "android-developer", "mobile-developer", "data-engineer", "machine-learning-engineer",
    "devops-engineer", "qa-engineer",
]
PAGES = [f"role/l/{r}/vancouver" for r in ROLES] + ["role/r/software-engineer", "location/vancouver"]
MAX_PAGES = 5  # ?page=N; past the last page the site wraps back to page 1
DELAY = 4  # seconds between requests; this is a probe, not a crawl


def fetch(path):
    r = requests.get(f"https://wellfound.com/{path}", headers=UA, timeout=30)
    if r.status_code != 200:
        return r.status_code, None
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', r.text, re.S)
    if not m:
        return r.status_code, None
    state = json.loads(m.group(1))["props"]["pageProps"].get("apolloState", {})
    return r.status_code, state.get("data", state)


def jobs_of(data):
    startup_of = {}
    for v in data.values():
        if isinstance(v, dict) and v.get("__typename") == "StartupResult":
            for ref in v.get("highlightedJobListings", []):
                startup_of[ref["__ref"].split(":")[1]] = v.get("name")
    now = datetime.now(timezone.utc).timestamp()
    out = []
    for v in data.values():
        if not (isinstance(v, dict) and v.get("__typename") == "JobListingSearchResult"):
            continue
        rc = v.get("remoteConfig") or {}
        if "__ref" in rc:
            rc = data.get(rc["__ref"], {})
        out.append({
            "id": v["id"],
            "company": startup_of.get(v["id"]),
            "title": v.get("title"),
            "locations": v.get("locationNames"),
            "remote_kind": rc.get("kind"),
            "remote_ok": v.get("acceptedRemoteLocationNames"),
            "years_min": v.get("yearsExperienceMin"),
            "comp": v.get("compensation"),
            "age_days": round((now - v["liveStartAt"]) / 86400, 1) if v.get("liveStartAt") else None,
            "ats_source": v.get("atsSource"),
            "auto_posted": v.get("autoPosted"),
            "desc_chars": len(v.get("description") or ""),
        })
    return out


def main():
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    results, jobs = {}, {}
    blocked = False
    for path in PAGES:
        seen_here, n_pages = set(), 0
        for page in range(1, MAX_PAGES + 1):
            time.sleep(DELAY)
            status, data = fetch(path if page == 1 else f"{path}?page={page}")
            if status in (403, 429):
                print(f"{path} page {page}: HTTP {status}, stopping so we don't push past bot protection")
                blocked = True
                break
            page_jobs = jobs_of(data) if data else []
            ids = {j["id"] for j in page_jobs}
            if not ids or ids <= seen_here:  # empty, 404, or wrapped around to page 1
                break
            n_pages += 1
            seen_here |= ids
            for j in page_jobs:
                j.setdefault("found_on", path)
                jobs.setdefault(j["id"], j)
            if len(ids) < 20:  # short page = last page
                break
        results[path] = {"status": status, "pages": n_pages, "n_jobs": len(seen_here)}
        print(f"{path:45} HTTP {status}  pages={n_pages} jobs={len(seen_here)}")
        if blocked:
            break

    allj = list(jobs.values())
    print(f"\nunique jobs: {len(allj)}  companies: {len({j['company'] for j in allj})}")
    print("remote kind:", Counter(j["remote_kind"] for j in allj).most_common())
    print("years_min:", Counter(j["years_min"] for j in allj).most_common())
    print("with ATS source:", Counter(j["ats_source"] for j in allj).most_common())
    ages = sorted(j["age_days"] for j in allj if j["age_days"] is not None)
    if ages:
        print(f"age days: median {ages[len(ages)//2]}, max {ages[-1]}, <=30d {sum(a <= 30 for a in ages)}")
    print("with comp:", sum(bool(j["comp"]) for j in allj))
    print("\nfit candidates (years_min <= 4 or unstated):")
    for j in sorted(allj, key=lambda j: (j["years_min"] is None, j["years_min"] or 0)):
        if j["years_min"] is None or j["years_min"] <= 4:
            print(f"  {j['years_min']!s:>4}y  {j['company']} | {j['title']} | {','.join(j['locations'] or [])} "
                  f"| {j['remote_kind']} | {j['comp']} | {j['age_days']}d")

    out = HERE / "results" / "wellfound_probe.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps({"pages": results, "jobs": allj}, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
