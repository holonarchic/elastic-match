"""Glassdoor job search in a visible Chromium (skill: source-browser-boards).
Ported from careerindex core/jobs/adapters/glassdoor/index.ts (decision 23); runtime in _browser.py.

UI-driven search (probe and browser recon, 2026-12-13): the URL route is not enough. jobs.htm?sc.keyword=
&locKeyword=Vancouver, BC&fromAge=7 redirects to glassdoor.ca's all-of-Canada search (SRCH_IL.0,6), dropping
the location and fromAge, and p=2 serves page 1 again. So, per phrase and search:
  1. open the keyword URL (build_search_url, as careerindex);
  2. location: if the page it ended on doesn't already name it (URL location span or title/heading), type it
     into #searchBar-location, pick the suggestion matching it (none: noted), submit, and verify the page
     names the location; unverified: noted, and the cards are read anyway (the include rule drops cards
     from elsewhere). If page 1 has no listings for the location, the search runs once without it;
  3. date: if fromAge is not in the URL, the "Date posted" chip is tried; remote: if remoteWorkType is not
     in the URL, the "Remote only" chip is tried. Each outcome is noted. If the remote filter isn't
     verified, cards are not stamped remote: the include rule judges their own location;
  4. paging: "Show more jobs" ([data-test="load-more"]) is clicked, PAGE_DELAY s apart, up to 3 pages of
     about 30 cards (10 signed in). It stops on a page with no job IDs the search hasn't seen, no button,
     the page limit or max_results; cards already read are skipped.
Every UI click is counted in the result's notes (navigation-equivalents). Selectors are ids, data-test and
visible text only, never generated class names, all in SELECTORS.

Glassdoor's error state ("Zzzzzzzz... This page didn't load properly", a "Try again" button), seen after a
"Show more jobs" click and handled wherever it appears: wait RETRY_WAIT s and click "Try again" once; if the error comes back, reload the
current URL once in a fresh tab (LinkedIn's retry); still failing, the run stops Blocked, keeping the cards
already saved. This is the owner's LinkedIn exception to "never retry harder" (2026-12-12), applied here
at the owner's request (2026-12-13). A Cloudflare check: see below.

Descriptions come from the results page's side panel (owner's call, 2026-12-13, after the 10th job page
of a small probe drew Glassdoor's 429 "unusually high number of requests" page): each kept card is clicked
(2.5 s apart plus up to 1 s of jitter), the panel is read once it shows that job (its description differs
from what it showed before the click; Glassdoor preselects the first card, which counts as shown), "Show
more" is expanded, and the description, pay and rating are read from the panel. Only if the panel read
fails is the job's own page opened in a second tab (on the results page's host), and after PANEL_GIVE_UP
panel failures in a run with none read, cards go straight to the job page (as Indeed). The notes count
descriptions from the panel, from job pages, and missing. Cards the page hides (decoys, as Indeed found)
are skipped (VISIBILITY_JS) and counted. A closed or removed job is skipped. A job given a description
earlier in the run gets no second read (shared Tally).

Blocks, as LinkedIn after its probe (2026-12-13): the status code isn't the verdict, the content is. A
results or job page served with 403/429 but carrying its content (listings / a description element) is
read normally. A page that is really walled gets one retry in a fresh tab after RETRY_WAIT s (the owner's
call for LinkedIn, 2026-12-12, an exception to the package's "never retry harder" rule, applied here the
same way); walled again: on a results page the run stops (Blocked); on a job page no more job pages are
requested, the rest of that results page is saved from the cards alone (descriptions filled on a later
run), and then the run stops (Blocked), so the source is not recorded as a good fetch. A Cloudflare check
(results or job page) is not for the owner (owner's call, 2026-12-13): the run waits up to challenge_wait_s
for it to clear on its own, then after RETRY_WAIT s retries once in a fresh tab, then Blocked, handled the
same way. A sign-in wall pauses the run for the owner; still there after the wait: Blocked. Posts already saved stay saved.

Pay: a range the employer gives goes to comp_min/comp_max (annualized as careerindex did, hourly x 2080).
Glassdoor's own "Est." figure is not stated by the posting, so it stays out of the comp columns
(non-negotiable: unstated fields stay null) and is kept in extra.comp_estimate.
"""
from __future__ import annotations

import random
import sys
from dataclasses import replace
import re
import time
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

from elastic_match.sources import Blocked
from elastic_match.sources import _browser as br
from elastic_match.sources import _careerindex as ci

SOURCE = "glassdoor"
ACCESS = "browser"
MAX_PAGES = 3
MAX_PAGES_SIGNED_IN = 10
PAGE_SIZE = 30
DELAY = 2.5
JITTER = 1.0
PAGE_DELAY = 3.0
RETRY_WAIT = 10.0   # pause before the one fresh-tab retry of a walled page (as linkedin; owner's call 2026-12-12)
CLICK_TIMEOUT = 2_000
TYPE_DELAY = 80          # ms per character typed into the location box
SUGGEST_WAIT = 3_000     # ms to wait for the location suggestions
SETTLE_S = 10.0          # how long a click gets to show more cards, an error state or a new page
PANEL_WAIT = 8.0         # s for the side panel to show the clicked job
PANEL_GIVE_UP = 3        # panel failures in a run (none read yet) before cards go straight to the job page
CARD = '[data-test="jobListing"], li[data-jobid]'
# One card, by job ID: data-jobid if it is the jl= ID, else the card holding a link with jl={id}.
CARD_BY_ID = ('[data-test="jobListing"][data-jobid="{id}"], li[data-jobid="{id}"], '
              '[data-test="jobListing"]:has(a[href*="jl={id}"]), li[data-jobid]:has(a[href*="jl={id}"])')
# The side panel's description, tried in order (data-test / ids only; the probe logs the panel's
# [data-test] elements for the first cards to pin these down).
PANEL_DESCRIPTION = ('[data-test="jobDescriptionContent"]', '[data-test="job-description"]',
                     '[data-test="jobDescriptionText"]', '#JobDescriptionContainer', '[data-test="description"]',
                     # the description has no data-test or id, only hashed CSS-module classes; the
                     # 2026-12-13 evening probe confirmed div.JobDetails_jobDescription__uW_fK (9/10 from the panel,
                     # same text as the job page)
                     '[class*="JobDetails_jobDescription"]', '[class*="jobDescriptionContent"]')
