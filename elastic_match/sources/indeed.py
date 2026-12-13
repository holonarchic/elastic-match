"""Indeed job search in a visible Chromium (skill: source-browser-boards).
Ported from careerindex core/jobs/adapters/indeed/index.ts (decision 23); runtime in _browser.py.

Signed out, Indeed shows one page (about 15 cards) per search; after
`python -m elastic_match.sources._browser login indeed` a run reads up to 10 pages.

Host routing: a country as the search location goes to that country's Indeed host (ca.indeed.com for
Canada) with no `l` param; a place ending in a Canadian province or territory ("Vancouver, BC",
"Toronto, Ontario") goes to ca.indeed.com and a US state to www.indeed.com, with the place as `l`.
Anything else goes to www.indeed.com. (www.indeed.com searching "Vancouver, BC" returned US jobs only.)

Cards are read from the page in one pass (title, company, location, a posting age if the card shows
one, and pay text into extra.comp_text); hidden decoy cards are skipped (see VISIBILITY_JS). Since
2026-12 the cards show no posting age, so posted_at stays empty: the search's fromage window bounds it. For each kept card, 3 s apart: the card is clicked and the side
panel's description is read once the panel's text has changed to that job's; if
the panel stays empty, the job's own page ({host}/viewjob?jk=) is opened in a second tab, 3 s later, and
read there. After PANEL_GIVE_UP empty panels in a run with none read, the click is skipped.
Blocks, as for LinkedIn: a page served with 403/429 whose content is present is read; one with no
content gets one retry in a fresh tab after RETRY_WAIT s (the owner's call, 2026-12-12, an exception to
"never retry harder"); walled again, the run stops. A walled job page stops further description requests:
the rest of that results page is saved from the card alone, then the run stops with Blocked (posts
already saved stay saved). A security check (results or job page) is not the owner's to clear (owner's
call, 2026-12-13): it gets up to [browser] challenge_wait_s to clear on its own, then the same one
fresh-tab retry, then Blocked. A sign-in wall on a results page pauses the run for the owner, then Blocked.
"""
from __future__ import annotations

import re
import sys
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
RETRY_WAIT = 10.0     # pause before the one fresh-tab retry of a walled page (owner's call, 2026-12-12)
CLICK_TIMEOUT = 5_000  # ms; a click an overlay intercepts fails fast instead of hanging 30 s
PANEL_WAIT = 8.0      # s for the side panel to show the clicked job
PANEL_GIVE_UP = 3     # empty panels in a run (none read yet) before cards go straight to the job page
# No user-agent override: a hard-coded one went stale (Chrome 131/124 claimed while Chromium 160 ran,
# so the UA disagreed with the browser's own client hints). The visible Chromium sends its own, consistent UA.
UA = None

SELECTORS = {
    "any_job_key": "[data-jk]",           # presence signal for loaded results
    "auth_wall_input": "#login-email-input",
}
# The description in the side panel and on the viewjob page, tried in order. Indeed's React Native Web
# layout (probe 2026-12-13) has no #jobDescriptionText; its generated css-*/r-* classes are never used.
DESCRIPTION_SELECTORS = (".simple-job-description-html", "#jobDescriptionText")
DATE_SELECTORS = ('[data-testid="myJobsStateDate"]', '[data-testid="post-age"]', '[data-testid*="date" i]', ".date", "span.result-link-bar-separator ~ span")
PAY_SELECTORS = ('[data-testid*="salary" i]', ".salary-snippet-container", ".estimated-salary",
                 '[data-testid="attribute_snippet_testid"]')
# A posting age anywhere in a card's text, when no date element matched ("Active 3 days ago" is the
# employer's activity, not the posting date).
AGE_IN_TEXT = re.compile(r"\b(just posted|posted today|(?<!active )\d+\+?\s+(?:day|week|month)s?\s+ago)\b", re.I)
PAY_IN_TEXT = re.compile(r"[$€£]\s?\d")
CARD_CONTAINERS = ['#mosaic-provider-jobcards ul > li', '[data-testid="jobsearch-ResultsList"] li', '.resultsList li',
                   'li:has(a[data-jk])']
