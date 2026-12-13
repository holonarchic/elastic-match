"""Y Combinator company job posts on Hacker News, through the HN Algolia API (skill: source-yc-jobs).
Ported from careerindex core/jobs/adapters/ycombinator/index.ts (decision 23).

`search_by_date?tags=job` lists HN job stories ("Company (YC W21) Is Hiring"), newest first, 30 a page,
up to 3 pages, from the cutoff (`since`, or the profile's `recency`). Paging always asks for PAGE_SIZE hits
(a smaller hitsPerPage on a later page would shift Algolia's page offsets) and stops on the first page
that brings no new objectID, not on nbPages or a short page. The company comes from the HN title;
the role from the ycombinator.com job URL slug when there is one, else from the title. HN titles are
headlines ("Is Hiring Product and Agent Infra Engineers", "Is Hiring MTS to ..."), so the role rule reads
them with plurals singularized and MTS spelled out (`match_text`); the stored title is unchanged. Posts whose role
passes the profile get their job page's text, which also stands in for the location: these posts carry
no location field, so the location rule is read against the page text (loose; the hard filter and the
ranker read the post again).

Decision 7 (owner-confirmed 2026-12-13): both. A role-passing post whose URL is a board of an ATS the
pipeline already fetches (`registry.board_of`, an ATS source with status "passed") is not read here: its
board goes to the `boards` registry (discovery) and the post is not stored, because that board's own
source fetches it with structured locations (Ashby and Dover pages are built by JavaScript, so reading
them here sees only the title). ycombinator.com and company-site posts are used directly. A post whose
page gave under SHORT_PAGE characters and matched no location rule is counted as `blind_location`
(still dropped: with no place, normalize would drop it anyway).
"""
from __future__ import annotations

import re
import time
from datetime import datetime, timezone

import requests

from elastic_match import registry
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
PLURAL_ROLE_RE = re.compile(r"\b(engineer|developer|programmer|scientist|researcher|architect)s\b", re.I)
MTS_RE = re.compile(r"\bMTS\b")
LEAD_RE = re.compile(r"^(?:[–—:-]\s*)*(?:(?:an?|for)\s+)?", re.I)
YC_JOB_RE = re.compile(r"ycombinator\.com/companies/[^/]+/jobs/[A-Za-z0-9]+-(.+)$")
SHORT_PAGE = 500   # page text shorter than this is a JavaScript shell or a stub: its location is unknown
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
    role = LEAD_RE.sub("", (m.group(2) or "").strip()).strip() or stripped
    return {"company": company or stripped, "title": role or stripped}


def title_from_yc_url(url: str) -> str | None:
    """".../jobs/rEWfZ6R-senior-forward-deployed-engineer" -> "Senior Forward Deployed Engineer"."""
    m = YC_JOB_RE.search(url or "")
    return " ".join(w[:1].upper() + w[1:] for w in m.group(1).split("-")) if m else None


def match_text(title: str) -> str:
    """The title as the role rule reads it: HN headline plurals singularized, "MTS" spelled out."""
    return MTS_RE.sub("member of technical staff", PLURAL_ROLE_RE.sub(r"\1", title))


def routed_ats() -> set[str]:
    """ATSs whose boards the pipeline fetches itself: a passed source with a fetcher, and a registry pattern."""
    from elastic_match.fetch import has_fetcher, registry as sources_registry
    return {name for name, meta in sources_registry().items() if isinstance(meta, dict)
            and meta.get("status") == "passed" and has_fetcher(name) and name in registry.BOARD}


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
    seen: set[str] = set()
    route = routed_ats()
    routed = new_boards = blind = 0
    page = 0
    while page < MAX_PAGES and t.fetched < cap:
        # Always PAGE_SIZE: Algolia pages are offsets of hitsPerPage, so changing it mid-walk skips or repeats hits.
        params = {"tags": "job", "hitsPerPage": str(PAGE_SIZE), "page": str(page)}
        if cutoff is not None:
            params["numericFilters"] = f"created_at_i>{cutoff}"
        r = http.get(ALGOLIA, params=params, headers=UA, timeout=TIMEOUT)
        if r.status_code in (403, 429):
            raise Blocked(f"{r.status_code} from hn.algolia.com")
        r.raise_for_status()
        data = r.json()
        if not isinstance(data, dict) or not isinstance(data.get("hits"), list):
            raise SchemaChanged("Algolia answer has no hits list")
        if any(not isinstance(h, dict) or not h.get("objectID") for h in data["hits"]):
            raise SchemaChanged("Algolia hit without an objectID")
        page += 1
        fresh = [h for h in data["hits"] if str(h["objectID"]) not in seen]
        if not fresh:   # the end: an empty page, or one that only repeats hits already read
            break
        seen.update(str(h["objectID"]) for h in fresh)
        for hit in fresh:
            if t.fetched >= cap:
                break
            t.fetched += 1
            url = hit.get("url") or f"{HN_ITEM}?id={hit['objectID']}"
            parsed = parse_hn_title(hit.get("title") or "")
            title = title_from_yc_url(url) or parsed["title"]
            role_text = match_text(title)
            if not profile.match_title(role_text):
                t.role += 1
                continue
            board = registry.board_of(hit.get("url"))
            if board and board[0] in route:   # discovery: the board's own source fetches this post
                new_boards += registry.upsert_board(conn, *board, company=parsed["company"], source=SOURCE)
                conn.commit()
                routed += 1
                continue
            raw = None
            if hit.get("url"):
                time.sleep(DELAY)
                raw = _job_text(http, hit["url"])
            short = len(raw or "") < SHORT_PAGE
            raw = raw or title
            m = profile.include(role_text, raw)
            if not m.keep:
                if m.reason == "location" and m.scope == "none" and short:
                    blind += 1
                t.drop(m)
                continue
            combined = f"{title} {raw}"
            t.save(str(hit["objectID"]), {"company": parsed["company"], "title": title, "url": url, "apply_url": url,
                                          "posted_at": hit.get("created_at"), "description_text": raw,
                                          "scope": m.scope, "intents": list(m.intents),
                                          "extra": ci.hints(title, raw, yoe_text=combined, tech_text=combined)},
                   run_id=run_id, profile=profile)
    else:
        if page >= MAX_PAGES:
            t.notes.append(f"stopped at the {MAX_PAGES}-page cap; older stories may be unread")
    if routed:
        t.notes.append(f"{routed} routed to the board registry ({new_boards} new boards)")
    if blind:
        t.notes.append(f"{blind} dropped with location unknown (page under {SHORT_PAGE} chars)")
    return t.result(f"{page} Algolia pages") | {"routed_to_registry": routed, "new_boards": new_boards,
                                                 "blind_location": blind}
