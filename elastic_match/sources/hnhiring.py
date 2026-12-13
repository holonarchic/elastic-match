"""hnhiring.com month pages of HN "Who is hiring?" posts (skill: source-hnhiring).
Ported from careerindex core/jobs/adapters/hnhiring/index.ts (decision 23).

The homepage names the current month ("/may-2026"); that one page holds every post (hidden ones too).
The first text line of a post is "Company | Role | Location | ..."; "SEEKING" posts are skipped. Posts
are newest first, so the walk stops at the cutoff (`since`, or the profile's `recency`). Each post gets a
synthetic URL, the month page plus a company-role fragment, which is also its ID. The first link in the
body that isn't on ycombinator.com gives extra.resolved_domain.

Different place from hn_whoishiring (the HN Algolia API; decision 22): hnhiring.com can lag the thread
by months, which the hn_whoishiring probe saw in 2026-11.
"""
from __future__ import annotations

import re
import time
from datetime import datetime
from urllib.parse import urlsplit

import requests
from bs4 import NavigableString
from bs4.element import Comment

from elastic_match.sources import Blocked, SchemaChanged
from elastic_match.sources import _browser as br
from elastic_match.sources import _careerindex as ci

SOURCE = "hnhiring"
ACCESS = "code"
BASE_URL = "https://hnhiring.com"
MAX_RESULTS = 100        # careerindex's default cap; the profile's max_results overrides it
DELAY = 0.5
TIMEOUT = 30
UA = {"User-Agent": "elastic-match/0.1"}


def recency_cutoff_date(recency: str, now: datetime | None = None) -> str:
    return ci.ago(1, "month", now) if recency == "month" else ci.ago(1 if recency == "day" else 7, "day", now)


def parse_first_line(raw: str) -> dict:
    parts = [s.strip() for s in raw.split("|") if s.strip()]
    if not parts:
        return {"company": "", "title": raw.strip(), "location": ""}
    return {"company": parts[0], "title": parts[1] if len(parts) > 1 else "",
            "location": parts[2] if len(parts) > 2 else "", "rest": parts[2:]}


def parse_relative_time(text: str, now: datetime | None = None) -> str:
    """HN-style "about 4 hours ago" -> today, "3 days ago" -> 3 days back; unknown text -> today.
    "a day" / "an hour" count as 1, and years count too, so an old post isn't dated today and kept
    past the cutoff (careerindex knew only digits and minute..month)."""
    s = re.sub(r"\ban?\s+(?=(minute|hour|day|week|month|year)\b)", "1 ", (text or "").lower().strip())
    for unit in ("minute", "hour"):
        if re.search(rf"(\d+)\s+{unit}", s):
            return ci.today(now)
    for unit in ("day", "week", "month", "year"):
        m = re.search(rf"(\d+)\s+{unit}", s)
        if m:
            return ci.ago(int(m.group(1)), unit, now)
    return ci.today(now)


def slugify(s: str) -> str:
    return re.sub(r"^-|-$", "", re.sub(r"[^a-z0-9]+", "-", s.lower()))


def parse_postings(html: str, page_url: str, now: datetime | None = None) -> list[dict]:
    """Every post on a month page (ul.jobs li.job also matches li.job.hidden)."""
    s = br.soup(html)
    out = []
    for li in s.select("ul.jobs li.job"):
        user = li.select_one("div.user.green > a")
        rel = li.select_one("span.type-info")
        body = li.select_one("div.body")
        if user is None or not user.get_text().strip() or rel is None or not rel.get_text().strip() or body is None:
            continue
        first = next((str(c) for c in body.contents if isinstance(c, NavigableString) and not isinstance(c, Comment)), "")
        first = first.strip()
        raw_text = body.get_text().strip()
        if first.split("|")[0].strip().upper() == "SEEKING":
            continue
        fl = parse_first_line(first)
        company, title = fl["company"], fl["title"]
        if not company:
            continue
        frag = slugify(f"{company}-{title}")
        url = f"{page_url}#{frag}" if frag else page_url
        domain = None
        for a in body.select("a[href]"):
            host = urlsplit(a["href"]).hostname
            if host and "ycombinator.com" not in host:
                domain = re.sub(r"^www\.", "", host)
                break
        combined = f"{title} {raw_text}"
        out.append({"url": url, "company": company, "title": title or company, "location": fl["location"],
                    "location_text": " | ".join(fl.get("rest", [])), "resolved_domain": domain,
                    "posted_at": parse_relative_time(rel.get_text(), now), "raw_text": raw_text,
                    "hints": ci.hints(title, raw_text, yoe_text=combined, tech_text=combined)})
    return out


def _get(http, url: str) -> str:
    r = http.get(url, headers=UA, timeout=TIMEOUT)
    if r.status_code in (403, 429):
        raise Blocked(f"{r.status_code} from {url.split('/')[2]}")
    r.raise_for_status()
    return r.text


def month_slug(home_html: str) -> str | None:
    for a in br.soup(home_html).select("a[href]"):
        m = re.match(r"^/([a-z]+-\d{4})$", a["href"])
        if m:
            return m.group(1)
    return None


def fetch(profile, since, *, conn, run_id, session_factory=requests.Session) -> dict:
    s = profile.sources().get(SOURCE, {})
    cap = s.get("max_results", MAX_RESULTS)
    cutoff = recency_cutoff_date(s["recency"]) if s.get("recency") else (since[:10] if since else None)
    t = br.Tally(conn, SOURCE)
    http = session_factory()
    slug = month_slug(_get(http, BASE_URL))
    if not slug:
        raise SchemaChanged("no month link on the hnhiring.com homepage")
    page_url = f"{BASE_URL}/{slug}"
    time.sleep(DELAY)
    html = _get(http, page_url)
    if br.soup(html).select_one("ul.jobs") is None:
        raise SchemaChanged(f"no ul.jobs list on {page_url}")
    for p in parse_postings(html, page_url):
        if t.kept >= cap:
            t.notes.append(f"stopped at max_results {cap}")
            break
        if cutoff and p["posted_at"] < cutoff:   # newest first
            break
        t.fetched += 1
        m = profile.include(p["title"], p["location_text"])
        if not m.keep:
            t.drop(m)
            continue
        extra = {"locations": [p["location"]] if p["location"] else [], **p["hints"]}
        if p["resolved_domain"]:
            extra["resolved_domain"] = p["resolved_domain"]
        t.save(p["url"], {"company": p["company"], "title": p["title"], "url": p["url"],
                          "location_raw": p["location_text"] or None, "posted_at": p["posted_at"],
                          "description_text": p["raw_text"], "scope": m.scope, "intents": list(m.intents),
                          "extra": extra}, run_id=run_id, profile=profile)
    return t.result(f"month {slug}")
