"""hnhiring.com month pages of HN "Who is hiring?" posts (skill: source-hnhiring).
Ported from careerindex core/jobs/adapters/hnhiring/index.ts (decision 23).

Browser route (2026-12-13): plain HTTP gets BunnyCDN's "Bunny Shield" JS challenge (HTTP 403, title
"Establishing a secure connection ...") on every path, while a visible Chromium loads the site at once. So
a run opens a visible Chromium (runtime in _browser.py, Chromium's own user agent), reads the homepage's
newest /month-yyyy link (/freelancer/... months are skipped), opens that month page ~3 s later, and reads
every `ul.jobs > li` in one page-JS pass that returns trimmed fields only. The Bunny Shield page (known by
its title; the real pages carry the shield script too) gets the challenge wait to clear on its own (the
owner doesn't clear these checks), then one retry in a fresh tab after RETRY_WAIT s, then Blocked. A
403/429 page without the site's content is Blocked.

The first text line of a post body is "Company | Role | Location | ..."; "SEEKING" posts are skipped. (The
li's own first innerText line is the HN username, so the body is read, not the li.) Posts older than the
cutoff (`since`, or the profile's `recency`) are skipped. Each post gets a synthetic URL, the month page
plus a company-role fragment, which is also its ID. The first body link that isn't on ycombinator.com or
hnhiring.com gives extra.resolved_domain.

The plain-HTTP path (`session_factory`) is kept for offline tests and in case the shield is lifted; the
pipeline (elastic_match.fetch) calls fetch without it, so production runs use the browser.

Different place from hn_whoishiring (the HN Algolia API; decision 22).
"""
from __future__ import annotations

import re
import sys
import time
from datetime import datetime
from urllib.parse import urlsplit

from bs4 import NavigableString
from bs4.element import Comment

from elastic_match.sources import Blocked, SchemaChanged
from elastic_match.sources import _browser as br
from elastic_match.sources import _careerindex as ci

SOURCE = "hnhiring"
ACCESS = "browser"
BASE_URL = "https://hnhiring.com"
MAX_RESULTS = 100        # careerindex's default cap; the profile's max_results overrides it
DELAY = 3.0
RETRY_WAIT = 10.0   # pause before the one fresh-tab retry of a Bunny Shield page (owner's call, 2026-12-13)
TIMEOUT = 30
HTTP_UA = {"User-Agent": "elastic-match/0.1"}   # plain-HTTP path only
UA = None   # browser: no override; Chromium sends its own UA, consistent with its client hints
MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
          "november", "december"]
NOT_POSTING_HOSTS = ("ycombinator.com", "hnhiring.com")

# hrefs of every link on the page, as written (relative or absolute)
LINKS_JS = "() => Array.from(document.querySelectorAll('a[href]')).map(a => a.getAttribute('href'))"

# One pass over the month page: trimmed fields per li, never raw HTML. Tolerant until a run pins the markup:
# the careerindex selectors first (.user a, .type-info, .body), then looser fallbacks.
ITEMS_JS = r"""
() => {
 // innerText of a hidden li (li.job.hidden, display:none) loses its line breaks; rebuild them from the DOM
 const txt = el => {
  if (el.getClientRects().length) return el.innerText;
  let out = '';
  const walk = n => {
   if (n.nodeType === 3) { out += n.textContent; return; }
   if (n.nodeType !== 1) return;
   const block = /^(P|DIV|BR|LI|UL|OL|PRE|H[1-6])$/.test(n.tagName);
   if (block) out += '\n';
   n.childNodes.forEach(walk);
   if (block) out += '\n';
  };
  walk(el);
  return out;
 };
 return Array.from(document.querySelectorAll('ul.jobs > li')).map(li => {
  const q = s => li.querySelector(s);
  const userEl = q('.user a') || q('a[href*="user?id="]');
  const user = userEl ? userEl.textContent.trim() : '';
  const whenEl = q('.type-info') || q('time') || q('.age');
  const when = whenEl ? whenEl.textContent.trim() : '';
  const body = q('.body');
  let first = '';
  if (body) {
    for (const n of body.childNodes) {
      if (n.nodeType === 3 && n.textContent.trim()) { first = n.textContent.trim(); break; }
      if (n.nodeType === 1) break;
    }
  }
  const scope = body || li;
  const lines = txt(scope).split('\n').map(x => x.trim()).filter(x => x && x !== user && x !== when);
  if (!first && lines.length && lines[0].includes('|')) first = lines[0];
  if (!first && !body) first = lines.find(x => x.includes('|')) || '';
  return {cls: li.className, has_body: !!body, has_user: !!user, when: when.slice(0, 60),
          first: first.slice(0, 500), text: lines.join('\n').slice(0, 20000),
          hidden: !li.getClientRects().length,
          links: Array.from(scope.querySelectorAll('a[href]')).map(a => a.href).slice(0, 30)};
 });
}
"""

