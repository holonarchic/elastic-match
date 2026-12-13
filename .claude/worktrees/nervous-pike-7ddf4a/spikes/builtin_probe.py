"""Spike: verify the Built In (builtinvancouver.org) access method with plain HTTP.

List pages are server-rendered HTML: job cards carry data-job-id, and the page embeds
a schema.org ItemList. Detail pages embed a schema.org JobPosting (JSON-LD).
Filters are path segments (/jobs/{remote|hybrid|office}/{category}/{experience}) plus
query params (daysSinceUpdated, search, page).

Usage: python spikes/builtin_probe.py
Writes spikes/results/builtin_probe.json.
"""
import html, json, re, sys, time
from pathlib import Path
import requests

sys.stdout.reconfigure(encoding="utf-8")
HERE = Path(__file__).parent
BASE = "https://builtinvancouver.org"
UA = {"User-Agent": "Mozilla/5.0 (compatible; elastic-match-probe/0.1)"}
DELAY = 3
LISTS = [
    "/jobs/dev-engineering",
    "/jobs/hybrid/dev-engineering/junior/mid-level",
    "/jobs/remote/dev-engineering/junior/mid-level",
    "/jobs/dev-engineering?daysSinceUpdated=7",
]
MAX_PAGES = 60
LD = re.compile(r'<script type="application/ld(?:\+|&#x2B;)json">(.*?)</script>', re.S)


def get(path):
    time.sleep(DELAY)
    r = requests.get(BASE + path, headers=UA, timeout=30)
    if r.status_code in (403, 429):
        sys.exit(f"HTTP {r.status_code} on {path}: stopping (never push past bot protection)")
    return r


def walk(path):
    seen, pages = [], 0
    sep = "&" if "?" in path else "?"
    for p in range(1, MAX_PAGES + 1):
        r = get(path if p == 1 else f"{path}{sep}page={p}")
        ids = re.findall(r'data-job-id="(\d+)"', r.text)
        new = [i for i in ids if i not in seen]
        if not new:
            break
        seen += new
        pages += 1
    return pages, seen


def detail(job_id, alias):
    r = get(alias)
    for m in LD.findall(r.text):
        for x in json.loads(m).get("@graph", []):
            if x.get("@type") == "JobPosting":
                return {k: x.get(k) for k in ["title", "datePosted", "validThrough", "jobLocationType", "employmentType",
                                              "applicantLocationRequirements", "jobLocation", "baseSalary", "directApply"]} | {
                    "company": (x.get("hiringOrganization") or {}).get("name"),
                    "desc_len": len(html.unescape(x.get("description", "")))}
    return None


out = {}
for path in LISTS:
    pages, ids = walk(path)
    out[path] = {"pages": pages, "n": len(ids), "ids": ids}
    print(f"{path:55} pages={pages:3} jobs={len(ids)}")

r = get("/jobs/hybrid/dev-engineering/junior/mid-level")
aliases = dict(re.findall(r'data-alias="(/job/[^"]+/(\d+))"', r.text)[:0]) or {
    i: a for a, i in re.findall(r'data-alias="(/job/[^"]+/(\d+))"', r.text)}
samples = []
for jid, alias in list(aliases.items())[:5]:
    d = detail(jid, alias)
    samples.append(d)
    print(json.dumps(d, ensure_ascii=False)[:300])
out["detail_samples"] = samples
(HERE / "results").mkdir(exist_ok=True)
(HERE / "results" / "builtin_probe.json").write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")
print("wrote results/builtin_probe.json")
