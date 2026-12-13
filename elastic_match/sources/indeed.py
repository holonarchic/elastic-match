"""Indeed job search in a visible Chromium (skill: source-browser-boards).
Ported from careerindex core/jobs/adapters/indeed/index.ts (decision 23); runtime in _browser.py.

Signed out, Indeed shows one page (about 10 cards) per search; after
`python -m elastic_match.sources._browser login indeed` a run reads up to 10 pages. A country as the
search location goes to that country's Indeed host (ca.indeed.com for Canada) instead of a `l` param.
Cards are read from the page in one pass; for each kept card the card is clicked and the inline detail
panel's description is read (3 s apart). A sign-in wall pauses the run for the owner, then Blocked.
"""
from __future__ import annotations

import re
import time
from urllib.parse import urlencode

from elastic_match.sources import Blocked
from elastic_match.sources import _browser as br
from elastic_match.sources import _careerindex as ci

SOURCE = "indeed"
ACCESS = "browser"
MAX_PAGES = 1
MAX_PAGES_SIGNED_IN = 10
PAGE_SIZE = 10
DELAY = 3.0
# No user-agent override: a hard-coded one went stale (Chrome 131/124 claimed while Chromium 160 ran,
# so the UA disagreed with the browser's own client hints). The visible Chromium sends its own, consistent UA.
UA = None

SELECTORS = {
    "any_job_key": "[data-jk]",           # presence signal for loaded results
    "inline_detail": "#jobDescriptionText",
    "auth_wall_input": "#login-email-input",
}
CARD_CONTAINERS = ['#mosaic-provider-jobcards ul > li', '[data-testid="jobsearch-ResultsList"] li', '.resultsList li',
                   'li:has(a[data-jk])']
RECENCY_MAP = {"day": "1", "week": "7", "month": "30"}

# A country typed as the location goes to that country's host; on www.indeed.com a cross-border
# banner ("Showing all jobs in the US...") hides the results.
COUNTRY_HOSTS = {
    "canada": "ca.indeed.com", "united kingdom": "uk.indeed.com", "uk": "uk.indeed.com",
    "great britain": "uk.indeed.com", "australia": "au.indeed.com", "india": "in.indeed.com",
    "germany": "de.indeed.com", "france": "fr.indeed.com", "ireland": "ie.indeed.com",
    "netherlands": "nl.indeed.com", "spain": "es.indeed.com", "italy": "it.indeed.com",
    "singapore": "sg.indeed.com", "new zealand": "nz.indeed.com", "japan": "jp.indeed.com",
    "mexico": "mx.indeed.com", "brazil": "br.indeed.com", "united states": "www.indeed.com",
    "usa": "www.indeed.com", "us": "www.indeed.com",
}


def resolve_host_and_location(location: str | None) -> tuple[str, str | None]:
    if not location:
        return "www.indeed.com", None
    host = COUNTRY_HOSTS.get(location.strip().lower())
    return (host, None) if host else ("www.indeed.com", location)


def build_search_url(term: str, f: br.Filters, start: int) -> str:
    host, loc = resolve_host_and_location(f.location)
    p = {}
    if term:
        p["q"] = term
    if loc:
        p["l"] = loc
    if f.recency in RECENCY_MAP:
        p["fromage"] = RECENCY_MAP[f.recency]
    if "remote" in f.work_types:
        p["remotejob"] = "1"
    p["start"] = str(start)
    return f"https://{host}/jobs?{urlencode(p)}"


def clean_job_url(jk: str) -> str:
    return f"https://www.indeed.com/viewjob?jk={jk}"


def parse_posted_at(text: str) -> str | None:
    """"Just posted"/"Today" -> today; "30+ days ago" (too vague) and unknown text -> None."""
    t = (text or "").strip().lower()
    if t in ("just posted", "today"):
        return ci.today()
    if re.search(r"30\+", t):
        return None
    return ci.relative_date(t, "day|week|month")