# Last resort when no selector matches: the longest text block in the panel (the box around this header)
PANEL_HEADER = '[data-test="job-details-header"]'
PANEL_MIN_CHARS = 200
PANEL_PAY = ('[data-test="pay-range"]', '[data-test="detailSalary"]', '[data-test="salary-estimate"]',
             '[data-test="salaryEstimate"]')
PANEL_RATING = ('[data-test="rating-info"]', '[data-test="detailRating"]', '[data-test="rating"]')
# No user-agent override: a hard-coded one went stale (Chrome 131/124 claimed while Chromium 160 ran,
# so the UA disagreed with the browser's own client hints). The visible Chromium sends its own, consistent UA.
UA = None

SELECTORS = {
    "job_listing": '[data-test="jobListing"], li[data-jobid]',
    # the search form and results controls (recon 2026-12-13); the #sc.keyword / #sc.location inputs are hidden
    "keyword_input": "#searchBar-jobTitle",
    "location_input": "#searchBar-location",
    "suggestion": '[role="option"]',
    "search_button": '[data-test="search-button"]',
    "load_more": '[data-test="load-more"]',
    "try_again": 'button:has-text("Try again")',
    "panel_show_more": '[data-test="show-more-cta"]',
    "date_chip": 'button:has-text("Date posted"):visible',
    "remote_chip": 'button:has-text("Remote only"):visible',
    # overlays seen covering the page: the "Never Miss an Opportunity" job-alert modal, header dropdowns
    "modal_close": '[role="dialog"] button[aria-label="Close"], [data-test="job-alert-modal-close"], '
                   'button[aria-label="Close"]:visible',
    "heading": "h1",
    "job_description_content": '[data-test="jobDescriptionContent"]',
    # standalone job page selectors (differ from the inline panel)
    "job_description_page": '[class*="JobDetails_jobDescription"], [class*="jobDescriptionContent"], '
                            '[id="JobDescriptionContainer"], [class*="desc"] .desc, .jobsearch-JobComponent-description',
    "show_more": '[data-test="show-more-cta"], [data-test="show-more"], button[class*="ShowMore"], '
                 '[class*="jobDescriptionContent"] button',
    "detail_salary": '[data-test="pay-range"]',
    "detail_salary_alt": '[data-test="salary-estimate"]',
    "detail_rating": '[data-test="rating-info"]',
    "hardsell_dialog": '[data-test="hardsell-dialog"]',
    "login_modal": "#LoginModal",
}
RECENCY_MAP = {"day": "1", "week": "7", "month": "30"}
# labels tried, in order, in the "Date posted" chip's menu (unconfirmed: the probe logs what it shows)
DATE_LABELS = {"day": ("Last day", "Last 24 hours", "Past 24 hours", "1 day"),
               "week": ("Last week", "Last 7 days", "Past week", "7 days"),
               "month": ("Last month", "Last 30 days", "Past month", "30 days")}
ERROR_TEXT = re.compile(r"didn.t load properly|^\s*z{5,}", re.I | re.M)
# Glassdoor takes one seniorityType; with several, the median is used so the search isn't over-narrowed.
SENIORITY_MAP = {"intern": "internship", "junior": "entrylevel", "mid": "midseniorlevel", "senior": "senior",
                 "staff": "director"}
SENIORITY_RANK = {"intern": 0, "junior": 1, "mid": 2, "senior": 3, "staff": 4}
UNAVAILABLE = [re.compile(p, re.I) for p in (
    r"\bjob is (out of order|ooo)\b",
    r"\bthis job (is|has been) (closed|removed|expired|no longer available)\b",
    r"\bno longer (available|accepting applications)\b",
    r"\bposition (has been|is) (filled|closed)\b",
    r"\bjob listing (is|has been) (removed|expired|closed)\b",
)]