RECENCY_MAP = {"day": "1", "week": "7", "month": "30"}
CHALLENGE_SELECTOR = "#challenge-form, #challenge-running, #challenge-stage"   # Cloudflare's interstitial
CHALLENGE_TITLES = ("just a moment", "security check", "verify you are human", "additional verification required",
                    "hcaptcha")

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
CA_REGIONS = {
    "ab", "bc", "mb", "nb", "nl", "ns", "nt", "nu", "on", "pe", "qc", "sk", "yt",
    "alberta", "british columbia", "manitoba", "new brunswick", "newfoundland and labrador", "newfoundland",
    "nova scotia", "northwest territories", "nunavut", "ontario", "prince edward island", "pei", "quebec",
    "québec", "saskatchewan", "yukon",
}
US_STATES = {
    "al", "ak", "az", "ar", "ca", "co", "ct", "de", "fl", "ga", "hi", "id", "il", "in", "ia", "ks", "ky", "la",
    "me", "md", "ma", "mi", "mn", "ms", "mo", "mt", "ne", "nv", "nh", "nj", "nm", "ny", "nc", "nd", "oh", "ok",
    "or", "pa", "ri", "sc", "sd", "tn", "tx", "ut", "vt", "va", "wa", "wv", "wi", "wy", "dc",
    "alabama", "alaska", "arizona", "arkansas", "california", "colorado", "connecticut", "delaware", "florida",
    "georgia", "hawaii", "idaho", "illinois", "indiana", "iowa", "kansas", "kentucky", "louisiana", "maine",
    "maryland", "massachusetts", "michigan", "minnesota", "mississippi", "missouri", "montana", "nebraska",
    "nevada", "new hampshire", "new jersey", "new mexico", "new york", "north carolina", "north dakota", "ohio",
    "oklahoma", "oregon", "pennsylvania", "rhode island", "south carolina", "south dakota", "tennessee", "texas",
    "utah", "vermont", "virginia", "washington", "west virginia", "wisconsin", "wyoming", "district of columbia",
}


def _region_host(part: str) -> str | None:
    k = part.strip().lower()
    if k in COUNTRY_HOSTS:
        return COUNTRY_HOSTS[k]
    if k in CA_REGIONS:
        return "ca.indeed.com"
    if k in US_STATES:
        return "www.indeed.com"
    return None


def resolve_host_and_location(location: str | None) -> tuple[str, str | None]:
    """(host, `l` param). A bare country -> its host and no `l`. Otherwise the last comma part that names a
    country, Canadian province/territory or US state picks the host ("Vancouver, BC" -> ca.indeed.com),
    then a trailing two-letter code ("Vancouver BC"); the place stays the `l` param. Unknown -> www."""
    if not location or not location.strip():
        return "www.indeed.com", None
    loc = location.strip()
    host = COUNTRY_HOSTS.get(loc.lower())
    if host:
        return host, None
    parts = [p for p in loc.split(",") if p.strip()]
    for part in reversed(parts):
        host = _region_host(part)
        if host:
            return host, loc
    last = parts[-1].split() if parts else []
    if len(last) > 1 and re.fullmatch(r"[A-Z]{2}", last[-1]):
        host = _region_host(last[-1])
        if host:
            return host, loc
    return "www.indeed.com", loc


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


def job_page_url(host: str, jk: str) -> str:
    """The job's own page on the search's host (the stored url stays www, the canonical one)."""
    return f"https://{host}/viewjob?jk={jk}"