def extract_cards(html: str) -> list[dict]:
    """Every card on a results page with a job key, title and company (others are skipped)."""
    s = br.soup(html)
    items = []
    for sel in CARD_CONTAINERS:
        items = s.select(sel)
        if items:
            break

    def first(li, *sels):
        for sel in sels:
            el = li.select_one(sel)
            if el is not None:
                return el
        return None

    out = []
    for li in items:
        link = first(li, "h2.jobTitle a[data-jk]", "a[data-jk]")
        title = first(li, '[id^="jobTitle"]', "h2.jobTitle a span", "h2.jobTitle a")
        company = first(li, '[data-testid="company-name"]', ".companyName")
        loc = first(li, '[data-testid="text-location"]', '[data-testid="job-location"]', ".companyLocation")
        date_el = first(li, '[data-testid="myJobsStateDate"]', '[data-testid="post-age"]', ".date",
                        "span.result-link-bar-separator ~ span")
        jk = link.get("data-jk") if link is not None else None
        title_t = title.get_text().strip() if title is not None else None
        company_t = company.get_text().strip() if company is not None else None
        if not jk or not title_t or not company_t:
            continue
        out.append({"jk": jk, "href": clean_job_url(jk), "title": title_t, "company": company_t,
                    "location": loc.get_text().strip() if loc is not None else "",
                    "posted_at": parse_posted_at(date_el.get_text().strip() if date_el is not None else "")})
    return out


def parse_inline_detail(html: str) -> dict:
    return {"raw_text": br.text_of(br.soup(html).select_one(SELECTORS["inline_detail"])) or None}


def is_auth_wall(url: str, html: str) -> bool:
    return "/account/" in (url or "") or br.soup(html).select_one(SELECTORS["auth_wall_input"]) is not None


def _walled(page) -> bool:
    return is_auth_wall(page.url, page.content())


def _search(sp, term: str, f: br.Filters, profile, t: br.Tally, run_id, signed_in: bool) -> None:
    from playwright.sync_api import TimeoutError as PWTimeout
    reported = 0
    for n in range(br.page_limit(f, PAGE_SIZE, MAX_PAGES_SIGNED_IN if signed_in else MAX_PAGES)):
        br.goto(sp, build_search_url(term, f, n * PAGE_SIZE), wait_until="load")
        if _walled(sp):
            if not br.wait_for_owner(sp, _walled, SOURCE, f"sign-in wall on results page {n}"):
                raise Blocked("sign-in wall not cleared")
            sp.wait_for_timeout(1000)
            if _walled(sp):
                raise Blocked("sign-in wall still there after the owner's turn")
        try:
            sp.wait_for_selector(SELECTORS["any_job_key"], timeout=15_000)
        except PWTimeout:
            t.notes.append(f"no results for '{term}' (page {n})")
            break
        cards = extract_cards(sp.content())
        if not cards:
            break
        for card in cards:
            if f.max_results and reported >= f.max_results:
                return
            t.fetched += 1
            m = profile.include(card["title"], br.location_string(card["location"], f))
            if not m.keep:
                t.drop(m)
                continue
            raw = None
            if not t.has_description(card["jk"]):
                time.sleep(DELAY)
                try:   # click the card to load the inline detail panel; no separate page needed
                    link = sp.query_selector(f'a[data-jk="{card["jk"]}"]')
                    if link:
                        link.click()
                        sp.wait_for_selector(SELECTORS["inline_detail"], timeout=10_000)
                        raw = parse_inline_detail(sp.content())["raw_text"]
                except Exception:  # noqa: BLE001 - keep the card data
                    raw = None
            t.save(card["jk"], {"company": card["company"], "title": card["title"], "url": card["href"],
                                "apply_url": card["href"], "location_raw": br.location_string(card["location"], f),
                                "workplace": "remote" if f.remote_only else None, "posted_at": card["posted_at"],
                                "description_text": raw, "scope": m.scope, "intents": list(m.intents),
                                "extra": {"locations": [card["location"]] if card["location"] else [],
                                          **ci.hints(card["title"], raw)}},
                   run_id=run_id, profile=profile)
            reported += 1


def fetch(profile, since, *, conn, run_id) -> dict:
    plan = br.searches(profile, SOURCE, since)
    t = br.Tally(conn, SOURCE)
    if not plan:
        return t.result("no search phrases in the profile")
    with br.Session(SOURCE, user_agent=UA, persistent=True) as s:
        sp = s.context.new_page()
        try:
            for term, f in plan:
                _search(sp, term, f, profile, t, run_id, s.signed_in)
        except Blocked as e:
            conn.commit()
            raise Blocked(f"{e}; {t.kept} posts kept and saved before stopping") from e
    return t.result(f"{len(plan)} searches, {'signed in' if s.signed_in else 'signed out (1 page each)'}")
