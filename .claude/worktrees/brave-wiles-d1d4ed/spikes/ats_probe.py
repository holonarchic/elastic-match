"""Spike: which candidate employers expose jobs on a public ATS board API?

Probes Greenhouse, Lever and Ashby with guessed board slugs, then reports
total jobs, jobs in the target geography, and target-role jobs in that geography.

Usage: python -I spikes/ats_probe.py [companies.txt]   (one "Name: slug1,slug2" per line)
Writes spikes/results/ats_probe.json.
"""
import json
import re
import sys
import time
from pathlib import Path

import requests

HERE = Path(__file__).parent
UA = {"User-Agent": "elastic-match-ats-probe/0.1"}

GEO = re.compile(r"vancouver|burnaby|richmond|surrey|british columbia|\bbc\b|canada|remote", re.I)
ROLE = re.compile(
    r"software|developer|engineer|android|mobile|data|machine learning|\bml\b|\bai\b|full.?stack|back.?end|platform",
    re.I,
)


def greenhouse(slug):
    r = requests.get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs", headers=UA, timeout=15)
    if r.status_code != 200:
        return None
    return [(j["title"], (j.get("location") or {}).get("name", "")) for j in r.json().get("jobs", [])]


def lever(slug):
    r = requests.get(f"https://api.lever.co/v0/postings/{slug}?mode=json", headers=UA, timeout=15)
    if r.status_code != 200 or not isinstance(r.json(), list):
        return None
    out = []
    for j in r.json():
        cat = j.get("categories") or {}
        locs = cat.get("allLocations") or [cat.get("location", "")]
        out.append((j["text"], " / ".join(filter(None, locs)) + (" remote" if j.get("workplaceType") == "remote" else "")))
    return out


def ashby(slug):
    r = requests.get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}", headers=UA, timeout=15)
    if r.status_code != 200:
        return None
    out = []
    for j in r.json().get("jobs", []):
        loc = j.get("location", "") + " " + " ".join(s.get("location", "") for s in j.get("secondaryLocations", []))
        out.append((j["title"], loc + (" remote" if j.get("isRemote") else "")))
    return out


PROVIDERS = {"greenhouse": greenhouse, "lever": lever, "ashby": ashby}


def load_companies(path):
    companies = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        name, slugs = line.split(":", 1)
        companies.append((name.strip(), [s.strip() for s in slugs.split(",") if s.strip()]))
    return companies


def main():
    companies = load_companies(sys.argv[1] if len(sys.argv) > 1 else HERE / "companies.txt")
    results = []
    for name, slugs in companies:
        hit = None
        for prov, fn in PROVIDERS.items():
            for slug in slugs:
                try:
                    jobs = fn(slug)
                except (requests.RequestException, ValueError):
                    jobs = None
                time.sleep(0.2)
                if jobs is not None:
                    hit = (prov, slug, jobs)
                    break
            if hit:
                break
        if not hit:
            results.append({"company": name, "ats": None})
            print(f"{name:28} --  not found on GH/Lever/Ashby")
            continue
        prov, slug, jobs = hit
        geo = [j for j in jobs if GEO.search(j[1])]
        fit = [j for j in geo if ROLE.search(j[0])]
        results.append({
            "company": name, "ats": prov, "slug": slug,
            "total": len(jobs), "geo": len(geo), "fit": len(fit),
            "fit_examples": [f"{t} [{l.strip()}]" for t, l in fit[:5]],
        })
        print(f"{name:28} {prov:10} {slug:22} total={len(jobs):4} geo={len(geo):3} fit={len(fit):3}")

    out = HERE / "results" / "ats_probe.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(f"\nwrote {out}")


if __name__ == "__main__":
    main()
