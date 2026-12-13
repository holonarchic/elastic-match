"""LinkedIn public (logged-out) job search in a visible Chromium (skill: source-browser-boards).
Ported from careerindex core/jobs/adapters/linkedin/index.ts (decision 23); runtime in _browser.py.

Per intent phrase and profile search entry: up to 3 result pages of 25 cards; stop when the results
list is missing or empty or a page has fewer than 25 cards; stop the phrase after 5 cards in a row fail
to parse. The include rule runs on each card; kept cards get their detail page (3 s apart): Escape
closes the sign-in modal, "show more" is clicked, and the description and applicant count are read.
A failed detail keeps the card data. A detail page served with 429 but carrying the posting (behind the
sign-in modal) is read normally; a 403/429 with no description on a detail page stops detail requests (no retry): the
rest of that results page is saved from the card alone (description filled on a later run), then the
run stops with Blocked, so the source is not recorded as a good fetch. A results page served with 429 but carrying the results list is read the same way. A page that is
really walled (403/429 and no content) gets one retry in a fresh tab after RETRY_WAIT s, the owner's call
(2026-12-12) and an exception to the package's "never retry harder" rule; walled again, the run stops. A security check pauses the run for the owner; if it is still
there after the wait, the run stops with Blocked (posts already saved stay saved).
"""
from __future__ import annotations

import re
import time
from urllib.parse import urlencode, urlsplit

from elastic_match.sources import Blocked
from elastic_match.sources import _browser as br
from elastic_match.sources import _careerindex as ci

SOURCE = "linkedin"
ACCESS = "browser"
MAX_PAGES = 3
PAGE_SIZE = 25
MAX_CONSECUTIVE_FAILS = 5
DELAY = 3.0
RETRY_WAIT = 10.0   # pause before the one fresh-tab retry of a walled page (owner's call, 2026-12-12)
# No user-agent override: a hard-coded one went stale (Chrome 131/124 claimed while Chromium 160 ran,
# so the UA disagreed with the browser's own client hints). The visible Chromium sends its own, consistent UA.
UA = None

# Centralised so they're easy to update when LinkedIn's DOM changes.
SELECTORS = {
    "results_list": "ul.jobs-search__results-list",
    "result_item": "ul.jobs-search__results-list > li",
    "card_link": "a.base-card__full-link",
    "card_title": "h3.base-search-card__title",
    "card_company": "h4.base-search-card__subtitle",
    "card_location": "span.job-search-card__location",
    "card_posted_at": "time.job-search-card__listdate",
    "detail_description": ".show-more-less-html__markup",
    "detail_description_fallback": ".description__text--rich",
    "detail_applicant_count": ".num-applicants__caption",
    "detail_show_more": "button.show-more-less-html__button--more",
    "signin_modal_dismiss": "button.modal__dismiss, button[data-tracking-control-name*='modal_dismiss']",
}
CHALLENGE_SELECTOR = '#captcha-internal, iframe[src*="captcha"], [data-challenge]'
CHALLENGE_TITLES = ("security check", "captcha", "verify you are human", "just a moment")

SENIORITY_MAP = {"intern": "1", "junior": "2", "mid": "3", "senior": "4", "staff": "5"}
WORK_TYPE_MAP = {"onsite": "1", "remote": "2", "hybrid": "3"}
RECENCY_MAP = {"day": "r86400", "week": "r604800", "month": "r2592000"}


def build_search_url(term: str, f: br.Filters, start: int) -> str:
    p = {}
    if term:
        p["keywords"] = term
    if f.location:
        p["location"] = f.location
    codes = [SENIORITY_MAP[s] for s in f.seniorities if s in SENIORITY_MAP]
    if codes:
        p["f_E"] = ",".join(codes)
    codes = [WORK_TYPE_MAP[w] for w in f.work_types if w in WORK_TYPE_MAP]
    if codes:
        p["f_WT"] = ",".join(codes)
    if f.recency in RECENCY_MAP:
        p["f_TPR"] = RECENCY_MAP[f.recency]
    p["start"] = str(start)
    return f"https://www.linkedin.com/jobs/search/?{urlencode(p)}"


def clean_job_url(href: str) -> str:
    """The canonical https://www.linkedin.com/jobs/view/<id>/ without tracking parameters."""
    if href.startswith("/"):
        href = "https://www.linkedin.com" + href
    u = urlsplit(href)
    if not u.scheme or not u.netloc:
        return href
    return f"{u.scheme}://{u.netloc}{u.path}"


