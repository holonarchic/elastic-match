"""Probe: custom employer career pages for the careers-page watcher (skill: source-careers).

One robots.txt check plus ONE page GET per employer, through the watcher's own polite HTTP helper
(elastic_match.sources.careers._Http: generic UA, robots.txt honoured, fail closed on 403/429/challenge).
Each page is classified the way the watcher would handle it:
    jsonld  schema.org JobPosting JSON-LD on the page
    embed   a recognised ATS board (registry.board_of) embedded or linked
    links   job-looking links for the link-diff fallback
    none    nothing found in the server HTML (client-rendered: needs a browser or its hidden ATS)
    blocked 403/429/challenge, or robots.txt disallows the page

For a page classed `links`, ONE job page is fetched too, to see whether job pages carry JSON-LD.

Usage: python spikes/careers_probe.py [COMPANY ...]   (default: every page; results merge by company)
Output: spikes/results/careers_probe.json (counts and a few link paths only; no page text)
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from urllib.parse import urlsplit

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from elastic_match.sources import careers  # noqa: E402

sys.stdout.reconfigure(encoding="utf-8")
OUT = Path(__file__).resolve().parent / "results" / "careers_probe.json"

PAGES = [  # Vancouver employers on custom career sites (spikes/sources.md); the public listing page of each
    ("Microsoft", "https://jobs.careers.microsoft.com/global/en/search"),
    ("Electronic Arts", "https://jobs.ea.com/en_US/careers/Home"),
    ("Clio", "https://www.clio.com/about/careers/"),
    ("Shopify", "https://www.shopify.com/careers"),
    ("Epic Games", "https://www.epicgames.com/site/en-US/careers/jobs"),
    ("Dapper Labs", "https://www.dapperlabs.com/careers"),
    ("Indochino", "https://www.indochino.com/careers"),
    ("Kardium", "https://www.kardium.com/careers"),
    # batch 2 (2026-12-09): more Vancouver employers whose boards the registry doesn't hold
    ("SAP", "https://jobs.sap.com/search/?locationsearch=Vancouver"),
    ("TELUS", "https://careers.telus.com/search/?locationsearch=Vancouver"),
    ("Amazon", "https://www.amazon.jobs/en/locations/vancouver-area-canada"),
    ("lululemon", "https://careers.lululemon.com/en_US/jobs"),
    ("Relic Entertainment", "https://www.relic.com/careers"),
    ("East Side Games", "https://www.eastsidegames.com/careers"),
]


def probe(http, company, url, fetched):
    row = {"company": company, "url": url}
    try:
        r = http.get(url)
    except careers._HostBlocked as e:
        return row | {"verdict": "blocked", "reason": http.blocked.get(str(e))}
    except careers._Disallowed:
        return row | {"verdict": "blocked", "reason": "robots.txt disallows"}
    except careers._Missing:
        return row | {"verdict": "missing"}
    except requests.RequestException as e:
        return row | {"verdict": "error", "reason": type(e).__name__}
    final = r.url or url
    a = careers.analyse(r.text, final, fetched)
    redirect = careers.ats_board(final) if urlsplit(final).netloc != urlsplit(url).netloc else None
    boards = sorted(set(a["boards"]) | ({redirect} if redirect else set()))
    verdict = "jsonld" if a["jobs"] else "embed" if boards and not a["links"] else "links" if a["links"] else \
        "embed" if boards else "none"
    return row | {"verdict": verdict, "status": r.status_code, "final_url": final, "bytes": len(r.text),
                  "title": a["title"][:80], "jsonld_jobs": len(a["jobs"]), "ats_boards": [f"{x}:{y}" for x, y in boards],
                  "routed_to_fetched_ats": [f"{x}:{y}" for x, y in boards if x in fetched],
                  "job_links": len(a["links"]), "sample_links": [urlsplit(u).path for u in list(a["links"])[:4]],
                  "text_chars": len(a["text"])} | (detail(http, next(iter(a["links"])), fetched) if a["links"] else {})


def detail(http, url, fetched):
    try:
        r = http.get(url)
    except (careers._HostBlocked, careers._Disallowed, careers._Missing, requests.RequestException) as e:
        return {"detail": {"path": urlsplit(url).path, "error": type(e).__name__}}
    a = careers.analyse(r.text, url, fetched)
    j = a["jobs"][0] if a["jobs"] else {}
    fields = sorted(k for k in j if not k.startswith("@"))
    return {"detail": {"path": urlsplit(url).path, "status": r.status_code, "jsonld_jobposting": bool(j),
                       "jsonld_fields": fields, "text_chars": len(a["text"])}}


def main():
    http = careers._Http(requests.Session())
    fetched = careers.fetched_ats()
    only = set(sys.argv[1:])
    old = {r["company"]: r for r in json.loads(OUT.read_text(encoding="utf-8"))["pages"]} if OUT.exists() and only else {}
    new = [probe(http, c, u, fetched) for c, u in PAGES if not only or c in only]
    for r in new:
        old[r["company"]] = r
    rows = [old[c] for c, _ in PAGES if c in old]
    summary = {}
    for r in rows:
        summary[r["verdict"]] = summary.get(r["verdict"], 0) + 1
    out = {"requests_last_run": http.requests, "delay_s": careers.DELAY, "fetched_ats": sorted(fetched),
           "summary": summary, "pages": rows}
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")
    for r in new:
        print(f"{r['company']:16} {r['verdict']:8} jsonld={r.get('jsonld_jobs', '-')} links={r.get('job_links', '-')} "
              f"boards={r.get('ats_boards', r.get('reason', ''))}")
    print(json.dumps({"requests": http.requests, "summary": summary}))


if __name__ == "__main__":
    main()