def build_search_url(term: str, f: br.Filters, page: int) -> str:
    p = {}
    if term:
        p["sc.keyword"] = term
    if f.location:
        p["locKeyword"] = f.location
    if f.recency in RECENCY_MAP:
        p["fromAge"] = RECENCY_MAP[f.recency]
    if "remote" in f.work_types:
        p["remoteWorkType"] = "1"
    sens = sorted((s for s in f.seniorities if s in SENIORITY_RANK), key=SENIORITY_RANK.get)
    if sens:
        p["seniorityType"] = SENIORITY_MAP[sens[len(sens) // 2]]
    if page > 0:
        p["p"] = str(page + 1)
    return f"https://www.glassdoor.com/Job/jobs.htm?{urlencode(p)}"


def clean_job_url(href: str) -> str:
    """Canonical www.glassdoor.com job URL (any Glassdoor TLD), keeping only the jl= parameter the page needs."""
    if href.startswith("/"):
        href = "https://www.glassdoor.com" + href
    u = urlsplit(href)
    if not u.scheme or not u.netloc:
        return href
    if "glassdoor." not in u.netloc:
        return href
    q = parse_qs(u.query)
    if "/partner/jobListing" in u.path and q.get("jobListingId"):
        jl = q["jobListingId"][0]
        return f"https://www.glassdoor.com/job-listing/-JL{jl}.htm?jl={jl}"
    base = f"https://www.glassdoor.com{u.path}"
    return f"{base}?jl={q['jl'][0]}" if q.get("jl") else base


def job_id(url: str) -> str:
    q = parse_qs(urlsplit(url).query)
    if q.get("jl"):
        return q["jl"][0]
    m = re.search(r"JL(\d+)", url)
    return m.group(1) if m else url


def parse_posted_at(text: str) -> str | None:
    t = (text or "").strip().lower()
    if not t:
        return None
    if t in ("just now", "today", "just posted"):
        return ci.today()
    if re.search(r"30\+", t):
        return None   # "30d+": older than 30 days, date unknown
    m = re.fullmatch(r"(\d+)\s*([dh])", t)   # the card's age label: "5d", "24h" (probe 2026-12-13)
    if m:
        return ci.today() if m.group(2) == "h" else ci.ago(int(m.group(1)), "day")
    return ci.relative_date(t)


def parse_salary(text: str) -> tuple[int | None, int | None]:
    """"$80K–$120K/yr" -> (80000, 120000); "Est. $90K/yr" -> (90000, None); "$45–$65/hr" -> annual (x 2080)."""
    if not text or not text.strip():
        return None, None
    t = re.sub(r"Employer est\.:\s*", "", text, flags=re.I)
    t = re.sub(r"Est\.?\s*", "", t, count=1, flags=re.I)
    t = re.sub(r"\s+", " ", t).strip()
    hourly = bool(re.search(r"/hr", t, re.I))
    amounts = []
    for num, k in re.findall(r"\$(\d+(?:\.\d+)?)(K?)", t, re.I):
        v = float(num) * (1000 if k.upper() == "K" else 1)
        amounts.append(round(v))
    if not amounts:
        return None, None
    lo, hi = amounts[0], amounts[1] if len(amounts) >= 2 else None
    if hourly:
        lo, hi = round(lo * 2080), (round(hi * 2080) if hi is not None else None)
    return lo, hi


def is_glassdoor_estimate(text: str) -> bool:
    """True for Glassdoor's own estimate ("Est. $90K/yr", "$80K-$100K (Glassdoor est.)"), not the employer's."""
    t = (text or "").lower()
    return "est." in t and "employer est" not in t


def parse_rating(text: str) -> float | None:
    m = re.match(r"^(\d+(?:\.\d+)?)", (text or "").strip())
    if not m:
        return None
    v = float(m.group(1))
    return v if 1 <= v <= 5 else None


def extract_cards(html: str) -> list[dict]:
    """Raw cards from a results page. Each field has layered fallbacks: Glassdoor's DOM changes often
    and varies by region."""
    s = br.soup(html)
    cards = []
    for sel in ('[data-test="jobListing"]', "li.react-job-listing", "li[data-jobid]", "li[data-job-id]"):
        cards = s.select(sel)
        if cards:
            break
    if not cards:   # last resort: the li/article around each job-listing link
        seen = []
        for a in s.select('a[href*="/job-listing/"]'):
            el = a
            while el is not None and el.name not in ("li", "article", "body"):
                el = el.parent
            if el is not None and el.name != "body" and all(el is not x for x in seen):
                seen.append(el)
        cards = seen

    def first(card, *sels):
        for sel in sels:
            el = card.select_one(sel)
            if el is not None:
                return el
        return None

    def txt(el):
        return el.get_text().strip() if el is not None else ""

    out = []
    for card in cards:
        link = first(card, 'a[data-test="job-title"]', 'a[id^="job-title"]', 'a[href*="/job-listing/"]',
                     "a[data-job-id]", 'a[href*="/partner/jobListing"]', "a")
        title = first(card, '[data-test="job-title"]', '[class*="JobCard_jobTitle"]', '[class*="jobTitle"]',
                      '[class*="job-title"]') or link
        company = first(card, '[data-test="employer-name"]', '[class*="EmployerProfile_compactEmployerName"]',
                        '[class*="employer-name"]', '[class*="companyName"]', '[class*="EmployerProfile"]')
        loc = first(card, '[data-test="emp-location"]', '[class*="JobCard_location"]', '[class*="location"]')
        age = first(card, '[data-test="job-age-label"]', '[class*="JobCard_listingAge"]', '[class*="listing-age"]', "time")
        sal = first(card, '[data-test="detailSalary"]', '[class*="JobCard_salaryEstimate"]', '[class*="salary-estimate"]',
                    '[class*="Salary"]')
        rating = first(card, '[data-test="rating-info"]', '[class*="rating"]', '[class*="Rating"]')
        out.append({"href": link.get("href") if link is not None else None, "title": txt(title) or None,
                    "company": txt(company) or None, "location": txt(loc), "posted_text": txt(age),
                    "salary_text": txt(sal), "rating_text": txt(rating)})
    return out


def parse_detail(html: str) -> dict:
    s = br.soup(html)
    raw, found = None, False
    for sel in [SELECTORS["job_description_content"], *(x.strip() for x in SELECTORS["job_description_page"].split(","))]:
        el = s.select_one(sel)
        if el is not None:
            raw = br.text_of(el) or None
            if raw:
                found = True
                break
    if not raw:   # last resort: all the page's text
        raw = br.text_of(s.body) or None
    sal_el = s.select_one(SELECTORS["detail_salary"]) or s.select_one(SELECTORS["detail_salary_alt"])
    sal_text = sal_el.get_text().strip() if sal_el is not None else ""
    lo, hi = parse_salary(sal_text)
    r = s.select_one(SELECTORS["detail_rating"])
    unavailable = bool(raw) and any(p.search(raw) for p in UNAVAILABLE)
    return {"raw_text": None if unavailable else raw, "salary_min": lo, "salary_max": hi, "salary_text": sal_text,
            "company_rating": parse_rating(r.get_text() if r is not None else ""), "job_unavailable": unavailable,
            "has_description": found or unavailable}


def is_cloudflare(title: str) -> bool:
    return "just a moment" in (title or "").lower()


def _cloudflare(page) -> bool:
    return is_cloudflare(page.title())


def _wall_visible(page) -> bool:
    def vis(sel):
        try:
            return page.locator(sel).first.is_visible()
        except Exception:  # noqa: BLE001
            return False
    return vis(SELECTORS["hardsell_dialog"]) or vis(SELECTORS["login_modal"])


def dismiss_auth_wall(page) -> bool:
    """Escape closes the sign-in modal or hard-sell dialog. True if a wall is still there afterwards."""
    if not _wall_visible(page):
        return False
    page.keyboard.press("Escape")
    page.wait_for_timeout(800)
    return _wall_visible(page)


def _comp(salary_text: str, lo, hi) -> dict:
    """Pay fields for a post. A Glassdoor estimate goes to extra only."""
    if lo is None and hi is None:
        return {}
    if is_glassdoor_estimate(salary_text):
        return {"_extra": {"comp_estimate": {"min": lo, "max": hi, "text": salary_text}}}
    return {"comp_min": lo, "comp_max": hi, "comp_period": "year", "_extra": {"comp_text": salary_text}}


def _fresh_tab(page, url: str):
    """The one retry for a walled page: wait RETRY_WAIT s, open `url` once in a new tab of the same window.
    Returns the tab (the caller reads it, then closes it), or None if it could not be opened."""
    time.sleep(RETRY_WAIT)
    try:
        tab = page.context.new_page()
    except Exception:  # noqa: BLE001
        return None
    try:
        br.goto(tab, url, wait_until="load")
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


def _challenge_wait() -> float:
    return float(br.settings()["challenge_wait_s"])


def _wait_clear(page, limit: float) -> bool:
    """Wait up to `limit` s for a Cloudflare check to clear on its own. True once it has."""
    end = time.monotonic() + limit
    while True:
        try:
            if not _cloudflare(page):
                return True
        except Exception:  # noqa: BLE001 - the page is mid-navigation as the check resolves
            pass
        if time.monotonic() >= end:
            return False
        time.sleep(br.POLL)


def _cloudflare_cleared(page, where: str, *, retry: bool = True):
    """A Cloudflare check (served with 403, so this runs whatever the status). The owner doesn't clear
    Cloudflare checks (owner's call, 2026-12-13): wait up to [browser] challenge_wait_s for it to clear on
    its own; if it is still there, after RETRY_WAIT s open the URL once in a fresh tab and wait the same
    way (the bounded LinkedIn retry); still there: Blocked. Returns the page to read: `page`, or the fresh
    tab (the caller reads it, then closes it). `retry=False` for a tab that is already the retry."""
    if not _cloudflare(page):
        return page
    limit = _challenge_wait()
    _step(page, "cloudflare", where=where, url=page.url)
    print(f"[{SOURCE}] Cloudflare check on {where}: waiting up to {int(limit)} s for it to clear on its own",
          file=sys.stderr, flush=True)
    if _wait_clear(page, limit):
        _step(page, "cloudflare_cleared", where=where, how="waited")
        return page
    if retry:
        tab = _fresh_tab(page, page.url)
        if tab is not None:
            if _wait_clear(tab, limit):
                _step(page, "cloudflare_cleared", where=where, how="fresh tab")
                return tab
            _close(tab)
    _step(page, "cloudflare_blocked", where=where, url=page.url)
    raise Blocked(f"Cloudflare check on {where} did not clear (waited, then {'one fresh tab' if retry else 'no retry'})")


def _clear_cloudflare(page, where: str, *, retry: bool = True) -> None:
    """_cloudflare_cleared for the results tab, which the UI flow keeps using: if only the fresh tab got
    through, its clearance cookie is in the shared context, so the tab is closed and the results tab
    reloaded once; a check there again: Blocked."""
    got = _cloudflare_cleared(page, where, retry=retry)
    if got is page:
        return
    _close(got)
    page.reload(wait_until="load", timeout=30_000)
    if _cloudflare(page):
        _step(page, "cloudflare_blocked", where=where, url=page.url)
        raise Blocked(f"Cloudflare check on {where} back after the fresh tab got through")


def _read_detail(dp) -> dict:
    """Wait for the description, expand "show more", clear the sign-in wall, parse the job page."""
    from playwright.sync_api import TimeoutError as PWTimeout
    try:
        dp.wait_for_selector(f'{SELECTORS["job_description_content"]}, {SELECTORS["job_description_page"]}', timeout=3_000)
    except PWTimeout:
        pass
    more = dp.query_selector(SELECTORS["show_more"])
    if more:
        try:
            more.click(timeout=CLICK_TIMEOUT)
        except Exception:  # noqa: BLE001
            pass
        dp.wait_for_timeout(150)
    if dismiss_auth_wall(dp):
        if not br.wait_for_owner(dp, _wall_visible, SOURCE, "sign-in wall on a job page"):
            raise Blocked("sign-in wall not cleared")
        if dismiss_auth_wall(dp):
            raise Blocked("sign-in wall still there after the owner's turn")
    return parse_detail(dp.content())


def _detail(dp, href: str, referer: str) -> dict:
    """The job page. A 403/429 page that still carries the posting is read; a walled one gets one retry
    in a fresh tab, and if that is walled too the status is raised (Blocked)."""
    status_block = None
    try:
        br.goto(dp, href, timeout=8_000, referer=referer, retries=0)
    except Blocked as e:
        status_block = e
    src = _cloudflare_cleared(dp, "a job page")
    try:
        d = _read_detail(src)
    finally:
        if src is not dp:
            _close(src)
    if src is not dp:   # the fresh tab was the one retry; no second one for the status
        if d["has_description"]:
            d["served_status"] = "retried"
            return d
        raise status_block or Blocked("Cloudflare check on a job page: no posting after the fresh tab")
    if status_block is None or d["has_description"]:
        if status_block is not None:
            d["served_status"] = str(status_block).split()[0]
        return d
    tab = _fresh_tab(dp, href)
    if tab is not None:
        try:
            d = _read_detail(tab)
        finally:
            _close(tab)
        if d["has_description"]:
            d["served_status"] = "retried"
            return d
    raise status_block


def is_error_state(html: str) -> bool:
    """Glassdoor's "Zzzzzzzz... This page didn't load properly" state, with its "Try again" button."""
    s = br.soup(html)
    if any(b.get_text(strip=True).lower() == "try again" for b in s.select("button")):
        return True
    return bool(ERROR_TEXT.search(br.text_of(s.body) if s.body else ""))


def job_page_url(href: str, results_url: str | None) -> str:
    """The job page on the results page's host. Probe 2026-12-13: cards on www.glassdoor.ca linked to
    fr.glassdoor.ca (French pages, and the first one hit Cloudflare), so any Glassdoor host in the card
    link is replaced by the host the results came from (www.glassdoor.com if that isn't Glassdoor)."""
    r = urlsplit(results_url or "")
    base = f"{r.scheme}://{r.netloc}" if r.scheme and "glassdoor." in r.netloc else "https://www.glassdoor.com"
    u = urlsplit(urljoin(base + "/", href))
    if "glassdoor." not in u.netloc:
        return u.geturl()
    return f"{base}{u.path}" + (f"?{u.query}" if u.query else "")


def card_ids(html: str) -> list[str]:
    return [job_id(clean_job_url(c["href"])) for c in extract_cards(html) if c["href"]]


def _has_listings(html: str) -> bool:
    return not is_error_state(html) and br.soup(html).select_one(SELECTORS["job_listing"]) is not None


def pick_option(options: list[str], location: str) -> int | None:
    """Index of the suggestion matching the profile location: city and region ("Vancouver, BC" ->
    "Vancouver, BC (Canada)" before "Vancouver, WA"), else the first naming the city; None if none does."""
    parts = [x.strip().lower() for x in location.split(",") if x.strip()]
    if not parts:
        return None
    city, rest = parts[0], parts[1:]
    named = [i for i, o in enumerate(options) if city in o.lower()]
    for i in named:
        words = set(re.findall(r"[a-z]+", options[i].lower()))
        if all(r in words or r in options[i].lower() for r in rest):
            return i
    return named[0] if named else None


def location_applied(url: str, title: str, html: str, location: str) -> bool:
    """True if the results page names the location: the location span of the URL slug (SRCH_IL.a,b), the
    page title or the h1. Generic: the city (first part of the profile location) must appear."""
    city = location.split(",")[0].strip().lower()
    if not city:
        return False
    path = urlsplit(url or "").path.lower()
    m = re.search(r"/([^/]*)-srch_il\.(\d+),(\d+)", path)
    if m and city.replace(" ", "-") in m.group(1)[int(m.group(2)):int(m.group(3))]:
        return True
    h1 = br.soup(html).select_one(SELECTORS["heading"]) if html else None
    return city in (title or "").lower() or (h1 is not None and city in h1.get_text().lower())


def _query(url: str) -> dict:
    return parse_qs(urlsplit(url or "").query)


def _step(_tab, kind: str, **facts) -> None:
    """A hook for the probe (it logs each step and screenshots error states); nothing in a real run."""


def _ui(t: br.Tally, kind: str) -> None:
    """Count a UI click: each is a request to the site, reported in the notes like a navigation."""
    clicks = t.__dict__.setdefault("ui_clicks", {})
    clicks[kind] = clicks.get(kind, 0) + 1


def _clear_overlays(page) -> None:
    """Close what can cover the results: Escape (dropdowns, the job-alert modal), then a dialog's close
    button if one is still showing. Probe 2026-12-13: the "Never Miss an Opportunity" modal covered
    "Show more jobs" on page 3; a header dropdown was open when the "Date posted" click failed."""
    try:
        page.keyboard.press("Escape")
        page.wait_for_timeout(500)
    except Exception:  # noqa: BLE001
        pass
    try:
        page.locator(SELECTORS["modal_close"]).first.click(timeout=1_000)
        page.wait_for_timeout(300)
    except Exception:  # noqa: BLE001 - nothing to close
        pass


def _click(page, sel_key: str, t: br.Tally, nth: int = 0, *, retry: bool = False) -> bool:
    """Click a control. With `retry`: wait for it to be visible first, and on a failed click (covered,
    re-rendering) clear the overlays and try once more."""
    loc = page.locator(SELECTORS[sel_key]).nth(nth)
    for attempt in range(2 if retry else 1):
        if retry:
            try:
                loc.wait_for(state="visible", timeout=5_000)
            except Exception:  # noqa: BLE001 - the click below reports it
                pass
        try:
            loc.click(timeout=CLICK_TIMEOUT)
        except Exception as e:  # noqa: BLE001
            _step(page, "click_failed", control=sel_key, error=type(e).__name__, attempt=attempt + 1)
            if retry and attempt == 0:
                _clear_overlays(page)
                continue
            return False
        _ui(t, sel_key)
        return True
    return False


def _visible(page, sel_key: str) -> bool:
    try:
        return page.locator(SELECTORS[sel_key]).first.is_visible()
    except Exception:  # noqa: BLE001
        return False


def _settle(page, ready) -> str:
    """After a click: poll until `ready(html)` ("ok"), the error state ("error"), or SETTLE_S ("timeout")."""
    end = time.monotonic() + SETTLE_S
    while True:
        html = page.content()
        if is_error_state(html):
            return "error"
        if ready(html):
            return "ok"
        if time.monotonic() >= end:
            return "timeout"
        page.wait_for_timeout(500)


def _recover(sp, t: br.Tally, where: str) -> str:
    """The error state: after RETRY_WAIT s, click "Try again" once; if the error comes back, reload the
    current URL once in a fresh tab. Returns the HTML with listings, or raises Blocked."""
    _step(sp, "error_state", where=where, url=sp.url)
    time.sleep(RETRY_WAIT)
    if _click(sp, "try_again", t):
        _clear_cloudflare(sp, f"{where} after Try again")
        r = _settle(sp, _has_listings)
        _step(sp, "try_again", where=where, outcome=r)
        if r == "ok":
            t.notes.append("Glassdoor's error state cleared after Try again")
            return sp.content()
    url, html = sp.url, None
    tab = _fresh_tab(sp, url)
    if tab is not None:
        try:
            _clear_cloudflare(tab, f"{where} in a fresh tab", retry=False)
            r = _settle(tab, _has_listings)
            html = tab.content() if r == "ok" else None
        finally:
            _close(tab)
        _step(sp, "fresh_tab", where=where, outcome="ok" if html else "failed")
    if html is None:
        raise Blocked(f"Glassdoor error state ('didn't load properly') on {where}, after Try again and a fresh tab")
    t.notes.append("Glassdoor's error state cleared in a fresh tab")
    return html


def _listings(sp, t: br.Tally, where: str) -> str | None:
    """The current page's HTML if it has listings; the error state goes to _recover; otherwise None."""
    from playwright.sync_api import TimeoutError as PWTimeout
    try:
        sp.wait_for_selector(SELECTORS["job_listing"], timeout=15_000)
        return sp.content()
    except PWTimeout:
        pass
    if is_error_state(sp.content()):
        return _recover(sp, t, where)
    return None


def _results(sp, url: str, t: br.Tally) -> str | None:
    """Open a results URL: its HTML, or None when it has no listings. A 403/429 page with listings is read;
    a walled one (403/429, no listings) gets one retry in a fresh tab, then Blocked."""
    from playwright.sync_api import TimeoutError as PWTimeout
    status_block = None
    try:
        br.goto(sp, url, wait_until="load")
    except Blocked as e:
        status_block = e
    _clear_cloudflare(sp, "a results page")
    if status_block is None:
        return _listings(sp, t, "a results page")
    try:
        sp.wait_for_selector(SELECTORS["job_listing"], timeout=15_000)
        return sp.content()
    except PWTimeout:
        pass
    html = None
    tab = _fresh_tab(sp, url)
    if tab is not None:
        try:
            tab.wait_for_selector(SELECTORS["job_listing"], timeout=10_000)
            html = tab.content()
        except PWTimeout:
            pass
        finally:
            _close(tab)
    if html is None:
        raise status_block
    t.notes.append("a walled results page was read on retry in a fresh tab")
    return html


def _wait_load(page) -> None:
    try:
        page.wait_for_load_state("load", timeout=30_000)
    except Exception:  # noqa: BLE001 - a client-side search has no load event
        pass
    page.wait_for_timeout(500)


def _set_location(sp, location: str, t: br.Tally) -> tuple[bool, str | None]:
    """Type the location into the search form, pick the matching suggestion, submit. Returns (submitted,
    HTML with listings or None). Not submitted (no form): the caller keeps the page it had."""
    box = sp.locator(SELECTORS["location_input"]).first
    # wait for the box, and on a failed click clear the overlays and try once more: in the 2026-12-13 full
    # probe the box was on screen but a single 2 s click timed out on 2 of 17 searches
    if not _click(sp, "location_input", t, retry=True):
        _step(sp, "location_box_missing", error="click_failed")
        t.notes.append("Glassdoor's location box was not found; searched without setting the location")
        return False, None
    try:
        box.fill("")
        box.press_sequentially(location, delay=TYPE_DELAY)
    except Exception as e:  # noqa: BLE001
        _step(sp, "location_box_missing", error=type(e).__name__)
        t.notes.append("Glassdoor's location box was not found; searched without setting the location")
        return False, None
    options: list[str] = []
    try:
        sp.wait_for_selector(SELECTORS["suggestion"], timeout=SUGGEST_WAIT)
        options = [o.strip() for o in sp.locator(SELECTORS["suggestion"]).all_inner_texts()]
    except Exception:  # noqa: BLE001 - no suggestion list
        pass
    i = pick_option(options, location)
    _step(sp, "location_typed", text=location, options=options[:10], picked=options[i] if i is not None else None)
    if i is None:
        t.notes.append(f"no Glassdoor location suggestion matched '{location}'")
    else:   # keyboard, not a click: the list closed before a click landed (probe 2026-12-13)
        try:
            for _ in range(i + 1):
                box.press("ArrowDown")
            box.press("Enter")
            _ui(t, "suggestion")
        except Exception as e:  # noqa: BLE001
            _step(sp, "suggestion_key_failed", error=type(e).__name__)
        _wait_load(sp)
    if not location_applied(sp.url, sp.title(), sp.content(), location):   # Enter didn't search yet
        if not _click(sp, "search_button", t, retry=True):
            try:
                box.press("Enter")
                _ui(t, "search_button")
            except Exception:  # noqa: BLE001
                pass
        _wait_load(sp)
    _clear_cloudflare(sp, "the search with the location set")
    html = _listings(sp, t, "the search with the location set")
    _step(sp, "submitted", url=sp.url, title=sp.title(), listings=html is not None)
    return True, html


def _menu_pick(sp, chip: str, labels: tuple[str, ...], t: br.Tally) -> bool:
    for label in labels:
        try:
            sp.locator(f'[role="option"]:has-text("{label}"), button:has-text("{label}"), '
                       f'li:has-text("{label}")').first.click(timeout=CLICK_TIMEOUT)
        except Exception:  # noqa: BLE001
            continue
        _ui(t, f"{chip}_option")
        return True
    return False


def _chip(sp, chip: str, labels: tuple[str, ...], t: br.Tally) -> None:
    """Click a filter chip (waiting for it to show, clearing overlays and retrying once), then the first
    menu entry whose text matches one of `labels`. If no entry matched, the menu is opened once more."""
    for attempt in range(2 if labels else 1):
        if attempt:
            _clear_overlays(sp)
        if not _click(sp, chip, t, retry=True):
            return
        sp.wait_for_timeout(500)
        if not labels:
            break
        if _menu_pick(sp, chip, labels, t):
            break
        _step(sp, "chip_menu_empty", control=chip, attempt=attempt + 1)
    try:
        sp.wait_for_load_state("load", timeout=15_000)
    except Exception:  # noqa: BLE001
        pass
    _clear_cloudflare(sp, f"the {chip.replace('_', ' ')}")


def _open_search(sp, term: str, f: br.Filters, t: br.Tally) -> tuple[str | None, bool]:
    """Steps 1-3: the keyword URL, the location through the form, the date and remote chips.
    Returns (HTML with listings or None, whether the remote filter is verified)."""
    html = _results(sp, build_search_url(term, f, 0), t)
    _step(sp, "opened", url=sp.url, title=sp.title(), listings=html is not None)
    if f.location:
        here = location_applied(sp.url, sp.title(), html or sp.content(), f.location)
        if not here:
            submitted, got = _set_location(sp, f.location, t)
            if submitted:
                html = got
                here = location_applied(sp.url, sp.title(), html or sp.content(), f.location)
        if not here:
            path = urlsplit(sp.url or "").path[:90]
            t.notes.append(f"Glassdoor location '{f.location}' not verified (ended on {path}); "
                           f"the include rule filters the cards")
            _step(sp, "location_not_verified", location=f.location, url=sp.url)
        if html is None:   # careerindex: no listings for the location, search once without it
            t.notes.append(f"'{term}' had no listings for {f.location}; searched without the location")
            html = _results(sp, build_search_url(term, replace(f, location=None), 0), t)
    if html is None:
        return None, False
    if f.recency in RECENCY_MAP and "fromAge" not in _query(sp.url):
        _chip(sp, "date_chip", DATE_LABELS[f.recency], t)
        ok = "fromAge" in _query(sp.url)
        t.notes.append(f"date filter {'applied with' if ok else 'not verified after'} the Date posted chip")
        _step(sp, "date_chip", recency=f.recency, verified=ok, url=sp.url)
        html = _listings(sp, t, "the dated search") or html
    remote = not f.remote_only or "remoteWorkType" in _query(sp.url)
    if f.remote_only and not remote:
        _chip(sp, "remote_chip", (), t)
        remote = "remoteWorkType" in _query(sp.url)
        t.notes.append("remote filter " + ("applied with the Remote only chip" if remote else
                                           "not verified: cards judged by their own location"))
        _step(sp, "remote_chip", verified=remote, url=sp.url)
        html = _listings(sp, t, "the remote search") or html
    return html, remote


# --- the description: the side panel first, the job page if the panel read fails -----------------

def parse_panel(html: str) -> dict | None:
    """The side panel of a results page: description (first PANEL_DESCRIPTION match with text), and pay and
    rating from the panel's own box (the description's highest ancestor that holds no card, so a card's pay
    or rating is never taken). None if there is no description."""
    s = br.soup(html)
    desc = None
    for sel in PANEL_DESCRIPTION:
        el = s.select_one(sel)
        if el is not None and el.find_parent(attrs={"data-test": "jobListing"}) is None and br.text_of(el):
            desc = el
            break
    if desc is None:
        desc = _panel_fallback(s)
    if desc is None:
        return None
    box = desc
    for anc in desc.parents:
        if anc.name in ("body", "html", "[document]") or anc.select_one(CARD) is not None:
            break
        box = anc

    def first(sels):
        for sel in sels:
            el = box.select_one(sel)
            if el is not None and el.get_text(strip=True):
                return el.get_text().strip()
        return ""
    text = br.text_of(desc)
    pay = first(PANEL_PAY)
    lo, hi = parse_salary(pay)
    unavailable = any(p.search(text) for p in UNAVAILABLE)
    return {"text": text, "raw_text": None if unavailable else text, "salary_min": lo, "salary_max": hi,
            "salary_text": pay, "company_rating": parse_rating(first(PANEL_RATING)),
            "job_unavailable": unavailable, "has_description": True}


def _panel_fallback(s):
    """The description when no PANEL_DESCRIPTION selector matches: inside the panel (the header's highest
    ancestor that holds no card), the innermost block holding most of the panel's non-header text.
    None without a header or below PANEL_MIN_CHARS."""
    header = s.select_one(PANEL_HEADER)
    if header is None or header.find_parent(attrs={"data-test": "jobListing"}) is not None:
        return None
    box = header
    for anc in header.parents:
        if anc.name in ("body", "html", "[document]") or anc.select_one(CARD) is not None:
            break
        box = anc
    blocks = [el for el in box.find_all(["div", "section", "article"])
              if el is not header and el.find(attrs={"data-test": "job-details-header"}) is None
              and header not in el.parents and len(br.text_of(el)) >= PANEL_MIN_CHARS]
    if not blocks:
        return None
    longest = max(len(br.text_of(el)) for el in blocks)
    # innermost block that still holds at least 90% of the longest text: the description, not its wrappers
    good = [el for el in blocks if len(br.text_of(el)) >= 0.9 * longest]
    return max(good, key=lambda el: len(list(el.parents)))


class _Reads:
    """How descriptions were read in one run, and the panel texts already attributed to a job."""

    def __init__(self):
        self.via = {"panel": 0, "job_page": 0, "none": 0}
        self.misses = 0      # panel reads that failed
        self.hidden = 0      # hidden cards skipped
        self.seen_texts: set[str] = set()

    def use_panel(self) -> bool:
        return not (self.misses >= PANEL_GIVE_UP and self.via["panel"] == 0)

    def note(self) -> str:
        v = self.via
        return (f"descriptions: {v['panel']} from the side panel, {v['job_page']} from job pages, {v['none']} missing; "
                f"{self.hidden} hidden cards skipped")


def _reads(t: br.Tally) -> _Reads:
    return t.__dict__.setdefault("gd_reads", _Reads())


def _panel_text(page) -> str:
    p = parse_panel(page.content())
    return p["text"] if p else ""


def _read_panel(sp, jid: str, preselected: bool, rd: _Reads, t: br.Tally) -> tuple[dict | None, str]:
    """Click the card and read the side panel once it shows this job: its description must differ from the
    one shown before the click, unless the card is the one Glassdoor preselected (the first card of the
    search, whose panel text no other job has claimed). Then "Show more" (2 s) and read again.
    Returns (panel dict or None, outcome); the outcome is for the probe."""
    before = _panel_text(sp)
    shown = preselected and bool(before) and before not in rd.seen_texts
    card = sp.locator(CARD_BY_ID.format(id=jid)).first
    for attempt in range(2):   # one retry: a failed click costs a job page, which Glassdoor rate-limits
        try:
            if attempt:
                _clear_overlays(sp)
                card.wait_for(state="visible", timeout=CLICK_TIMEOUT)
            else:
                sp.keyboard.press("Escape")   # a dropdown or modal over the cards would take the click
            card.click(timeout=CLICK_TIMEOUT)
            break
        except Exception as e:  # noqa: BLE001
            if attempt:
                return None, f"click_failed: {type(e).__name__}"
    _ui(t, "card")
    end = time.monotonic() + PANEL_WAIT
    while True:
        sp.wait_for_timeout(250)
        if "/job-listing/" in urlsplit(sp.url or "").path:   # the click opened the job page in this tab
            try:
                sp.go_back(wait_until="load", timeout=30_000)
            except Exception:  # noqa: BLE001
                pass
            return None, "navigated"
        txt = _panel_text(sp)
        if txt and (txt != before or shown):
            break
        if time.monotonic() >= end:
            return None, "stale" if txt else "empty"
    rd.seen_texts.add(txt)
    try:
        sp.locator(SELECTORS["panel_show_more"]).first.click(timeout=CLICK_TIMEOUT)
        _ui(t, "panel_show_more")
        sp.wait_for_timeout(300)
    except Exception:  # noqa: BLE001 - a short description has no "Show more"
        pass
    p = parse_panel(sp.content())
    if p is None:
        return None, "lost_after_show_more"
    rd.seen_texts.add(p["text"])
    return p, "ok"


# --- hidden (decoy) cards, as Indeed -----------------------------------------------------------------
# Indeed's results carried cards a person never sees; reading one drew a Cloudflare 403. Each Glassdoor
# card's visibility is read from the live page; a card it reports hidden is not counted, stored or clicked.
# A card the script can't find (its ID read differently) is kept: unverified markup must not hide jobs.
VISIBILITY_JS = """() => {
  const out = {};
  for (const card of document.querySelectorAll('[data-test="jobListing"], li[data-jobid]')) {
    const a = card.querySelector('a[href*="jl="], a[href*="jobListingId="]');
    const m = a && (a.getAttribute('href') || '').match(/(?:jl|jobListingId)=(\\d+)/);
    const id = m ? m[1] : card.getAttribute('data-jobid');
    if (!id) continue;
    let why = '';
    for (let e = card; e && !why; e = e.parentElement) {
      const s = getComputedStyle(e);
      if (s.display === 'none') why = 'display:none';
      else if (s.visibility === 'hidden' || s.visibility === 'collapse') why = 'visibility:hidden';
      else if (parseFloat(s.opacity) === 0) why = 'opacity:0';
      else if (e.getAttribute('aria-hidden') === 'true') why = 'aria-hidden';
    }
    if (!why && card.checkVisibility && !card.checkVisibility({opacityProperty: true, visibilityProperty: true}))
      why = 'checkVisibility';
    if (!why) {
      const r = card.getBoundingClientRect();
      if (r.width < 2 || r.height < 2) why = 'zero-size';
      else if (r.right + window.scrollX <= 0 || r.bottom + window.scrollY <= 0) why = 'off-page';
    }
    if (!(id in out) || out[id]) out[id] = why;   // one visible card makes the job visible
  }
  return out;
}"""


def _card_visibility(page) -> dict | None:
    """{job ID: "" if visible, else why it is hidden}; None if it can't be read or found no cards."""
    try:
        v = page.evaluate(VISIBILITY_JS)
    except Exception:  # noqa: BLE001 - fakes, or a page mid-navigation
        return None
    return v if isinstance(v, dict) and v else None


def visible_cards(cards: list[dict], vis: dict | None) -> tuple[list[dict], list[dict]]:
    """(visible, hidden): hidden only when the page says why; a card missing from the reading is kept."""
    if vis is None:
        return cards, []
    return ([c for c in cards if vis.get(c["jid"], "") == ""], [c for c in cards if vis.get(c["jid"], "") != ""])


def _search(sp, dp, term: str, f: br.Filters, profile, t: br.Tally, run_id, signed_in: bool) -> None:
    html, remote = _open_search(sp, term, f, t)
    if html is None:
        return
    fl = f if remote else replace(f, work_types=tuple(w for w in f.work_types if w != "remote"))
    reported = 0
    seen: set[str] = set()       # job IDs already read in this search, across its pages
    limited: str | None = None   # set when a job page is walled: no more job pages, stop after this page
    rd = _reads(t)
    for n in range(br.page_limit(f, PAGE_SIZE, MAX_PAGES_SIGNED_IN if signed_in else MAX_PAGES)):
        if n:
            if not _visible(sp, "load_more"):
                break   # no "Show more jobs": the last page
            time.sleep(PAGE_DELAY)
            before = len(card_ids(html))
            if not _click(sp, "load_more", t, retry=True):
                break
            r = _settle(sp, lambda h: len(card_ids(h)) > before)
            _step(sp, "load_more", page=n + 1, outcome=r, cards_before=before)
            html = _recover(sp, t, f"'{term}' page {n + 1}") if r == "error" else sp.content()
        cards = []
        page_cards = extract_cards(html)
        first_id = (job_id(clean_job_url(page_cards[0]["href"])) if page_cards and page_cards[0]["href"] else None)
        for raw in page_cards:
            jid = job_id(clean_job_url(raw["href"])) if raw["href"] else None
            if jid is not None and jid in seen:
                continue   # read on an earlier page (or twice on this one)
            if jid is not None:
                seen.add(jid)
            cards.append({**raw, "jid": jid})
        cards, hidden = visible_cards(cards, _card_visibility(sp))
        if hidden:
            rd.hidden += len(hidden)
            _step(sp, "hidden_cards", page=n + 1, count=len(hidden), ids=[c["jid"] for c in hidden][:10])
        _step(sp, "page", page=n + 1, new_cards=len(cards),
              cards=[{"location": (c["location"] or "")[:50], "posted": c["posted_text"][:20]} for c in cards])
        if not cards:
            if n:
                t.notes.append(f"'{term}' page {n + 1} had no new jobs; paging stopped")
            break
        for raw in cards:
            if f.max_results and reported >= f.max_results:
                break
            if not raw["href"] or not raw["title"] or not raw["company"]:
                continue   # a selector miss, not a parse failure
            t.fetched += 1
            m = profile.include(raw["title"], br.location_string(raw["location"], fl))
            if not m.keep:
                t.drop(m)
                continue
            job_url = clean_job_url(raw["href"])
            jid = job_id(job_url)
            href = job_page_url(raw["href"], sp.url)
            lo, hi = parse_salary(raw["salary_text"])
            sal_text, rating = raw["salary_text"], parse_rating(raw["rating_text"])
            text = None
            if limited is None and not t.has_description(jid):
                d = None
                if rd.use_panel():
                    time.sleep(DELAY + random.random() * JITTER)
                    try:
                        d, how = _read_panel(sp, jid, n == 0 and jid == first_id, rd, t)
                    except Exception as e:  # noqa: BLE001
                        d, how = None, f"error: {type(e).__name__}"
                    _step(sp, "panel", jid=jid, outcome=how)
                    if d is not None:
                        rd.via["panel"] += 1
                    else:
                        rd.misses += 1
                if d is None:   # the job's own page, in the second tab
                    time.sleep(DELAY + random.random() * JITTER)
                    try:
                        d = _detail(dp, href, sp.url)
                    except Blocked as e:
                        # walled job page (after the one retry) or a check not cleared: no more job pages;
                        # the rest of this results page is saved from the cards alone, then the run stops.
                        limited, d = str(e), None
                    except Exception:  # noqa: BLE001 - careerindex: a failed detail keeps the card data
                        d = None
                    rd.via["job_page" if d and (d["raw_text"] or d["job_unavailable"]) else "none"] += 1
                if d and d["job_unavailable"]:
                    t.notes.append("closed jobs skipped")
                    continue
                if d:
                    text = d["raw_text"]
                    if d["salary_min"] is not None or d["salary_max"] is not None:
                        lo, hi, sal_text = d["salary_min"], d["salary_max"], d["salary_text"]
                    if d["company_rating"] is not None:
                        rating = d["company_rating"]
            comp = _comp(sal_text, lo, hi)
            extra = {"locations": [raw["location"]] if raw["location"] else [], **comp.pop("_extra", {}),
                     **ci.hints(raw["title"], text, yoe_text=text or raw["title"])}
            if rating is not None:
                extra["company_rating"] = rating
            t.save(jid, {"company": raw["company"], "title": raw["title"], "url": job_url, "apply_url": job_url,
                         "location_raw": br.location_string(raw["location"], fl),
                         "workplace": "remote" if fl.remote_only else None,
                         "posted_at": parse_posted_at(raw["posted_text"]), "description_text": text,
                         "scope": m.scope, "intents": list(m.intents), **comp, "extra": extra},
                   run_id=run_id, profile=profile)
            reported += 1
        if limited is not None:
            raise Blocked(f"{limited} on a job page; the rest of that results page was saved without descriptions")
        if f.max_results and reported >= f.max_results:
            break


def ui_note(t: br.Tally) -> str:
    clicks = t.__dict__.get("ui_clicks", {})
    return f"{sum(clicks.values())} UI clicks ({', '.join(f'{k} {v}' for k, v in sorted(clicks.items()))})" if clicks else ""


def fetch(profile, since, *, conn, run_id) -> dict:
    plan = br.searches(profile, SOURCE, since)
    t = br.Tally(conn, SOURCE)
    if not plan:
        return t.result("no search phrases in the profile")
    with br.Session(SOURCE, user_agent=UA, persistent=True) as s:
        sp, dp = s.context.new_page(), s.context.new_page()
        try:
            for term, f in plan:
                _search(sp, dp, term, f, profile, t, run_id, s.signed_in)
        except Blocked as e:
            conn.commit()
            clicks = ui_note(t)
            raise Blocked(f"{e}; {t.kept} posts kept and saved before stopping; {_reads(t).note()}"
                          + (f"; {clicks}" if clicks else "")) from e
    t.notes += [_reads(t).note(), ui_note(t)]
    return t.result(f"{len(plan)} searches, {'signed in' if s.signed_in else 'signed out'}")