# For the probe: the child structure of the first 3 li (tag, class, 120 chars of text), two levels deep.
STRUCTURE_JS = r"""
() => {
  const redact = el => {   // no HN usernames or email addresses in the dump
    const c = el.cloneNode(true);
    c.querySelectorAll('.user a, a[href*="user?id="]').forEach(a => { a.textContent = '<user>'; });
    if (c.matches && c.matches('.user a, a[href*="user?id="]')) c.textContent = '<user>';
    return (c.textContent || '').replace(/[\w.+-]+@[\w-]+(\.[\w-]+)+/g, '<email>')
      .trim().replace(/\s+/g, ' ').slice(0, 120);
  };
  const desc = (el, depth) => Array.from(el.children).slice(0, 12).map(c => ({
    tag: c.tagName.toLowerCase(), cls: c.className && c.className.baseVal === undefined ? c.className : '',
    text: redact(c),
    ...(depth > 1 && c.children.length ? {children: desc(c, depth - 1)} : {})}));
  return Array.from(document.querySelectorAll('ul.jobs > li')).slice(0, 3)
    .map(li => ({cls: li.className, children: desc(li, 2)}));
}
"""


def recency_cutoff_date(recency: str, now: datetime | None = None) -> str:
    return ci.ago(1, "month", now) if recency == "month" else ci.ago(1 if recency == "day" else 7, "day", now)


def parse_first_line(raw: str) -> dict:
    parts = [s.strip() for s in raw.split("|") if s.strip()]
    if not parts:
        return {"company": "", "title": raw.strip(), "location": ""}
    return {"company": parts[0], "title": parts[1] if len(parts) > 1 else "",
            "location": parts[2] if len(parts) > 2 else "", "rest": parts[2:]}


DATE_FORMATS = ("%Y-%m-%d", "%b %d, %Y", "%B %d, %Y", "%d %b %Y", "%d %B %Y")


def parse_relative_time(text: str, now: datetime | None = None) -> str:
    """The post's date. hnhiring shows "about 16 hours ago" for the last day and an absolute date
    ("2026-12-11") after that (probe 2026-12-13); both are read. "3 days ago" -> 3 days back, "a day" /
    "an hour" count as 1, years count too; unknown text -> today."""
    raw = (text or "").strip()
    m = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", raw)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    for fmt in DATE_FORMATS[1:]:
        try:
            return datetime.strptime(re.sub(r"\s+", " ", raw.replace(".", "")), fmt).date().isoformat()
        except ValueError:
            pass
    if raw.lower() == "yesterday":
        return ci.ago(1, "day", now)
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


def _domain(hrefs) -> str | None:
    for href in hrefs:
        host = urlsplit(href or "").hostname
        if host and not any(h in host for h in NOT_POSTING_HOSTS):
            return re.sub(r"^www\.", "", host)
    return None


# "Who wants to be hired?" template lines, which also turn up in the hiring thread (probe 2026-12-13)
SEEKER_LABELS = re.compile(r"^\s*(location|remote|willing to relocate|technologies|r[ée]sum[ée]|cv|email|contact)"
                           r"\s*(/\s*cv\s*)?:", re.I | re.M)


def is_seeker(first: str, text: str = "") -> bool:
    """A job seeker's post, not a hiring one: "SEEKING | ...", a first line opening with "Location:" or
    "Contact:", "seeking" in a first line with no "|", or no "|" and two or more seeker-template labels."""
    line = (first or "").strip().split("\n")[0].strip()
    if line.split("|")[0].strip().upper() == "SEEKING":
        return True
    if re.match(r"(location|contact)\s*:", line, re.I):
        return True
    if "|" in line:
        return False
    if re.search(r"\bseeking\b", line, re.I):
        return True
    head = "\n".join([first or "", *(text or "").split("\n")[:8]])
    return len({m.group(1).lower() for m in SEEKER_LABELS.finditer(head)}) >= 2


