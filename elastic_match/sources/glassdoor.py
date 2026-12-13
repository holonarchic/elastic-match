"""Glassdoor job search in a visible Chromium (skill: source-browser-boards).
Ported from careerindex core/jobs/adapters/glassdoor/index.ts (decision 23); runtime in _browser.py.

Up to 3 result pages of about 30 cards (10 after `python -m elastic_match.sources._browser login glassdoor`),
following the "next" button. If the first page has no listings and the search had a location, it is
retried once without it. Each kept card's job page is opened in a second tab (2.5 s apart plus up to 1 s
of jitter) for the description, pay range and company rating; a closed or removed job is skipped.
A Cloudflare check or a sign-in wall pauses the run for the owner, then Blocked.

Pay: a range the employer gives goes to comp_min/comp_max (annualized as careerindex did, hourly x 2080).
Glassdoor's own "Est." figure is not stated by the posting, so it stays out of the comp columns
(non-negotiable: unstated fields stay null) and is kept in extra.comp_estimate.
"""
from __future__ import annotations

import random
from dataclasses import replace
import re
import time
from urllib.parse import parse_qs, urlencode, urlsplit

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
# No user-agent override: a hard-coded one went stale (Chrome 131/124 claimed while Chromium 160 ran,
# so the UA disagreed with the browser's own client hints). The visible Chromium sends its own, consistent UA.
UA = None

SELECTORS = {
    "job_listing": '[data-test="jobListing"]',
    "job_description_content": '[data-test="jobDescriptionContent"]',
    # standalone job page selectors (differ from the inline panel)
    "job_description_page": '[class*="JobDetails_jobDescription"], [class*="jobDescriptionContent"], '
                            '[id="JobDescriptionContainer"], [class*="desc"] .desc, .jobsearch-JobComponent-description',
    "show_more": '[data-test="show-more"], button[class*="ShowMore"], [class*="jobDescriptionContent"] button',
    "detail_salary": '[data-test="pay-range"]',
    "detail_salary_alt": '[data-test="salary-estimate"]',
    "detail_rating": '[data-test="rating-info"]',
    "pagination_next": '[data-test="pagination-next"]',
    "hardsell_dialog": '[data-test="hardsell-dialog"]',
    "login_modal": "#LoginModal",
}
RECENCY_MAP = {"day": "1", "week": "7", "month": "30"}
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
        return None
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
    raw = None
    for sel in [SELECTORS["job_description_content"], *(x.strip() for x in SELECTORS["job_description_page"].split(","))]:
        el = s.select_one(sel)
        if el is not None:
            raw = br.text_of(el) or None
            if raw:
                break
    if not raw:   # last resort: all the page's text
        raw = br.text_of(s.body) or None
    sal_el = s.select_one(SELECTORS["detail_salary"]) or s.select_one(SELECTORS["detail_salary_alt"])
    sal_text = sal_el.get_text().strip() if sal_el is not None else ""
    lo, hi = parse_salary(sal_text)
    r = s.select_one(SELECTORS["detail_rating"])
    unavailable = bool(raw) and any(p.search(raw) for p in UNAVAILABLE)
    return {"raw_text": None if unavailable else raw, "salary_min": lo, "salary_max": hi, "salary_text": sal_text,
            "company_rating": parse_rating(r.get_text() if r is not None else ""), "job_unavailable": unavailable}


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


def _detail(dp, href: str, referer: str) -> dict:
    from playwright.sync_api import TimeoutError as PWTimeout
    br.goto(dp, href, timeout=8_000, referer=referer, retries=0)
    try:
        dp.wait_for_selector(f'{SELECTORS["job_description_content"]}, {SELECTORS["job_description_page"]}', timeout=3_000)
    except PWTimeout:
        pass
    more = dp.query_selector(SELECTORS["show_more"])
    if more:
        try:
            more.click()
        except Exception:  # noqa: BLE001
            pass
        dp.wait_for_timeout(150)
    if dismiss_auth_wall(dp):
        if not br.wait_for_owner(dp, _wall_visible, SOURCE, "sign-in wall on a job page"):
            raise Blocked("sign-in wall not cleared")
        if dismiss_auth_wall(dp):
            raise Blocked("sign-in wall still there after the owner's turn")
    return parse_detail(dp.content())


def _search(sp, dp, term: str, f: br.Filters, profile, t: br.Tally, run_id, signed_in: bool) -> None:
    from playwright.sync_api import TimeoutError as PWTimeout
    reported = 0
    for n in range(br.page_limit(f, PAGE_SIZE, MAX_PAGES_SIGNED_IN if signed_in else MAX_PAGES)):
        br.goto(sp, build_search_url(term, f, n), wait_until="load")
        if _cloudflare(sp):
            if not br.wait_for_owner(sp, _cloudflare, SOURCE, "Cloudflare check"):
                raise Blocked("Cloudflare check not cleared")
            sp.reload(wait_until="load", timeout=30_000)
            if _cloudflare(sp):
                raise Blocked("Cloudflare check still there after the owner's turn")
        try:
            sp.wait_for_selector(SELECTORS["job_listing"], timeout=15_000)
        except PWTimeout:
            if n == 0 and f.location:   # careerindex: retry the first page once without the location
                t.notes.append(f"'{term}' had no listings for {f.location}; retried without the location")
                br.goto(sp, build_search_url(term, replace(f, location=None), 0), wait_until="load")
                try:
                    sp.wait_for_selector(SELECTORS["job_listing"], timeout=10_000)
                except PWTimeout:
                    break
            else:
                break
        cards = extract_cards(sp.content())
        if not cards:
            break
        for raw in cards:
            if f.max_results and reported >= f.max_results:
                return
            if not raw["href"] or not raw["title"] or not raw["company"]:
                continue   # a selector miss, not a parse failure
            t.fetched += 1
            m = profile.include(raw["title"], br.location_string(raw["location"], f))
            if not m.keep:
                t.drop(m)
                continue
            job_url = clean_job_url(raw["href"])
            jid = job_id(job_url)
            href = raw["href"] if raw["href"].startswith("http") else "https://www.glassdoor.com" + raw["href"]
            lo, hi = parse_salary(raw["salary_text"])
            sal_text, rating = raw["salary_text"], parse_rating(raw["rating_text"])
            text = None
            if not t.has_description(jid):
                try:
                    d = _detail(dp, href, sp.url)
                except Blocked:
                    raise
                except Exception:  # noqa: BLE001 - careerindex: a failed detail keeps the card data
                    d = None
                if d and d["job_unavailable"]:
                    t.notes.append("closed jobs skipped")
                    time.sleep(DELAY + random.random() * JITTER)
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
                         "location_raw": br.location_string(raw["location"], f),
                         "workplace": "remote" if f.remote_only else None,
                         "posted_at": parse_posted_at(raw["posted_text"]), "description_text": text,
                         "scope": m.scope, "intents": list(m.intents), **comp, "extra": extra},
                   run_id=run_id, profile=profile)
            reported += 1
            time.sleep(DELAY + random.random() * JITTER)
        try:
            disabled = sp.locator(SELECTORS["pagination_next"]).first.get_attribute("disabled", timeout=2_000)
        except Exception:  # noqa: BLE001 - no next button: last page
            disabled = "true"
        if disabled is not None:
            break
        time.sleep(PAGE_DELAY)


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
            raise Blocked(f"{e}; {t.kept} posts kept and saved before stopping") from e
    return t.result(f"{len(plan)} searches, {'signed in' if s.signed_in else 'signed out'}")
