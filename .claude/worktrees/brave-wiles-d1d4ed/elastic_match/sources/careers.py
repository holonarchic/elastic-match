"""Careers-page watcher (skill: source-careers): employer career pages that aren't on a board API we fetch.

Pages live in the registry's `boards` table with ats = "careers" and board_key = the normalized URL
(host + path + sorted query, no scheme), so they get the registry's pinning and health tracking;
watcher state (full URL, page hash, seen job links, conditional-GET validators, blocks) is in the
`careers_pages` side table. Add pages with `python -m elastic_match.registry add URL --careers` or
`python -m elastic_match.registry seed-careers` (config/careers_pages.toml).

Each poll fetches the page once and extracts posts in this order of preference:
  1. schema.org JobPosting JSON-LD on the page itself (or an ItemList of job URLs);
  2. embedded boards of a recognised ATS (`registry.board_of`): the board goes to the registry
     (discovery, decision 7) and the ATS source fetches it, so its links are not handled here.
     Links into an ATS we have no passed fetcher for are treated like the employer's own links;
  3. job-looking links diffed against the last poll: each NEW link's page is fetched once; a
     JobPosting JSON-LD there makes a post, otherwise the trimmed text is saved with
     db.save_raw_page for the posting-extractor fallback (counted as needs_extraction).
An unchanged page (304, or the same hash of its job signals) costs one request: its known posts
just get last_seen_at refreshed. The include rule runs on every post with a title and a location;
posts missing either go to needs_extraction, never dropped. A link whose anchor text reads as a
job title that fails the role rule is dropped before its page is fetched (decision 8, slug mode).

Generic only (decision 12): no per-company parsers, no role or place words. Polite: requests go
one at a time, DELAY seconds apart per host, with a generic UA, and robots.txt Disallow is honoured
for every path fetched. A 403/429/challenge page stops that host for the run and marks the page
blocked (it is skipped until the owner re-adds it); never retried harder. Blocked is raised when
every page polled was blocked.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
import tomllib
from datetime import date
from html import unescape
from html.parser import HTMLParser
from urllib import robotparser
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import requests

from elastic_match import db, registry
from elastic_match.search_map import CONFIG
from elastic_match.sources import Blocked
from elastic_match.sources._board_api import location_string

SOURCE = "careers"
ACCESS = "code"
DELAY = 3.0
TIMEOUT = 30
UA_TOKEN = "elastic-match"
UA = {"User-Agent": "Mozilla/5.0 (compatible; elastic-match/0.1)", "Accept-Language": "en"}
MAX_DETAILS = 25        # new job pages fetched per watched page per poll; the rest wait for the next poll
MAX_LINKS = 2000        # job keys remembered per page
MAX_TEXT = 20000        # chars of trimmed text kept for posting-extractor
SEED_FILE = CONFIG / "careers_pages.toml"


class _Missing(Exception):
    pass


class _Disallowed(Exception):
    pass


class _HostBlocked(Exception):
    pass


# --- URLs ------------------------------------------------------------------------------------

_DROP_Q = re.compile(r"^(utm_\w+|gclid|fbclid|msclkid|_hs\w+|ref|referrer|source|src|trk|lang|locale)$", re.I)


def normalize_url(url: str) -> str:
    """https://www.Acme.com/careers/?utm_x=1#top -> www.acme.com/careers (the careers board_key)."""
    u = url.strip()
    if "://" not in u:
        u = "https://" + u
    p = urlsplit(u)
    path = re.sub(r"/{2,}", "/", p.path).rstrip("/")
    q = urlencode(sorted((k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if not _DROP_Q.match(k)))
    return p.netloc.lower() + path + (f"?{q}" if q else "")


def _canon(url: str) -> str:
    """Absolute job URL without fragment or tracking params: the job key and source_job_id."""
    p = urlsplit(url)
    q = urlencode([(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if not _DROP_Q.match(k)])
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path.rstrip("/") or "/", q, ""))