def parse_posted_at(text: str) -> str | None:
    """"Just posted"/"Today" -> today; "30+ days ago" (too vague) and unknown text -> None."""
    t = (text or "").strip().lower()
    if t in ("just posted", "today", "posted today"):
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
        date_el = first(li, *DATE_SELECTORS)
        pay_el = next((el for sel in PAY_SELECTORS for el in li.select(sel)
                       if PAY_IN_TEXT.search(el.get_text(" "))), None)
        jk = link.get("data-jk") if link is not None else None
        title_t = title.get_text().strip() if title is not None else None
        company_t = company.get_text().strip() if company is not None else None
        if not jk or not title_t or not company_t:
            continue
        posted = parse_posted_at(date_el.get_text(" ").strip()) if date_el is not None else None
        if posted is None:
            m = AGE_IN_TEXT.search(li.get_text(" "))
            posted = parse_posted_at(m.group(1)) if m else None
        out.append({"jk": jk, "href": clean_job_url(jk), "title": title_t, "company": company_t,
                    "location": loc.get_text().strip() if loc is not None else "", "posted_at": posted,
                    **({"pay": " ".join(pay_el.get_text(" ").split())} if pay_el is not None else {})})
    return out


def parse_inline_detail(html: str) -> dict:
    """The description: the first of DESCRIPTION_SELECTORS with text."""
    s = br.soup(html)
    for sel in DESCRIPTION_SELECTORS:
        txt = br.text_of(s.select_one(sel))
        if txt:
            return {"raw_text": txt}
    return {"raw_text": None}


def is_auth_wall(url: str, html: str) -> bool:
    return "/account/" in (url or "") or br.soup(html).select_one(SELECTORS["auth_wall_input"]) is not None


def is_challenge(title: str, html: str) -> bool:
    t = (title or "").lower()
    return any(w in t for w in CHALLENGE_TITLES) or br.soup(html).select_one(CHALLENGE_SELECTOR) is not None


def _walled(page) -> bool:
    return is_auth_wall(page.url, page.content())


def _challenged(page) -> bool:
    return is_challenge(page.title(), page.content())


def _check_clears(page, what: str) -> bool:
    """A security check (Cloudflare) is left to clear on its own: poll up to [browser] challenge_wait_s.
    The owner doesn't clear checks (owner's call, 2026-12-13), so nothing here asks them to."""
    limit = float(br.settings()["challenge_wait_s"])
    print(f"[{SOURCE}] security check on {what}: waiting up to {int(limit)} s for it to clear on its own",
          file=sys.stderr, flush=True)
    end = time.monotonic() + limit
    while time.monotonic() < end:
        time.sleep(br.POLL)
        try:
            if not _challenged(page):
                return True
        except Exception:  # noqa: BLE001 - the page is mid-navigation (the check reloading to the target)
            continue
    return False


def _close(tab) -> None:
    try:
        tab.close()
    except Exception:  # noqa: BLE001
        pass


def _fresh_tab(page, url: str, wait_until: str = "domcontentloaded"):
    """The owner's retry for a walled page: wait RETRY_WAIT s, open `url` once in a new tab of the same
    window. Returns the tab (the caller reads it, then closes it), or None if it could not be opened."""
    time.sleep(RETRY_WAIT)
    try:
        tab = page.context.new_page()
    except Exception:  # noqa: BLE001
        return None
    try:
        br.goto(tab, url, wait_until=wait_until)
    except Blocked:
        pass   # the status alone is not the verdict: the caller checks the content
    except Exception:  # noqa: BLE001
        _close(tab)
        return None
    return tab


# --- the description: side panel first, the job page if the panel stays empty --------------------

def _frames(page) -> list:
    """The page's frames, main frame first (an older layout put the panel in iframe#vjs-container-iframe)."""
    try:
        return list(page.frames) or [page]
    except Exception:  # noqa: BLE001 - fakes and closed pages
        return [page]


def _panel_text(page) -> str:
    for fr in _frames(page):
        for sel in DESCRIPTION_SELECTORS:
            try:
                el = fr.query_selector(sel)
                txt = el.inner_text().strip() if el is not None else ""
            except Exception:  # noqa: BLE001 - a frame went away mid-read
                txt = ""
            if txt:
                return txt
    return ""


