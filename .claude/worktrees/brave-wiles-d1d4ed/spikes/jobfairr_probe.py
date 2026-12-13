"""Spike: verify the JobFairr (jobfairr.com) access method with plain HTTP.

JobFairr is a Rails directory of Canadian tech companies. The gzipped sitemap lists
every company page (/:company) and job page (/:company/:job) with lastmod. Company
pages are server-rendered and link each job to the employer's own apply URL (ATS).

Usage: python spikes/jobfairr_probe.py
Writes spikes/results/jobfairr_probe.json.
"""
import collections, gzip, json, random, re, sys, time
from pathlib import Path
import requests

sys.path.insert(0, str(Path(__file__).parent))
from distill_repo import board_of  # same apply-URL parser as the registry

sys.stdout.reconfigure(encoding="utf-8")
HERE = Path(__file__).parent
BASE = "https://www.jobfairr.com"
UA = {"User-Agent": "Mozilla/5.0 (compatible; elastic-match-probe/0.1)"}
DELAY = 3
SAMPLE = 20

xml = gzip.decompress(requests.get(f"{BASE}/sitemap.xml.gz", headers=UA, timeout=60).content).decode()
urls = re.findall(r"<loc>([^<]+)</loc>(?:\s*<lastmod>([^<]+)</lastmod>)?", xml)
companies, jobs = {}, collections.defaultdict(list)
for u, lm in urls:
    parts = u.replace(BASE, "").strip("/").split("/")
    if parts[0] in ("jobs", "companies", ""):
        continue
    if len(parts) == 1:
        companies[parts[0]] = lm
    elif len(parts) == 2:
        jobs[parts[0]].append((parts[1], lm))
print(f"sitemap: {len(companies)} companies, {sum(map(len, jobs.values()))} jobs")

random.seed(1)
sample = random.sample(sorted(c for c in companies if jobs.get(c)), SAMPLE)
ats = collections.Counter()
rows = []
for c in sample:
    time.sleep(DELAY)
    r = requests.get(f"{BASE}/{c}", headers=UA, timeout=30)
    if r.status_code in (403, 429):
        sys.exit(f"HTTP {r.status_code}: stopping (never push past bot protection)")
    links = set(re.findall(r'href="(https?://[^"]+)"', r.text))
    applies = [l for l in links if not re.search(r"jobfairr|linkedin|glassdoor|cdn-cgi", l)]
    boards = collections.Counter(board_of(l)[0] for l in applies)
    boards_found = sorted({f"{a}:{b}" for a, b in map(board_of, applies) if b})
    ats.update({k: 1 for k in boards})
    rows.append({"company": c, "sitemap_jobs": len(jobs[c]), "apply_links": len(applies), "boards": boards_found,
                 "ats": dict(boards)})
    print(f"{c:35} jobs={len(jobs[c]):3} apply_links={len(applies):3} {dict(boards)}")
print("companies per ATS in sample:", dict(ats.most_common()))
(HERE / "results").mkdir(exist_ok=True)
(HERE / "results" / "jobfairr_probe.json").write_text(json.dumps(
    {"n_companies": len(companies), "n_jobs": sum(map(len, jobs.values())), "sample": rows}, indent=1), encoding="utf-8")
print("wrote results/jobfairr_probe.json")