def _post(first: str, raw_text: str, hrefs, when: str, page_url: str, now: datetime | None,
          skipped: dict | None = None) -> dict | None:
    """One post from its body's first line, text, links and date; None for a seeker post or no header
    (counted in `skipped` under "seeker" / "no_header")."""
    first = (first or "").strip()
    if is_seeker(first, raw_text):
        if skipped is not None:
            skipped["seeker"] = skipped.get("seeker", 0) + 1
        return None
    fl = parse_first_line(first)
    company, title = fl["company"], fl["title"]
    if not company:
        if skipped is not None:
            skipped["no_header"] = skipped.get("no_header", 0) + 1
        return None
    frag = slugify(f"{company}-{title}")
    combined = f"{title} {raw_text}"
    return {"url": f"{page_url}#{frag}" if frag else page_url, "company": company, "title": title or company,
            "location": fl["location"], "location_text": " | ".join(fl.get("rest", [])),
            "resolved_domain": _domain(hrefs), "posted_at": parse_relative_time(when, now), "raw_text": raw_text,
            "hints": ci.hints(title, raw_text, yoe_text=combined, tech_text=combined)}


def parse_postings(html: str, page_url: str, now: datetime | None = None) -> list[dict]:
    """Every post on a month page fetched by plain HTTP (ul.jobs li.job also matches li.job.hidden)."""
    out = []
    for li in br.soup(html).select("ul.jobs li.job"):
        user = li.select_one("div.user.green > a")
        rel = li.select_one("span.type-info")
        body = li.select_one("div.body")
        if user is None or not user.get_text().strip() or rel is None or not rel.get_text().strip() or body is None:
            continue
        first = next((str(c) for c in body.contents if isinstance(c, NavigableString) and not isinstance(c, Comment)), "")
        p = _post(first, body.get_text().strip(), [a["href"] for a in body.select("a[href]")], rel.get_text(),
                  page_url, now)
        if p:
            out.append(p)
    return out


def posts_from_items(items: list[dict], page_url: str, now: datetime | None = None,
                     skipped: dict | None = None) -> list[dict]:
    """Every post from ITEMS_JS's trimmed li fields (browser path)."""
    out = []
    for it in items or []:
        p = _post(it.get("first", ""), (it.get("text") or "").strip(), it.get("links") or [], it.get("when", ""),
                  page_url, now, skipped)
        if p:
            out.append(p)
    return out


def _get(http, url: str) -> str:
    r = http.get(url, headers=HTTP_UA, timeout=TIMEOUT)
    if r.status_code in (403, 429):
        raise Blocked(f"{r.status_code} from {url.split('/')[2]}")
    r.raise_for_status()
    return r.text


def newest_month(hrefs) -> str | None:
    """The newest "/month-yyyy" link ("december-2026"); /freelancer/... and other paths don't count."""
    best = None
    for h in hrefs or []:
        h = re.sub(r"^https?://(www\.)?hnhiring\.com", "", (h or "").strip()).rstrip("/")
        m = re.fullmatch(r"/([a-z]+)-(\d{4})", h)
        if m and m.group(1) in MONTHS:
            key = (int(m.group(2)), MONTHS.index(m.group(1)))
            if best is None or key > best[0]:
                best = (key, f"{m.group(1)}-{m.group(2)}")
    return best[1] if best else None


def month_slug(home_html: str) -> str | None:
    return newest_month(a["href"] for a in br.soup(home_html).select("a[href]"))


def _store(posts: list[dict], profile, cutoff, cap, t: br.Tally, run_id) -> None:
    for p in posts:
        if t.kept >= cap:
            t.notes.append(f"stopped at max_results {cap}")
            break
        if cutoff and p["posted_at"] < cutoff:   # newest first (probe 2026-12-13), but the whole month is one
            continue                             # page already read, so skipping costs nothing and needs no order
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


# --- browser path ------------------------------------------------------------------------------

def is_challenge(title: str) -> bool:
    """The Bunny Shield challenge page itself, by its title. Not by "bunny-shield" in the HTML: the real,
    loaded pages carry the shield script too (probe run 2, 2026-12-13, was a false positive on that)."""
    return "establishing a secure connection" in (title or "").lower()


def _challenged(page) -> bool:
    return is_challenge(page.title())


def _home_content(page) -> bool:
    return newest_month(page.evaluate(LINKS_JS)) is not None


def _month_content(page) -> bool:
    return page.query_selector("ul.jobs > li") is not None


def _has_content(page, check) -> bool:
    try:
        return bool(check(page))
    except Exception:  # noqa: BLE001 - mid-navigation
        return False


def _wait_to_clear(page, what: str) -> bool:
    """Wait up to the challenge wait for the Bunny Shield page to clear on its own (its JS usually does).
    The owner doesn't clear these checks (decision 2026-12-13), so nothing here asks them to."""
    limit = float(br.settings()["challenge_wait_s"])
    print(f"[{SOURCE}] Bunny Shield check on the {what}; waiting up to {int(limit)} s for it to clear on its own",
          file=sys.stderr, flush=True)
    end = time.monotonic() + limit
    while time.monotonic() < end:
        time.sleep(br.POLL)
        try:
            if not _challenged(page):
                page.wait_for_timeout(1000)
                return not _challenged(page)
        except Exception:  # noqa: BLE001 - mid-navigation while the challenge redirects
            continue
    return False