def _host(url: str) -> str:
    return urlsplit(url).netloc.lower()


# --- registry side (used by `python -m elastic_match.registry add --careers` / `seed-careers`) -------

def add_page(conn, url: str, *, company: str | None = None, source: str = "manual", pinned: bool = True) -> bool:
    """Register a careers page (boards row + careers_pages row). Re-adding clears a block. True if new."""
    key = normalize_url(url)
    full = url.strip() if "://" in url else "https://" + url.strip()
    new = registry.upsert_board(conn, SOURCE, key, company=company, source=source, pinned=pinned)
    conn.execute("INSERT INTO careers_pages (board_id, url) VALUES (?, ?) ON CONFLICT(board_id) DO UPDATE SET "
                 "url = excluded.url, blocked_at = NULL, blocked_reason = NULL", (f"{SOURCE}:{key}", full))
    return new


def seed(conn, path=None) -> dict:
    """Load the curated page list (config/careers_pages.toml: [[pages]] company, url)."""
    with open(path or SEED_FILE, "rb") as f:
        pages = tomllib.load(f).get("pages", [])
    new = 0
    for p in pages:
        new += add_page(conn, p["url"], company=p.get("company"), source="seed", pinned=True)
    conn.commit()
    return {"stage": "seed_careers", "pages": len(pages), "new": new}


# --- HTML ------------------------------------------------------------------------------------