def job_id(url: str) -> str:
    m = re.search(r"/jobs/view/(?:[^/]*?-)?(\d+)/?$", urlsplit(url).path)
    return m.group(1) if m else url


def parse_posted_at(datetime_attr: str | None, text: str) -> str | None:
    """The datetime attribute first, then relative text like "3 days ago"."""
    return ci.iso_date(datetime_attr) or ci.relative_date(text)


def parse_applicant_count(text: str) -> int | None:
    """"Over 200 applicants", "Be among the first 25 applicants", "1,234 applicants"."""
    t = text.replace(",", "")
    m = re.search(r"(\d+)\s+applicant", t, re.I) or re.search(r"over\s+(\d+)", t, re.I)
    return int(m.group(1)) if m else None


def parse_card(card) -> dict | None:
    """One result <li> -> card fields; None when href, title or company is missing."""
    def txt(key):
        el = card.select_one(SELECTORS[key])
        return el.get_text().strip() if el is not None else None
    link = card.select_one(SELECTORS["card_link"])
    t = card.select_one(SELECTORS["card_posted_at"])
    href, title, company = (link.get("href") if link is not None else None), txt("card_title"), txt("card_company")
    if not href or not title or not company:
        return None
    return {"href": href, "title": title, "company": company, "location": txt("card_location") or "",
            "posted_at": parse_posted_at(t.get("datetime") if t is not None else None,
                                         t.get_text().strip() if t is not None else "")}


def parse_cards(html: str) -> list[dict | None]:
    return [parse_card(li) for li in br.soup(html).select(SELECTORS["result_item"])]


def parse_detail(html: str) -> dict:
    s = br.soup(html)
    desc = s.select_one(SELECTORS["detail_description"]) or s.select_one(SELECTORS["detail_description_fallback"])
    app = s.select_one(SELECTORS["detail_applicant_count"])
    app_text = app.get_text().strip() if app is not None else ""
    return {"raw_text": br.text_of(desc) or None, "applicant_count": parse_applicant_count(app_text) if app_text else None}


def is_challenge(title: str, html: str) -> bool:
    t = (title or "").lower()
    return any(w in t for w in CHALLENGE_TITLES) or br.soup(html).select_one(CHALLENGE_SELECTOR) is not None


def _challenged(page) -> bool:
    return is_challenge(page.title(), page.content())


def _read_detail(page) -> dict:
    """Dismiss the sign-in modal, expand "show more", and parse the job page."""
    page.wait_for_timeout(600)
    page.keyboard.press("Escape")
    dismiss = page.query_selector(SELECTORS["signin_modal_dismiss"])
    if dismiss:
        try:
            if dismiss.is_visible():
                dismiss.click(timeout=2_000)
        except Exception:  # noqa: BLE001 - Escape usually closed it already
            pass
    page.wait_for_timeout(300)
    more = page.query_selector(SELECTORS["detail_show_more"])
    if more:
        try:
            more.click(timeout=2_000)
        except Exception:  # noqa: BLE001
            pass
        page.wait_for_timeout(300)
    return parse_detail(page.content())


def _fresh_tab(page, url: str):
    """The owner's retry for a walled page: wait RETRY_WAIT s, open `url` once in a new tab of the same
    window. Returns the tab (the caller reads it, then closes it), or None if it could not be opened."""
    time.sleep(RETRY_WAIT)
    try:
        tab = page.context.new_page()
    except Exception:  # noqa: BLE001
        return None
    try:
        br.goto(tab, url)
    except Blocked:
        pass   # the status alone is not the verdict: the caller checks the content
    except Exception:  # noqa: BLE001
        _close(tab)
        return None
    return tab


def _close(tab) -> None:
    try:
        tab.close()
    except Exception:  # noqa: BLE001
        pass


def _detail(page, url: str) -> dict:
    """The job page. LinkedIn often answers a logged-out job page with HTTP 429 plus a sign-in modal over
    the full posting: the modal is dismissed and the page read. A 429 with no posting gets one retry in a
    fresh tab; only if that is walled too does it stop (Blocked)."""
    status_block = None
    try:
        br.goto(page, url)
    except Blocked as e:
        status_block = e
    detail = _read_detail(page)
    if status_block is None or detail["raw_text"]:
        if status_block is not None:
            detail["served_status"] = str(status_block).split()[0]
        return detail
    tab = _fresh_tab(page, url)
    if tab is not None:
        try:
            detail = _read_detail(tab)
        finally:
            _close(tab)
        if detail["raw_text"]:
            detail["served_status"] = "retried"
            return detail
    raise status_block


