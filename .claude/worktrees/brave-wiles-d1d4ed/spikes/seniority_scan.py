"""Spike: how many posts sit in the 2-4 years band, in the target geography?

Re-fetches the boards found by ats_probe.py (with full descriptions), keeps
software-ish titles in Canada, extracts the years of experience asked for, and buckets them.

Usage: python spikes/seniority_scan.py   (needs results/ats_probe.json)
Writes spikes/results/seniority_scan.json.
"""
import html
import json
import re
import time
from collections import Counter
from pathlib import Path

import requests

HERE = Path(__file__).parent
UA = {"User-Agent": "elastic-match-seniority-scan/0.1"}

ROLE = re.compile(
    r"software|developer|\bengineer|android|ios\b|mobile|data engineer|machine learning|\bml\b|\bai\b|full.?stack|back.?end|front.?end|platform|qa\b|quality",
    re.I,
)
VAN = re.compile(r"vancouver|burnaby|richmond|surrey|british columbia|\bbc\b", re.I)
CANADA = re.compile(r"canada|\bcan\b|toronto|ontario|calgary|alberta|montreal|ottawa|quebec|nova scotia|brunswick|waterloo", re.I)
US_ONLY_REMOTE = re.compile(r"remote\s*[-–(]\s*(us|united states)\b(?!.*canada)", re.I)
REMOTE = re.compile(r"remote", re.I)

# "3+ years", "3-5 years", "3 to 5 years", "minimum of 3 years", "at least 3 years"
YEARS = re.compile(
    r"(?:(?:minimum|at least)\s+(?:of\s+)?)?(\d{1,2})\s*\+?\s*(?:(?:-|–|to)\s*(\d{1,2})\s*\+?\s*)?years?",
    re.I,
)
EXP_CTX = re.compile(r"experience|professional|industry|working|building|developing|engineering", re.I)
WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "ten": 10}
WORD_YEARS = re.compile(r"\b(" + "|".join(WORDS) + r")\s*\+?\s*(?:\(\d+\)\s*)?years?", re.I)

TITLE_SENIOR = re.compile(r"\b(senior|sr\.?|staff|principal|lead|architect|head of|director|manager|iii|iv)\b", re.I)
TITLE_JUNIOR = re.compile(r"\b(junior|jr\.?|associate|new grad|graduate|intern|co-?op|entry|\bi\b)\b", re.I)


def strip(h):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.unescape(html.unescape(h or ""))))


def fetch(ats, slug):
    if ats == "greenhouse":
        r = requests.get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true", headers=UA, timeout=30)
        return [(j["title"], (j.get("location") or {}).get("name", ""), strip(j.get("content")), j["absolute_url"])
                for j in r.json()["jobs"]]
    if ats == "lever":
        r = requests.get(f"https://api.lever.co/v0/postings/{slug}?mode=json", headers=UA, timeout=30)
        out = []
        for j in r.json():
            cat = j.get("categories") or {}
            loc = " / ".join(filter(None, cat.get("allLocations") or [cat.get("location", "")]))
            if j.get("workplaceType") == "remote":
                loc += " remote"
            body = j.get("descriptionPlain", "") + " " + " ".join(strip(l.get("content")) for l in j.get("lists", []))
            out.append((j["text"], loc, body, j["hostedUrl"]))
        return out
    if ats == "ashby":
        r = requests.get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}", headers=UA, timeout=30)
        out = []
        for j in r.json()["jobs"]:
            loc = j.get("location", "") + " " + " ".join(s.get("location", "") for s in j.get("secondaryLocations", []))
            if j.get("isRemote"):
                loc += " remote"
            out.append((j["title"], loc, j.get("descriptionPlain") or strip(j.get("descriptionHtml")), j["jobUrl"]))
        return out
    raise ValueError(ats)


def geo_bucket(loc):
    if VAN.search(loc):
        return "vancouver"
    if CANADA.search(loc):
        return "canada-remote" if REMOTE.search(loc) else "canada-other-city"
    return None


def min_years(text):
    """Smallest 'N years' figure that appears in an experience context (0.5-15)."""
    found = []
    for m in YEARS.finditer(text):
        ctx = text[m.end(): m.end() + 60]
        if EXP_CTX.search(ctx):
            n = int(m.group(1))
            if 1 <= n <= 15:
                found.append(n)
    for m in WORD_YEARS.finditer(text):
        if EXP_CTX.search(text[m.end(): m.end() + 60]):
            found.append(WORDS[m.group(1).lower()])
    return min(found) if found else None


def band(title, yrs):
    if yrs is not None:
        if yrs <= 1:
            return "0-1 yrs"
        if yrs <= 4:
            return "2-4 yrs"
        if yrs <= 7:
            return "5-7 yrs"
        return "8+ yrs"
    if TITLE_SENIOR.search(title):
        return "no yrs: senior title"
    if TITLE_JUNIOR.search(title):
        return "no yrs: junior title"
    return "no yrs: plain title"


def main():
    boards = [b for b in json.loads((HERE / "results" / "ats_probe.json").read_text()) if b.get("total")]
    rows = []
    for b in boards:
        try:
            jobs = fetch(b["ats"], b["slug"])
        except (requests.RequestException, ValueError, KeyError) as e:
            print(f"{b['company']}: fetch failed ({e})")
            continue
        time.sleep(0.3)
        for title, loc, body, url in jobs:
            if US_ONLY_REMOTE.search(loc) and not CANADA.search(loc):
                continue
            g = geo_bucket(loc)
            if not g or not ROLE.search(title):
                continue
            y = min_years(body)
            rows.append({"company": b["company"], "title": title, "loc": loc.strip(), "geo": g,
                         "min_years": y, "band": band(title, y), "url": url})

    (HERE / "results" / "seniority_scan.json").write_text(json.dumps(rows, indent=2), encoding="utf-8")

    print(f"\nTech-titled posts in Canada: {len(rows)}\n")
    geos = ["vancouver", "canada-remote", "canada-other-city"]
    bands = ["0-1 yrs", "2-4 yrs", "5-7 yrs", "8+ yrs", "no yrs: junior title", "no yrs: plain title", "no yrs: senior title"]
    c = Counter((r["band"], r["geo"]) for r in rows)
    print(f"{'band':24}" + "".join(f"{g:>20}" for g in geos) + f"{'total':>8}")
    for bd in bands:
        print(f"{bd:24}" + "".join(f"{c[(bd, g)]:>20}" for g in geos) + f"{sum(c[(bd, g)] for g in geos):>8}")

    print("\n2-4 yrs posts, Vancouver + Canada-remote:")
    for r in rows:
        if r["band"] == "2-4 yrs" and r["geo"] != "canada-other-city":
            print(f"  [{r['min_years']}+] {r['company']}: {r['title']}  ({r['geo']})")
    print("\nNo stated years, non-senior title, Vancouver + Canada-remote:")
    for r in rows:
        if r["band"] in ("no yrs: plain title", "no yrs: junior title") and r["geo"] != "canada-other-city":
            print(f"  {r['company']}: {r['title']}  ({r['geo']})")


if __name__ == "__main__":
    main()