class _Page(HTMLParser):
    """One pass over a page: title, anchors, embed srcs, JSON-LD blocks and visible text."""
    SKIP = {"script", "style", "noscript", "svg", "template"}
    CHROME = {"nav", "header", "footer"}
    BLOCK = {"p", "div", "br", "li", "tr", "section", "article", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol",
             "table", "dd", "dt"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title, self.anchors, self.srcs, self.ld = "", [], [], []
        self.text: list[str] = []
        self._skip = self._chrome = 0
        self._in_title = False
        self._ld: list[str] | None = None
        self._a: list | None = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "script":
            t = unescape(a.get("type") or "").lower()
            if "ld+json" in t:
                self._ld = []
            if a.get("src"):
                self.srcs.append(a["src"])
        if tag in self.SKIP:
            self._skip += 1
        elif tag in self.CHROME:
            self._chrome += 1
        elif tag == "title":
            self._in_title = True
        elif tag == "a" and a.get("href"):
            self._a = [a["href"], []]
        elif tag in ("iframe", "embed", "object", "form"):
            v = a.get("src") or a.get("data") or a.get("action")
            if v:
                self.srcs.append(v)
        if tag in self.BLOCK:
            self.text.append("\n")
        if self._a is not None and tag != "a":
            self._a[1].append(" ")       # <div>Title</div><span>Place</span> must not read as "TitlePlace"

    def handle_endtag(self, tag):
        if tag == "script" and self._ld is not None:
            self.ld.append("".join(self._ld))
            self._ld = None
        if tag in self.SKIP:
            self._skip = max(0, self._skip - 1)
        elif tag in self.CHROME:
            self._chrome = max(0, self._chrome - 1)
        elif tag == "title":
            self._in_title = False
        elif tag == "a" and self._a is not None:
            self.anchors.append((self._a[0], " ".join("".join(self._a[1]).split())))
            self._a = None
        if tag in self.BLOCK:
            self.text.append("\n")
        if self._a is not None:
            self._a[1].append(" ")

    def handle_data(self, data):
        if self._ld is not None:
            self._ld.append(data)
            return
        if self._skip:
            return
        if self._in_title:
            self.title += data
        if self._a is not None:
            self._a[1].append(data)
        if not self._chrome:
            self.text.append(data)

    def visible_text(self) -> str:
        lines = (" ".join(x.split()) for x in "".join(self.text).replace("\xa0", " ").split("\n"))
        return "\n".join(x for x in lines if x)[:MAX_TEXT]


def parse_html(html: str) -> _Page:
    p = _Page()
    try:
        p.feed(html)
        p.close()
    except Exception:   # noqa: BLE001 - a broken page still yields what was parsed
        pass
    return p


_CHALLENGE_TITLE = re.compile(r"just a moment|attention required|are you a robot|captcha|access denied|"
                              r"verify(ing)? you are human|security check|request blocked|pardon our interruption", re.I)
_CHALLENGE_BODY = re.compile(r"cf_chl_opt|cf-chl-widget|/cdn-cgi/challenge-platform/h/|px-captcha|_Incapsula_Resource|"
                             r"captcha-delivery\.com|hcaptcha\.com/1/api|challenges\.cloudflare\.com/turnstile", re.I)


def is_challenge(status: int, html: str) -> bool:
    if status in (403, 429):
        return True
    head = html[:30000]
    m = re.search(r"<title[^>]*>(.*?)</title>", head, re.I | re.S)
    if m and _CHALLENGE_TITLE.search(m.group(1)):
        return True
    return bool(_CHALLENGE_BODY.search(head)) and (status == 503 or len(html) < 60000)


# --- JSON-LD ---------------------------------------------------------------------------------

def _loads(blob: str):
    s = blob.strip()
    s = re.sub(r"^\s*(<!--|//\s*<!\[CDATA\[|<!\[CDATA\[)", "", s)
    s = re.sub(r"(-->|//\s*\]\]>|\]\]>)\s*$", "", s).strip()
    for txt in (s, unescape(s)):
        try:
            return json.loads(txt, strict=False)
        except ValueError:
            continue
    return None


def _types(d: dict) -> set[str]:
    t = d.get("@type")
    return {str(x).split("/")[-1] for x in (t if isinstance(t, list) else [t]) if x}


def jsonld_items(blobs: list[str]) -> tuple[list[dict], list[str]]:
    """JSON-LD blocks -> (JobPosting objects, job URLs listed in an ItemList without full postings)."""
    jobs, urls = [], []

    def walk(o, in_list=False):
        if isinstance(o, list):
            for x in o:
                walk(x, in_list)
        elif isinstance(o, dict):
            ts = _types(o)
            if "JobPosting" in ts:
                jobs.append(o)
                return
            if in_list and "ListItem" in ts and isinstance(o.get("url"), str) and not isinstance(o.get("item"), dict):
                urls.append(o["url"])
            for k in ("@graph", "itemListElement", "item", "mainEntity", "hasPart"):
                if k in o:
                    walk(o[k], in_list or "ItemList" in ts or k == "itemListElement")

    for b in blobs:
        walk(_loads(b))
    return jobs, urls


def _text(v) -> str | None:
    if v is None:
        return None
    if isinstance(v, dict):
        v = v.get("name") or v.get("value") or v.get("@value")
    if isinstance(v, list):
        v = ", ".join(t for t in (_text(x) for x in v) if t)
    s = " ".join(unescape(str(v)).split()) if v is not None else ""
    return s or None


def _address(a) -> str | None:
    if isinstance(a, str):
        return _text(a)
    if not isinstance(a, dict):
        return None
    parts = [_text(a.get(k)) for k in ("addressLocality", "addressRegion", "addressCountry")]
    return ", ".join(dict.fromkeys(p for p in parts if p)) or _text(a.get("name"))


def _as_list(v) -> list:
    return v if isinstance(v, list) else [v] if v else []


def _expired(valid_through) -> bool:
    try:
        return date.fromisoformat(str(valid_through)[:10]) < date.today()
    except ValueError:
        return False


def parse_jobposting(j: dict, *, company: str | None, page_url: str) -> tuple[str, dict, list[str], bool]:
    """JobPosting -> (job key, fields, location strings, remote flag). Only what the posting states."""
    locs = []
    for place in _as_list(j.get("jobLocation")):
        if isinstance(place, dict):
            locs.append(_address(place.get("address")) or _text(place.get("name")))
        else:
            locs.append(_text(place))
    locs = [x for x in dict.fromkeys(locs) if x]
    remote = any("TELECOMMUTE" in str(t).upper() for t in _as_list(j.get("jobLocationType")))
    req = [_text(r) for r in _as_list(j.get("applicantLocationRequirements"))]
    org = j.get("hiringOrganization")
    url = j.get("url") if isinstance(j.get("url"), str) else None
    url = _canon(urljoin(page_url, url)) if url else None
    ident = j.get("identifier")
    ident = _text(ident.get("value") if isinstance(ident, dict) else ident)
    f = {"company": _text(org) or company, "title": _text(j.get("title")), "url": url or page_url,
         "apply_url": url or page_url, "ats": SOURCE, "posted_at": _text(j.get("datePosted")),
         "description_text": j.get("description") if isinstance(j.get("description"), str) else None,
         "workplace": "remote" if remote else None}
    sal = j.get("baseSalary") or j.get("estimatedSalary")
    sal = sal[0] if isinstance(sal, list) and sal else sal
    extra = {"locations": locs}
    if isinstance(sal, dict):
        v = sal.get("value")
        if isinstance(v, dict):
            f.update(comp_min=v.get("minValue") or v.get("value"), comp_max=v.get("maxValue") or v.get("value"),
                     comp_period=_text(v.get("unitText")))
        elif isinstance(v, (int, float, str)):
            f.update(comp_min=v, comp_max=v)
        f["currency"] = _text(sal.get("currency"))
        if isinstance(f.get("comp_period"), str):
            f["comp_period"] = f["comp_period"].lower()
    if [r for r in req if r]:
        extra["remote_countries"] = [r for r in req if r]
    if j.get("validThrough"):
        extra["valid_through"] = _text(j.get("validThrough"))
    f["extra"] = extra
    if url:
        key = url
    else:
        tag = ident or hashlib.sha1(f"{f['title']}|{locs}".encode()).hexdigest()[:12]
        key = f"{_canon(page_url)}#{tag}"
    return key, f, locs, remote


# --- links and embeds ------------------------------------------------------------------------

_JOB_PATH = re.compile(r"/(jobs?|careers?|positions?|openings?|vacanc(y|ies)|postings?|requisitions?|"
                       r"opportunit(y|ies)|roles?|job-?details?|stellen|emplois?|offres?)(/|$|-)", re.I)
_JOB_Q = re.compile(r"^(gh_jid|job_?id|jid|jobreq|req(uisition)?_?id|posting_?id|job|position_?id|vacancy_?id|id)$", re.I)
_NOT_JOB = re.compile(r"/(search|category|categories|teams?|departments?|locations?|benefits|life|culture|"
                      r"students?|university|faq|blog|news|events?|privacy|terms|login|sign-?in|sign-?up|alerts?|"
                      r"talent-?(community|network)|saved|how-we-hire|our-process|perks|values|diversity|"
                      r"internships?)/?$|/(life|working|why|meet|inside|about|our|how|join)-[^/]*/?$", re.I)
_FILE = re.compile(r"\.(pdf|docx?|jpe?g|png|gif|svg|webp|mp4|zip|css|js|xml|rss)$", re.I)
_GENERIC_ANCHOR = re.compile(r"^(apply( now)?|learn more|read more|view( (job|role|position|details|opening))?|"
                             r"details|more|see (job|details|more)|open|job details|view all.*|see all.*|careers?|jobs?|"
                             r"next|previous|\d+|›|»|→)$", re.I)
_URL_IN_TEXT = re.compile(r"https?://[^\s\"'<>\\)]+")
_ATS_JUNK_KEYS = {"cdn", "static", "assets", "images", "img", "media", "embed", "api", "www", "app", "help", "support"}


def _route_url(u: str) -> str:
    """Rewrite ATS embed/API URLs into the board URL form registry.board_of reads."""
    u = re.sub(r"(greenhouse\.io/embed/job_board)/js\?", r"\1?", u, flags=re.I)
    u = re.sub(r"api\.lever\.co/v0/postings/", "jobs.lever.co/", u, flags=re.I)
    u = re.sub(r"api\.ashbyhq\.com/posting-api/job-board/", "jobs.ashbyhq.com/", u, flags=re.I)
    return u


def ats_board(url: str) -> tuple[str, str] | None:
    b = registry.board_of(_route_url(url))
    if b is None or b[0] == SOURCE or b[1].split("/")[0].lower() in _ATS_JUNK_KEYS:
        return None
    return b


def fetched_ats() -> set[str]:
    """ATSs with a passed fetcher of their own: their boards are routed, never link-diffed here."""
    from elastic_match.fetch import has_fetcher, registry as sources_registry
    return {name for name, meta in sources_registry().items() if isinstance(meta, dict)
            and meta.get("status") == "passed" and name != SOURCE and has_fetcher(name)}


def is_job_link(url: str, page_url: str) -> bool:
    p, hub = urlsplit(url), urlsplit(page_url)
    if p.scheme not in ("http", "https") or _FILE.search(p.path):
        return False
    path = p.path.rstrip("/")
    if p.netloc.lower() == hub.netloc.lower() and path == hub.path.rstrip("/") and not p.query:
        return False
    q_job = any(_JOB_Q.match(k) and v for k, v in parse_qsl(p.query))
    if q_job and (_JOB_PATH.search(path + "/") or "gh_jid" in p.query.lower()):
        return True
    if _NOT_JOB.search(path) or re.search(r"[?&](page|p|offset|start|sort|filter|q)=", "?" + p.query, re.I):
        return False
    m = _JOB_PATH.search(path + "/")
    if not m:
        return False
    tail = path[m.end() - 1:].strip("/-")
    if not tail:
        return False
    last = path.rsplit("/", 1)[-1]
    return bool(re.search(r"\d", last) or last.count("-") >= 2 or tail.count("/") >= 1)


def _ats_job_link(url: str) -> bool:
    """A link into an ATS we don't fetch that points at one job, not at the board itself."""
    segs = [x for x in urlsplit(url).path.split("/") if x]
    return len(segs) >= 2 and bool(re.search(r"\d", segs[-1]) or segs[-1].count("-") >= 2)


def analyse(html: str, page_url: str, fetched: set[str] | None = None) -> dict:
    """Pure page analysis: JSON-LD postings, recognised ATS boards (all go to the registry; links into
    a `fetched` ATS are left to that source), and candidate job links {url: anchor text}."""
    fetched = fetched_ats() if fetched is None else fetched
    pg = parse_html(html)
    jobs, list_urls = jsonld_items(pg.ld)
    boards: set[tuple[str, str]] = set()
    raw_urls = {unescape(u).replace("\\/", "/") for u in _URL_IN_TEXT.findall(html.replace("\\/", "/"))}
    for u in list(raw_urls) + [urljoin(page_url, s) for s in pg.srcs]:
        b = ats_board(u)
        if b:
            boards.add(b)
    links: dict[str, str] = {}
    for href, text in pg.anchors + [(u, "") for u in list_urls]:
        if href.startswith(("mailto:", "tel:", "javascript:", "#")):
            continue
        u = urljoin(page_url, unescape(href))
        b = ats_board(u)
        if b:
            boards.add(b)
            if b[0] in fetched:
                continue
        if (b and _ats_job_link(u)) or (not b and is_job_link(u, page_url)):
            k = _canon(u)
            if not links.get(k):
                links[k] = text
            if len(links) >= MAX_LINKS:
                break
    return {"title": " ".join(pg.title.split()), "jobs": jobs, "boards": sorted(boards), "links": links,
            "text": pg.visible_text()}


def signal_hash(a: dict) -> str:
    sig = json.dumps([sorted(json.dumps(j, sort_keys=True, default=str) for j in a["jobs"]), a["boards"],
                      sorted(a["links"])], default=str)
    return hashlib.sha1(sig.encode()).hexdigest()[:16]


def looks_like_title(text: str) -> bool:
    words = text.split()
    return 2 <= len(words) <= 14 and len(text) <= 120 and not _GENERIC_ANCHOR.match(text.strip())


# --- HTTP ------------------------------------------------------------------------------------

class _Http:
    """One request at a time, DELAY apart per host, robots.txt honoured, blocks fail closed per host."""

    def __init__(self, session):
        self.s = session
        self.last: dict[str, float] = {}
        self.robots: dict[str, robotparser.RobotFileParser | None] = {}
        self.blocked: dict[str, str] = {}
        self.requests = 0

    def _wait(self, host):
        dt = time.monotonic() - self.last.get(host, -1e9)
        if dt < DELAY:
            time.sleep(DELAY - dt)
        self.last[host] = time.monotonic()

    def _raw(self, url, headers=None):
        host = _host(url)
        self._wait(host)
        self.requests += 1
        return self.s.get(url, headers=UA | (headers or {}), timeout=TIMEOUT)

    def allowed(self, url) -> bool:
        p = urlsplit(url)
        host = p.netloc.lower()
        if host not in self.robots:
            rp = robotparser.RobotFileParser()
            try:
                r = self._raw(f"{p.scheme}://{p.netloc}/robots.txt")
                if r.status_code == 429:
                    self.blocked[host] = "429 on robots.txt"
                    raise _HostBlocked(host)
                if r.status_code >= 500:
                    rp = None            # unreachable robots.txt: treat as full disallow (RFC 9309)
                elif r.status_code >= 400:
                    rp.parse([])         # no robots.txt: everything allowed
                else:
                    rp.parse(r.text.splitlines())
            except requests.RequestException:
                rp = None
            self.robots[host] = rp
        rp = self.robots[host]
        return rp is not None and rp.can_fetch(UA_TOKEN, url)

    def get(self, url, headers=None):
        host = _host(url)
        if host in self.blocked:
            raise _HostBlocked(host)
        if not self.allowed(url):
            raise _Disallowed(url)
        r = self._raw(url, headers)
        body = r.text if r.status_code != 304 else ""
        if is_challenge(r.status_code, body):
            self.blocked[host] = f"{r.status_code}{' challenge page' if r.status_code not in (403, 429) else ''}"
            raise _HostBlocked(host)
        if r.status_code in (404, 410):
            raise _Missing(url)
        if r.status_code != 304:
            r.raise_for_status()
        return r


# --- the poll --------------------------------------------------------------------------------

def _jl(v, default):
    try:
        return json.loads(v) if v else default
    except ValueError:
        return default


def _touch(conn, keys, run_id):
    t = db.now()
    ids = [db.post_id(SOURCE, k) for k in keys]
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        conn.execute(f"UPDATE posts SET last_seen_at = ?, last_run_id = ? WHERE id IN ({','.join('?' * len(chunk))})",
                     (t, run_id, *chunk))


class _Counts(dict):
    def __missing__(self, k):
        return 0


def _store(conn, c, profile, run_id, key, fields, locs, remote, board_key, text_for_raw, raw_url):
    """Include rule on a parsed post, or needs_extraction when title/location are missing."""
    c["fetched"] += 1
    fields["board_key"] = board_key
    scope = (fields.get("extra") or {}).get("remote_countries") or [] if remote else []
    loc = location_string(locs + [s for s in scope if s not in locs], remote)   # "Canada remote", "US remote"
    if not fields.get("title") or not loc:
        c["new"] += db.upsert_post(conn, SOURCE, key, fields, run_id=run_id, profile=profile.name)
        pid = db.post_id(SOURCE, key)
        if conn.execute("SELECT stage FROM posts WHERE id = ?", (pid,)).fetchone()[0] in ("fetched", "needs_extraction"):
            db.save_raw_page(conn, pid, raw_url, text_for_raw or "")
            c["needs_extraction"] += 1
        return
    m = profile.include(fields["title"], loc)
    if not m.keep:
        c[m.reason] += 1
        return
    fields |= {"location_raw": loc, "scope": m.scope, "intents": list(m.intents)}
    c["kept"] += 1
    c["page_kept"] += 1
    c["new"] += db.upsert_post(conn, SOURCE, key, fields, run_id=run_id, profile=profile.name)


def poll_page(conn, http: _Http, board, page, profile, run_id, c, fetched: set[str]) -> None:
    url = page["url"]
    company = board["company"]
    prev_links = set(_jl(page["links"], []))
    cond = {}
    if page["etag"]:
        cond["If-None-Match"] = page["etag"]
    if page["last_modified"]:
        cond["If-Modified-Since"] = page["last_modified"]
    r = http.get(url, cond if prev_links else None)
    t = db.now()
    hits = _jl(board["hits"], {})
    if r.status_code == 304:
        _touch(conn, prev_links, run_id)
        c["unchanged"] += 1
        conn.execute("UPDATE careers_pages SET checked_at = ? WHERE board_id = ?", (t, board["id"]))
        registry.record_poll(conn, board["id"], profile.name, ok=True, total=board["last_total"],
                             kept=hits.get(profile.name, 0))
        return
    final = r.url if isinstance(getattr(r, "url", None), str) and r.url else url
    a = analyse(r.text, final, fetched)
    redirect_board = ats_board(final) if _host(final) != _host(url) else None
    if redirect_board:
        a["boards"] = sorted(set(a["boards"]) | {redirect_board})
    h = signal_hash(a)
    validators = (r.headers.get("ETag"), r.headers.get("Last-Modified"))
    for ats, key in a["boards"]:
        if registry.upsert_board(conn, ats, key, company=company, source=SOURCE, pinned=bool(board["pinned"])):
            c["routed"] += 1
    if h == page["page_hash"] and prev_links:
        _touch(conn, prev_links, run_id)
        c["unchanged"] += 1
        conn.execute("UPDATE careers_pages SET checked_at = ?, etag = ?, last_modified = ? WHERE board_id = ?",
                     (t, *validators, board["id"]))
        registry.record_poll(conn, board["id"], profile.name, ok=True, total=board["last_total"],
                             kept=hits.get(profile.name, 0))
        return

    c["page_kept"] = 0
    seen: list[str] = []
    for j in a["jobs"]:                                     # 1. JSON-LD on the page
        if _expired(j.get("validThrough")):
            c["expired"] += 1
            continue
        key, f, locs, remote = parse_jobposting(j, company=company, page_url=final)
        seen.append(key)
        _store(conn, c, profile, run_id, key, f, locs, remote, board["board_key"],
               f"{f.get('title') or ''}\n{f.get('description_text') or ''}", final)
    known = prev_links | set(seen)
    new_links = [(u, txt) for u, txt in a["links"].items() if u not in known]
    deferred = set()
    details = 0
    for u, anchor in new_links:                             # 3. new job links (2. boards were routed above)
        anchor = anchor.strip()
        if anchor and looks_like_title(anchor) and not profile.match_title(anchor):
            c["fetched"] += 1
            c["role"] += 1
            continue
        if details >= MAX_DETAILS or _host(u) in http.blocked:
            deferred.add(u)
            continue
        details += 1
        conn.commit()                                       # never hold the write lock across a request
        try:
            dr = http.get(u)
        except (_Missing, _Disallowed):
            c["detail_skipped"] += 1
            continue
        except _HostBlocked:
            deferred.add(u)
            continue
        except requests.RequestException:
            deferred.add(u)
            c["detail_errors"] += 1
            continue
        da = analyse(dr.text, u, fetched)
        posts = [j for j in da["jobs"] if not _expired(j.get("validThrough"))]
        if len(da["jobs"]) > len(posts) and not posts:
            c["expired"] += 1
            continue
        if posts:
            key, f, locs, remote = parse_jobposting(posts[0], company=company, page_url=u)
            key = u                                         # the link is the job's identity on this page
            _store(conn, c, profile, run_id, key, f, locs, remote, board["board_key"], da["text"], u)
        else:
            f = {"company": company, "url": u, "apply_url": u, "ats": SOURCE, "board_key": board["board_key"],
                 "extra": {"link_text": anchor} if anchor else None}
            _store(conn, c, profile, run_id, u, f, [], False, board["board_key"], da["text"], u)
        conn.commit()
    cur = (set(a["links"]) | set(seen)) - deferred
    still = prev_links & cur
    _touch(conn, still, run_id)
    c["gone"] += len(prev_links - set(a["links"]) - set(seen))
    method = "jsonld" if a["jobs"] else "links" if a["links"] else "embed" if a["boards"] else "none"
    c[f"m_{method}"] += 1
    c["deferred"] += len(deferred)
    total = len(cur)
    conn.execute("UPDATE careers_pages SET page_hash = ?, links = ?, method = ?, embeds = ?, etag = ?, "
                 "last_modified = ?, checked_at = ?, changed_at = ? WHERE board_id = ?",
                 (h if not deferred else None, json.dumps(sorted(cur)[:MAX_LINKS]), method,
                  json.dumps([f"{x}:{y}" for x, y in a["boards"]]) if a["boards"] else None,
                  *(validators if not deferred else (None, None)), t, t, board["id"]))   # deferred links: no 304 skip
    registry.record_poll(conn, board["id"], profile.name, ok=True, total=total, kept=c["page_kept"])


def fetch(profile, since, *, conn, run_id, session_factory=requests.Session) -> dict:
    """Poll every careers page the profile selects (`since` is unused: the page hash makes polls incremental)."""
    boards = registry.boards_for(conn, profile, (SOURCE,))
    pages = {r["board_id"]: r for r in conn.execute("SELECT * FROM careers_pages")}
    http = _Http(session_factory())
    fetched = fetched_ats()
    c = _Counts()
    polled = 0
    for b in boards:
        page = pages.get(b["id"])
        if page is None:
            c["no_url"] += 1
            continue
        if page["blocked_at"]:
            c["skipped_blocked"] += 1
            continue
        polled += 1
        try:
            poll_page(conn, http, b, page, profile, run_id, c, fetched)
        except _HostBlocked as e:
            host = str(e)
            c["blocked"] += 1
            conn.execute("UPDATE careers_pages SET blocked_at = ?, blocked_reason = ? WHERE board_id = ?",
                         (db.now(), http.blocked.get(host, "blocked"), b["id"]))
            registry.record_poll(conn, b["id"], profile.name, ok=False)
        except _Disallowed:
            c["disallowed"] += 1
            registry.record_poll(conn, b["id"], profile.name, ok=False)
        except _Missing:
            c["missing"] += 1
            registry.record_poll(conn, b["id"], profile.name, ok=False, missing=True)
        except requests.RequestException:
            c["error"] += 1
            registry.record_poll(conn, b["id"], profile.name, ok=False)
        else:
            c["ok"] += 1
        conn.commit()
    notes = (f"{c['ok']}/{polled} pages ok ({c['unchanged']} unchanged), {c['blocked']} blocked"
             f"{' [' + ', '.join(sorted(http.blocked)) + ']' if http.blocked else ''}, {c['disallowed']} robots-disallowed, "
             f"{c['missing']} missing, {c['error']} errors, {c['skipped_blocked']} skipped as blocked; methods: "
             f"jsonld {c['m_jsonld']}, embed {c['m_embed']}, links {c['m_links']}, none {c['m_none']}; "
             f"{c['routed']} new ATS boards routed to the registry; {c['deferred']} new links deferred; "
             f"{c['expired']} expired; {http.requests} requests")
    if polled and c["blocked"] == polled:
        raise Blocked(f"every careers page polled was blocked; {notes}")
    return {"fetched": c["fetched"], "kept": c["kept"], "new": c["new"], "gone": c["gone"],
            "needs_extraction": c["needs_extraction"], "blocked": c["blocked"],
            "dropped": {"role": c["role"], "location": c["location"]}, "notes": notes}