def _search(sp, dp, term: str, f: br.Filters, profile, t: br.Tally, run_id) -> None:
    from playwright.sync_api import TimeoutError as PWTimeout
    reported = fails = 0
    limited: str | None = None   # set by a 403/429 on a detail page
    for n in range(br.page_limit(f, PAGE_SIZE, MAX_PAGES)):
        url = build_search_url(term, f, n * PAGE_SIZE)
        status_block = None
        try:   # LinkedIn often serves results with HTTP 429 and a "Sign in to view more jobs" modal on top
            br.goto(sp, url)
        except Blocked as e:
            status_block = e
        if _challenged(sp):
            if not br.wait_for_owner(sp, _challenged, SOURCE, f"security check on results page {n}"):
                raise Blocked("security check not cleared")
            br.goto(sp, url)
            if _challenged(sp):
                raise Blocked("security check still there after the owner's turn")
        try:
            sp.wait_for_selector(SELECTORS["results_list"], timeout=10_000)
            html = sp.content()
        except PWTimeout:
            if status_block is None:
                break
            # a 403/429 with no results behind it: one retry in a fresh tab, then stop
            html = None
            tab = _fresh_tab(sp, url)
            if tab is not None:
                try:
                    tab.wait_for_selector(SELECTORS["results_list"], timeout=10_000)
                    html = tab.content()
                except PWTimeout:
                    pass
                finally:
                    _close(tab)
            if html is None:
                raise status_block from None
            t.notes.append("a walled results page was read on retry in a fresh tab")
        cards = parse_cards(html)
        if not cards:
            break
        for card in cards:
            if fails >= MAX_CONSECUTIVE_FAILS:
                t.notes.append(f"'{term}' stopped after {fails} cards in a row failed to parse")
                return
            if card is None:
                fails += 1
                continue
            fails = 0
            t.fetched += 1
            m = profile.include(card["title"], br.location_string(card["location"], f))
            if not m.keep:
                t.drop(m)
                continue
            job_url = clean_job_url(card["href"])
            jid = job_id(job_url)
            detail = {}
            if limited is None and not t.has_description(jid):
                time.sleep(DELAY)
                try:
                    detail = _detail(dp, job_url)
                except Blocked as e:
                    # 403/429 on a detail page: no more detail requests (no retry); the cards already on
                    # this page are saved without a description, and the run stops after this page.
                    limited = str(e)
                except Exception:  # noqa: BLE001 - careerindex: a failed detail keeps the card data
                    detail = {}
            raw = detail.get("raw_text")
            extra = {"locations": [card["location"]] if card["location"] else [],
                     **ci.hints(card["title"], raw)}
            if detail.get("applicant_count") is not None:
                extra["applicant_count"] = detail["applicant_count"]
            t.save(jid, {"company": card["company"], "title": card["title"], "url": job_url, "apply_url": job_url,
                         "location_raw": br.location_string(card["location"], f),
                         "workplace": "remote" if f.remote_only else None, "posted_at": card["posted_at"],
                         "description_text": raw, "scope": m.scope, "intents": list(m.intents), "extra": extra},
                   run_id=run_id, profile=profile)
            reported += 1
            if f.max_results and reported >= f.max_results:
                break
        if limited is not None:
            raise Blocked(f"{limited} on a detail page; the rest of that results page was saved without descriptions")
        if (f.max_results and reported >= f.max_results) or len(cards) < PAGE_SIZE:
            break


def fetch(profile, since, *, conn, run_id) -> dict:
    plan = br.searches(profile, SOURCE, since)
    t = br.Tally(conn, SOURCE)
    if not plan:
        return t.result("no search phrases in the profile")
    with br.Session(SOURCE, user_agent=UA) as s:
        sp, dp = s.context.new_page(), s.context.new_page()
        try:
            for term, f in plan:
                _search(sp, dp, term, f, profile, t, run_id)
        except Blocked as e:
            conn.commit()
            raise Blocked(f"{e}; {t.kept} posts kept and saved before stopping") from e
    return t.result(f"{len(plan)} searches")