def _read_panel(page, jk: str) -> dict:
    """Click the card and read the side panel once it shows this job: its text must differ from what the
    panel held before the click (Indeed preselects a job, and may put vjk= in the URL before the panel
    reloads), unless the URL already named this job (vjk={jk}) before the click. An unchanged panel is
    "stale": the caller reads the job page instead. {"text": str | None, "step": ...}; the step is for probes."""
    link = page.query_selector(f'a[data-jk="{jk}"]')
    if link is None:
        return {"text": None, "step": "no_link"}
    before = _panel_text(page)
    shown = f"vjk={jk}" in (page.url or "")   # the panel already shows this job
    try:
        page.keyboard.press("Escape")   # a popover over the cards would take the click
        link.click(timeout=CLICK_TIMEOUT)
    except Exception as e:  # noqa: BLE001
        return {"text": None, "step": f"click_failed: {type(e).__name__}"}
    end = time.monotonic() + PANEL_WAIT
    txt = ""
    while True:
        page.wait_for_timeout(250)
        txt = _panel_text(page)
        url = page.url or ""
        if "/viewjob" in url or "/rc/clk" in url:   # the click navigated instead of opening the panel
            return {"text": txt or None, "step": "navigated"}
        if txt and (txt != before or shown):
            page.wait_for_timeout(300)   # let the panel finish rendering
            return {"text": _panel_text(page) or txt, "step": "ok"}
        if time.monotonic() >= end:
            break
    return {"text": None, "step": "stale" if txt else "empty"}


def _read_job_page(page) -> str | None:
    try:
        page.wait_for_selector(", ".join(DESCRIPTION_SELECTORS), timeout=8_000)
    except Exception:  # noqa: BLE001 - read what is there
        pass
    return parse_inline_detail(page.content())["raw_text"]


def _job_page(dp, url: str) -> str | None:
    """The viewjob page in the detail tab. A 403/429 whose description is there is read. A security check
    gets up to challenge_wait_s to clear on its own. A check that stays, or a 403/429 with no description,
    gets one retry in a fresh tab after RETRY_WAIT s, then Blocked. A sign-in wall on a 200 page is
    Blocked (no more description requests). A 200 page with no description (an expired job) -> None."""
    host = url.split("/")[2]
    status_block = None
    try:
        br.goto(dp, url)
    except Blocked as e:
        status_block = e
    if _challenged(dp) and not _check_clears(dp, f"a job page on {host}"):
        status_block = Blocked(f"security check on {host} still there after the wait and one retry")
    else:
        raw = _read_job_page(dp)
        if raw:
            return raw
        if status_block is None:
            if _walled(dp):
                raise Blocked(f"sign-in wall on {host}")
            return None
    tab = _fresh_tab(dp, url)
    if tab is not None:
        try:
            raw = _read_job_page(tab)
        finally:
            _close(tab)
        if raw:
            return raw
    raise status_block


class _Details:
    """The job-page tab (opened on first use) and how each description was read, for one run."""

    def __init__(self, sp):
        self.sp, self._dp = sp, None
        self.via = {"panel": 0, "job_page": 0, "none": 0}
        self.panel_misses = 0
        self.hidden = 0   # decoy cards skipped

    def dp(self):
        if self._dp is None:
            self._dp = self.sp.context.new_page()
        return self._dp

    def close(self) -> None:
        if self._dp is not None:
            _close(self._dp)

    def note(self) -> str:
        v = self.via
        return (f"descriptions: {v['panel']} from the side panel, {v['job_page']} from the job page, {v['none']} missing; "
                f"{self.hidden} hidden cards skipped")


def _description(rp, d: _Details, host: str, jk: str) -> str | None:
    """Panel first (3 s after the previous request), then the job page (3 s later) if the panel is empty."""
    if not (d.panel_misses >= PANEL_GIVE_UP and d.via["panel"] == 0):
        time.sleep(DELAY)
        txt = _read_panel(rp, jk)["text"]
        if txt:
            d.via["panel"] += 1
            return txt
        d.panel_misses += 1
    time.sleep(DELAY)
    raw = _job_page(d.dp(), job_page_url(host, jk))
    d.via["job_page" if raw else "none"] += 1
    return raw