def _fresh_tab(page, url: str):
    """The one retry (owner's call, 2026-12-13, as in linkedin.py): wait RETRY_WAIT s, open `url` in a new
    tab of the same window. Returns the tab, or None if it could not be opened."""
    time.sleep(RETRY_WAIT)
    try:
        tab = page.context.new_page()
    except Exception:  # noqa: BLE001
        return None
    try:
        br.goto(tab, url)
    except Blocked:
        pass   # the status alone is not the verdict: the caller checks the page
    except Exception:  # noqa: BLE001
        _close(tab)
        return None
    return tab


def _close(tab) -> None:
    try:
        tab.close()
    except Exception:  # noqa: BLE001
        pass


def _open(page, url: str, what: str, content):
    """Navigate; returns the tab to read from. A 403/429 is Blocked only when the page lacks the site's
    content (`content(page)` is false); a 403/429 page that carries it is read. The Bunny Shield page (by
    title): wait for it to clear on its own; if it stays, one retry in a fresh tab after RETRY_WAIT s (given
    the same wait), then Blocked. This retry is an exception to "never retry harder", the owner's call."""
    status_block = None
    try:
        br.goto(page, url)
    except Blocked as e:
        status_block = e
    if not _challenged(page):
        if status_block is not None and not _has_content(page, content):
            raise status_block
        return page
    if _wait_to_clear(page, what) and _has_content(page, content):
        return page
    tab = _fresh_tab(page, url)
    if tab is not None:
        if (not _challenged(tab) or _wait_to_clear(tab, what)) and _has_content(tab, content):
            _close(page)
            return tab
        _close(tab)
    raise Blocked(f"Bunny Shield check on the {what} did not clear (waited, then one fresh-tab retry)")


def _read_items(page) -> list[dict]:
    return page.evaluate(ITEMS_JS)


def _fetch_browser(profile, cutoff, cap, t: br.Tally, run_id, conn) -> str:
    from playwright.sync_api import TimeoutError as PWTimeout
    with br.Session(SOURCE, user_agent=UA) as s:
        page = s.context.new_page()
        try:
            page = _open(page, BASE_URL, "homepage", _home_content)
            slug = newest_month(page.evaluate(LINKS_JS))
            if not slug:
                raise SchemaChanged("no /month-yyyy link on the hnhiring.com homepage")
            page_url = f"{BASE_URL}/{slug}"
            time.sleep(DELAY)
            page = _open(page, page_url, "month page", _month_content)
            try:
                page.wait_for_selector("ul.jobs > li", timeout=15_000)
            except PWTimeout:
                raise SchemaChanged(f"no ul.jobs list on {page_url}") from None
            items = _read_items(page)
            skipped: dict = {}
            posts = posts_from_items(items, page_url, skipped=skipped)
            if skipped:
                t.notes.append(", ".join(f"{n} {k.replace('_', ' ')} skipped" for k, n in sorted(skipped.items())))
            _store(posts, profile, cutoff, cap, t, run_id)
        except Blocked as e:
            conn.commit()
            raise Blocked(f"{e}; {t.kept} posts kept and saved before stopping") from e
    return f"month {slug}, {len(items)} items"


# --- plain-HTTP path (tests; or if the shield is lifted) ----------------------------------------

def _fetch_http(http, profile, cutoff, cap, t: br.Tally, run_id) -> str:
    slug = month_slug(_get(http, BASE_URL))
    if not slug:
        raise SchemaChanged("no month link on the hnhiring.com homepage")
    page_url = f"{BASE_URL}/{slug}"
    time.sleep(DELAY)
    html = _get(http, page_url)
    if br.soup(html).select_one("ul.jobs") is None:
        raise SchemaChanged(f"no ul.jobs list on {page_url}")
    _store(parse_postings(html, page_url), profile, cutoff, cap, t, run_id)
    return f"month {slug}"


def fetch(profile, since, *, conn, run_id, session_factory=None) -> dict:
    s = profile.sources().get(SOURCE, {})
    cap = s.get("max_results", MAX_RESULTS)
    cutoff = recency_cutoff_date(s["recency"]) if s.get("recency") else (since[:10] if since else None)
    t = br.Tally(conn, SOURCE)
    if session_factory is not None:
        return t.result(_fetch_http(session_factory(), profile, cutoff, cap, t, run_id))
    return t.result(_fetch_browser(profile, cutoff, cap, t, run_id, conn))
