"""Y Combinator company job posts on Hacker News, through the HN Algolia API (skill: source-yc-jobs).
Ported from careerindex core/jobs/adapters/ycombinator/index.ts (decision 23).

`search_by_date?tags=job` lists HN job stories ("Company (YC W21) Is Hiring"), newest first, 30 a page,
up to 3 pages, from the cutoff (`since`, or the profile's `recency`). The company comes from the HN title;
the role from the ycombinator.com job URL slug when there is one, else from the title. Posts whose role
passes the profile get their job page's text, which also stands in for the location: these posts carry
no location field, so the location rule is read against the page text (loose; the hard filter and the
ranker read the post again).
"""
from __future__ import annotations

import re
import time
from datetime import datetime, timezone

import requests

from elastic_match.sources import Blocked, SchemaChanged
from elastic_match.sources import _browser as br
from elastic_match.sources import _careerindex as ci

SOURCE = "ycombinator"
ACCESS = "code"
ALGOLIA = "https://hn.algolia.com/api/v1/search_by_date"
HN_ITEM = "https://news.ycombinator.com/item"
PAGE_SIZE = 30
MAX_PAGES = 3
DELAY = 0.5
TIMEOUT = 30
UA = {"User-Agent": "Mozilla/5.0 (compatible; elastic-match/0.1)"}
YC_JOB_RE = re.compile(r"ycombinator\.com/companies/[^/]+/jobs/[A-Za-z0-9]+-(.+)$")
RECENCY_S = {"day": 86400, "week": 604800, "month": 2592000}


def recency_cutoff_ts(recency: str, now: float | None = None) -> int:
    return int((now if now is not None else time.time()) - RECENCY_S[recency])


def parse_hn_title(raw: str) -> dict:
    """Company (and a role, rarely) from "Company (YC W21) Is Hiring", "Company Is Hiring: Role",
    "Company – Hiring Role"."""
    stripped = re.sub(r"\s*\([a-z0-9-]+\.[a-z]{2,}\)\s*$", "", raw, flags=re.I).strip()
    # careerindex required a character after "hiring", so a plain "Company (YC W21) Is Hiring" kept
    # "Is Hiring" in the company name; the role part is optional here.
    m = re.match(r"^(.+?)\s*[–—-]?\s*(?:is\s+)?hiring(?:[:\s–—-]\s*(.*))?$", stripped, re.I | re.S)
    if not m:
        company = re.sub(r"\s*\(YC\s+[WSFW]\d{2,4}\)", "", stripped, flags=re.I).strip()
        return {"company": company or stripped, "title": stripped}
    company = re.sub(r"\s*[–—-]+\s*$", "", m.group(1).strip()).strip()
    company = re.sub(r"\s*\(YC\s+[WSFW P]\d{2,4}\)", "", company, flags=re.I).strip()
    role = (m.group(2) or "").strip() or stripped
    return {"company": company or stripped, "title": role or stripped}


def title_from_yc_url(url: str) -> str | None:
    """".../jobs/rEWfZ6R-senior-forward-deployed-engineer" -> "Senior Forward Deployed Engineer"."""
    m = YC_JOB_RE.search(url or "")
    return " ".join(w[:1].upper() + w[1:] for w in m.group(1).split("-")) if m else None


def page_text(html: str) -> str | None:
    s = br.soup(html)
    for el in s(["script", "style", "nav", "header", "footer"]):
        el.decompose()
    root = s.find("main") or s.body or s
    text = re.sub(r"\s{2,}", " ", root.get_text()).strip()
    return text or None


def _job_text(http, url: str) -> str | None:
    try:
        r = http.get(url, headers=UA, timeout=TIMEOUT)
        return page_text(r.text) if r.ok else None
    except requests.RequestException:
        return None


def fetch(profile, since, *, conn, run_id, session_factory=requests.Session) -> dict:
    s = profile.sources().get(SOURCE, {})
    cap = s.get("max_results", PAGE_SIZE * MAX_PAGES)
    if s.get("recency"):
        cutoff = recency_cutoff_ts(s["recency"])
    elif since:
        t0 = datetime.fromisoformat(since.replace("Z", "+00:00"))
        cutoff = int((t0 if t0.tzinfo else t0.replace(tzinfo=timezone.utc)).timestamp())
    else:
        cutoff = None
    t = br.Tally(conn, SOURCE)
    http = session_factory()
    page, pages = 0, 1
    while page < pages and page < MAX_PAGES and t.fetched < cap:
        params = {"tags": "job", "hitsPerPage": str(min(PAGE_SIZE, cap - t.fetched)), "page": str(page)}
        if cutoff is not None:
            params["numericFilters"] = f"created_at_i>{cutoff}"
        r = http.get(ALGOLIA, params=params, headers=UA, timeout=TIMEOUT)
        if r.status_code in (403, 429):
            raise Blocked(f"{r.status_code} from hn.algolia.com")
        r.raise_for_status()
        data = r.json()
        if not isinstance(data, dict) or not isinstance(data.get("hits"), list):
            raise SchemaChanged("Algolia answer has no hits list")
        pages = int(data.get("nbPages") or 0)
        for hit in data["hits"]:
            if t.fetched >= cap:
                break
            t.fetched += 1
            url = hit.get("url") or f"{HN_ITEM}?id={hit['objectID']}"
            parsed = parse_hn_title(hit.get("title") or "")
            title = title_from_yc_url(url) or parsed["title"]
            if not profile.match_title(title):
                t.role += 1
                continue
            raw = None
            if hit.get("url"):
                time.sleep(DELAY)
                raw = _job_text(http, hit["url"])
            raw = raw or title
            m = profile.include(title, raw)
            if not m.keep:
                t.drop(m)
                continue
            combined = f"{title} {raw}"
            t.save(str(hit["objectID"]), {"company": parsed["company"], "title": title, "url": url, "apply_url": url,
                                          "posted_at": hit.get("created_at"), "description_text": raw,
                                          "scope": m.scope, "intents": list(m.intents),
                                          "extra": ci.hints(title, raw, yoe_text=combined, tech_text=combined)},
                   run_id=run_id, profile=profile)
        page += 1
    return t.result(f"{page} Algolia pages")