# --- hidden (decoy) cards ---------------------------------------------------------------------------
# Indeed's results carry cards a person never sees, with made-up job keys (full probe 2026-12-13: six
# such keys, each a shuffle of all 16 hex digits). Their click times out, their viewjob page 404s, and
# opening one drew a Cloudflare 403. Each card's visibility is read from the live page; a hidden card is
# not counted, stored, clicked or opened.
VISIBILITY_JS = """() => {
  const list = document.querySelector('#mosaic-provider-jobcards, [data-testid="jobsearch-ResultsList"], .resultsList');
  const out = {};
  for (const a of document.querySelectorAll('a[data-jk]')) {
    const jk = a.getAttribute('data-jk');
    const card = a.closest('li') || a;
    let why = '';
    for (let e = a; e && !why; e = e.parentElement) {
      const s = getComputedStyle(e);
      if (s.display === 'none') why = 'display:none';
      else if (s.visibility === 'hidden' || s.visibility === 'collapse') why = 'visibility:hidden';
      else if (parseFloat(s.opacity) === 0) why = 'opacity:0';
      else if (e.getAttribute('aria-hidden') === 'true') why = 'aria-hidden';
    }
    if (!why && a.checkVisibility && !a.checkVisibility({opacityProperty: true, visibilityProperty: true}))
      why = 'checkVisibility';
    if (!why) {
      const r = card.getBoundingClientRect(), l = a.getBoundingClientRect();
      if (r.width < 2 || r.height < 2 || l.width < 2 || l.height < 2) why = 'zero-size';
      else if (r.right + window.scrollX <= 0 || r.bottom + window.scrollY <= 0) why = 'off-page';
      else if (list && !list.contains(a)) why = 'outside-results-list';
    }
    if (!(jk in out) || out[jk]) out[jk] = why;   // one visible link makes the job visible
  }
  return out;
}"""


def _card_visibility(page) -> dict | None:
    """{jk: "" if visible, else why it is hidden} from the live page; None if it can't be read."""
    try:
        v = page.evaluate(VISIBILITY_JS)
    except Exception:  # noqa: BLE001 - fakes, or a page mid-navigation
        return None
    return v if isinstance(v, dict) else None


def visible_cards(cards: list[dict], vis: dict | None) -> tuple[list[dict], list[dict]]:
    """(visible, hidden). A card missing from the live page counts as hidden; no reading keeps all."""
    if vis is None:
        return cards, []
    shown = [c for c in cards if vis.get(c["jk"]) == ""]
    return shown, [c for c in cards if vis.get(c["jk"]) != ""]


# --- results pages -----------------------------------------------------------------------------

def _results_page(sp, url: str, n: int, t: br.Tally):
    """Open a results page. Returns (tab to click on, html), or (None, None) when there are no results.
    The tab is `sp`, or a fresh tab after a walled page's one retry (the caller closes it)."""
    from playwright.sync_api import TimeoutError as PWTimeout

    def go():
        try:
            br.goto(sp, url, wait_until="load")
        except Blocked as e:   # the status alone is not the verdict: the content is
            return e
        return None

    status_block = go()
    if _challenged(sp) and not _check_clears(sp, f"results page {n}"):
        # a check that stays: the same bounded retry as a walled page (owner's call, 2026-12-13)
        return _retry_results(sp, url, t, Blocked(f"security check on results page {n} still there after "
                                                  "the wait and one retry"))
    if _walled(sp):
        if not br.wait_for_owner(sp, _walled, SOURCE, f"sign-in wall on results page {n}"):
            raise Blocked("sign-in wall not cleared")
        sp.wait_for_timeout(1000)
        if _walled(sp):
            raise Blocked("sign-in wall still there after the owner's turn")
    try:
        sp.wait_for_selector(SELECTORS["any_job_key"], timeout=15_000)
        return sp, sp.content()
    except PWTimeout:
        if status_block is None:
            return None, None
    return _retry_results(sp, url, t, status_block)   # a 403/429 with no results behind it


def _retry_results(sp, url: str, t: br.Tally, block: Blocked):
    """One retry of a walled results page in a fresh tab after RETRY_WAIT s; results there -> (tab, html),
    otherwise `block` is raised."""
    from playwright.sync_api import TimeoutError as PWTimeout
    tab = _fresh_tab(sp, url, wait_until="load")
    if tab is not None:
        try:
            tab.wait_for_selector(SELECTORS["any_job_key"], timeout=15_000)
            t.notes.append("a walled results page was read on retry in a fresh tab")
            return tab, tab.content()
        except PWTimeout:
            _close(tab)
    raise block


def _search(sp, term: str, f: br.Filters, profile, t: br.Tally, run_id, signed_in: bool,
            details: _Details | None = None) -> None:
    host, _ = resolve_host_and_location(f.location)
    d = details or _Details(sp)
    reported = 0
    limited: str | None = None   # set by a walled job page: no more description requests
    try:
        for n in range(br.page_limit(f, PAGE_SIZE, MAX_PAGES_SIGNED_IN if signed_in else MAX_PAGES)):
            rp, html = _results_page(sp, build_search_url(term, f, n * PAGE_SIZE), n, t)
            if html is None:
                t.notes.append(f"no results for '{term}' (page {n})")
                break
            cards = extract_cards(html)
            shown, hidden = visible_cards(cards, _card_visibility(rp))
            d.hidden += len(hidden)
            full = False
            try:
                for card in shown:
                    if f.max_results and reported >= f.max_results:
                        full = True
                        break
                    t.fetched += 1
                    m = profile.include(card["title"], br.location_string(card["location"], f))
                    if not m.keep:
                        t.drop(m)
                        continue
                    raw = None
                    if limited is None and not t.has_description(card["jk"]):
                        try:
                            raw = _description(rp, d, host, card["jk"])
                        except Blocked as e:
                            limited = str(e)
                        except Exception:  # noqa: BLE001 - careerindex: a failed detail keeps the card data
                            raw = None
                    t.save(card["jk"], {"company": card["company"], "title": card["title"], "url": card["href"],
                                        "apply_url": card["href"],
                                        "location_raw": br.location_string(card["location"], f),
                                        "workplace": "remote" if f.remote_only else None,
                                        "posted_at": card["posted_at"], "description_text": raw, "scope": m.scope,
                                        "intents": list(m.intents),
                                        "extra": {"locations": [card["location"]] if card["location"] else [],
                                                  **({"comp_text": card["pay"]} if card.get("pay") else {}),
                                                  **ci.hints(card["title"], raw)}},
                           run_id=run_id, profile=profile)
                    reported += 1
            finally:
                if rp is not sp:
                    _close(rp)
            if limited is not None:   # also when max_results was reached on this page
                raise Blocked(f"{limited} on a job page; the rest of that results page was saved without descriptions")
            if full or not cards:
                break
    finally:
        if details is None:
            d.close()


def fetch(profile, since, *, conn, run_id) -> dict:
    plan = br.searches(profile, SOURCE, since)
    t = br.Tally(conn, SOURCE)
    if not plan:
        return t.result("no search phrases in the profile")
    with br.Session(SOURCE, user_agent=UA, persistent=True) as s:
        sp = s.context.new_page()
        d = _Details(sp)
        try:
            for term, f in plan:
                _search(sp, term, f, profile, t, run_id, s.signed_in, d)
        except Blocked as e:
            conn.commit()
            raise Blocked(f"{e}; {t.kept} posts kept and saved before stopping; {d.note()}") from e
        finally:
            d.close()
    return t.result(f"{len(plan)} searches, {'signed in' if s.signed_in else 'signed out (1 page each)'}; {d.note()}")
