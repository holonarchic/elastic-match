"""Workday career sites through their public CXS JSON API (skill: source-workday).

Boards come from the registry (`elastic_match.registry.boards_for`, ats "workday", board_key
"tenant/wdN/site"), picked by the profile's location rule (decision 21). Per board:

    POST https://{tenant}.{wdN}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs
         {"appliedFacets": {}, "limit": 20, "offset": N, "searchText": TEXT}
    GET  https://{tenant}.{wdN}.myworkdayjobs.com/wday/cxs/{tenant}/{site}{externalPath}

1. One blank search page gives the board's real total (board health). A board that needs no
   more pages than there are search texts is walked whole (20 posts a page).
2. A bigger board gets one search series per search text from `profile.plan("workday")`
   (decision 12: the words come from the profile, never from here). searchText also matches
   descriptions and returns results by relevance, so a series stops on a page where no title
   passes the profile's role rule, as well as at offset >= total (past it the API wraps around
   and serves posts again), on a page with no new posts, or at MAX_PAGES. `total` is only
   reported on the first page by most tenants. limit > 20 answers HTTP 400.
3. `profile.include(title, location)` on every post. A list item says "3 Locations" when a post
   has several; those (role match only) are judged after the detail call.
4. Details only for kept posts we hold no description for: description HTML, every location,
   time type, remote type and the posting start date. List items carry only "Posted N Days
   Ago", converted to a date here; "30+ Days Ago" is a lower bound, so it stays out of posted_at.

`since` is ignored: the API has no date filter, and every poll refreshes last_seen_at. Boards on
different hosts ({tenant}.{wdN}) are polled in parallel, WORKERS at a time (ELM-25: one board after
another took about 30 minutes); each host still gets one request at a time, DELAY seconds apart. Raises Blocked on 403/429 or a challenge page (never
retried harder) and SchemaChanged when most boards answer with an unexpected shape.
"""
from __future__ import annotations

import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta

import requests

from elastic_match import db, registry
from elastic_match.sources import Blocked, SchemaChanged
from elastic_match.sources._board_api import gone_since_last_run, location_string

SOURCE = "workday"
ACCESS = "code"
DELAY = 1.0               # seconds between requests to one host
WORKERS = 6               # hosts polled at once (each Workday tenant has its own host)
TIMEOUT = 30
PAGE = 20                 # the API refuses limit > 20 (HTTP 400)
MAX_PAGES = 10            # per series per board: 200 posts
UA = {"User-Agent": "elastic-match/0.1", "Accept": "application/json"}
BASE = "https://{tenant}.{wd}.myworkdayjobs.com/wday/cxs/{tenant}/{site}"
_MULTI = re.compile(r"^\s*\d+\s+locations?\s*$", re.I)
_AGO = re.compile(r"posted\s+(today|yesterday|(\d+)\+?\s+days?\s+ago)", re.I)


class _Missing(Exception):
    pass


class _Shape(Exception):
    pass


def board_parts(key: str) -> tuple[str, str, str]:
    tenant, wd, site = key.split("/")
    return tenant, wd, site


def posted_date(text: str | None, today: date | None = None) -> str | None:
    """'Posted Today' / 'Posted Yesterday' / 'Posted 3 Days Ago' -> YYYY-MM-DD; '30+ Days Ago' -> None (only a bound)."""
    m = _AGO.search(text or "")
    if not m or "+" in m.group(0):
        return None
    today = today or date.today()
    w = m.group(1).lower()
    days = 0 if w == "today" else 1 if w == "yesterday" else int(m.group(2))
    return (today - timedelta(days=days)).isoformat()


# --- HTTP ------------------------------------------------------------------------------------

def _check(r, url):
    host = url.split("/")[2]
    if r.status_code in (403, 429):
        raise Blocked(f"{r.status_code} from {host}")
    head = (r.text[:2000] if isinstance(getattr(r, "text", None), str) else "").lower()
    if "just a moment" in head or "captcha" in head:
        raise Blocked(f"challenge page from {host}")
    if r.status_code in (404, 410, 422):
        raise _Missing(url)
    r.raise_for_status()
    try:
        return r.json()
    except ValueError as e:
        raise _Shape(url) from e


def _search(http, base: str, text: str, offset: int, limit: int = PAGE) -> dict:
    url = base + "/jobs"
    time.sleep(DELAY)
    r = http.post(url, json={"appliedFacets": {}, "limit": limit, "offset": offset, "searchText": text},
                  headers=UA, timeout=TIMEOUT)
    d = _check(r, url)
    if not isinstance(d, dict) or not isinstance(d.get("jobPostings"), list):
        raise _Shape(url)
    return d


def _detail(http, base: str, path: str) -> dict:
    url = base + path
    time.sleep(DELAY)
    d = _check(http.get(url, headers=UA, timeout=TIMEOUT), url)
    info = d.get("jobPostingInfo") if isinstance(d, dict) else None
    if not isinstance(info, dict):
        raise _Shape(url)
    return info


def detail_fields(info: dict) -> tuple[dict, list[str]]:
    """Fields and location strings from a jobPostingInfo object."""
    locs = [info.get("location") or ""] + [x for x in info.get("additionalLocations") or [] if isinstance(x, str)]
    f = {"description_text": info.get("jobDescription") or None, "url": info.get("externalUrl") or None,
         "posted_at": info.get("startDate") or posted_date(info.get("postedOn")),
         "workplace": info.get("remoteType") or None}
    extra = {k: v for k, v in (("time_type", info.get("timeType")), ("req_id", info.get("jobReqId")),
                                ("country", (info.get("country") or {}).get("descriptor")),
                                ("end_date", info.get("endDate"))) if v}
    return f | {"extra": extra}, [x for x in locs if x]


# --- one board -------------------------------------------------------------------------------

def search_texts(profile) -> list[str]:
    """Every search text the profile maps for this source, in order, without repeats."""
    return list(dict.fromkeys(t for texts in profile.plan(SOURCE).values() for t in texts if t))


def _series(http, base: str, text: str, items: dict, profile, first: dict | None = None) -> bool:
    """Page one search into `items`; True when it reached the end. Stops at offset >= total (past it the
    API wraps around and serves posts again), on a page with no new posts, at MAX_PAGES, and, for a
    search text, on a page with no title the profile's role rule matches (results come by relevance)."""
    total, offset = None, 0
    for page in range(MAX_PAGES):
        d = first if page == 0 and first is not None else _search(http, base, text, offset)
        if page == 0:
            total = d.get("total")
            if not isinstance(total, int):
                raise _Shape(base)
        new = 0
        good = [it for it in d["jobPostings"] if isinstance(it, dict) and isinstance(it.get("externalPath"), str)
                and it.get("title")]
        if d["jobPostings"] and not good:   # a stray stub ({"bulletFields": [...]} only) is skipped; a page of them isn't
            raise _Shape(base)
        d["jobPostings"] = good
        for it in good:
            path = it["externalPath"]
            if path not in items:
                items[path] = it
                new += 1
        offset += PAGE
        if not d["jobPostings"] or offset >= total:
            return True
        if page > 0 and new == 0:
            return True
        if text and not any(profile.match_title(it["title"]) for it in d["jobPostings"]):
            return False
    return False


def list_board(http, board, texts: list[str], profile) -> tuple[int, dict, bool]:
    """(board total, {externalPath: list item}, complete) for one board. A board that takes no more pages
    than there are search texts is walked whole; a bigger one gets one search series per text.
    complete = every post on the board, or in each search, was seen (needed before counting `gone`)."""
    tenant, wd, site = board_parts(board["board_key"])
    base = BASE.format(tenant=tenant, wd=wd, site=site)
    first = _search(http, base, "", 0)
    total = first.get("total")
    if not isinstance(total, int):
        raise _Shape(base)
    items: dict[str, dict] = {}
    if not texts or -(-total // PAGE) <= len(texts):
        return total, items, _series(http, base, "", items, profile, first)
    complete = True
    for text in texts:
        complete &= _series(http, base, text, items, profile)
    return total, items, complete


def _job_id(board_key: str, path: str) -> str:
    return f"{board_key}:{path.rstrip('/').rsplit('/', 1)[-1]}"


def _poll(http, board, profile, texts, have: dict) -> tuple[int, bool, list[tuple]]:
    """One board -> (board total, complete, [(job_id, fields or None, Match)])."""
    key = board["board_key"]
    tenant, wd, site = board_parts(key)
    base = BASE.format(tenant=tenant, wd=wd, site=site)
    total, items, complete = list_board(http, board, texts, profile)
    out = []
    for path, it in items.items():
        jid = _job_id(key, path)
        title, loc_text = it["title"], it.get("locationsText") or ""
        multi = bool(_MULTI.match(loc_text))
        locs = [] if multi else [loc_text]
        m = profile.include(title, location_string(locs, (it.get("remoteType") or "").lower() == "remote"))
        if m.reason == "role" or (m.reason == "location" and not multi):
            out.append((jid, None, m))
            continue
        fields = {"company": board["company"] or tenant, "title": title, "ats": SOURCE, "board_key": key,
                  "url": f"https://{tenant}.{wd}.myworkdayjobs.com/{site}{path}",
                  "posted_at": posted_date(it.get("postedOn")), "workplace": it.get("remoteType") or None}
        extra = {"posted_text": it.get("postedOn")} if it.get("postedOn") else {}
        pid = db.post_id(SOURCE, jid)
        if pid in have:                                   # description already held: reuse its locations
            locs = have[pid] or locs
        else:
            try:   # a failed detail call costs this post its description, not the board
                det, dlocs = detail_fields(_detail(http, base, path))
            except (_Missing, _Shape, requests.RequestException):
                det, dlocs = {}, []
            extra |= det.pop("extra", {})
            fields |= {k: v for k, v in det.items() if v}
            locs = dlocs or locs
        remote = (fields.get("workplace") or "").lower() == "remote"
        loc = location_string(locs, remote)
        m = profile.include(title, loc)
        if not m.keep:
            out.append((jid, None, m))
            continue
        fields["apply_url"] = fields["url"]
        fields["location_raw"] = loc
        fields["scope"], fields["intents"] = m.scope, list(m.intents)
        fields["extra"] = extra | {"locations": [x for x in locs if x]}
        out.append((jid, fields, m))
    return total, complete, out


def _known(conn) -> dict:
    """post id -> stored location list, for posts that already have a description."""
    import json
    out = {}
    for pid, extra in conn.execute("SELECT id, extra FROM posts WHERE source = ? AND description_text IS NOT NULL",
                                   (SOURCE,)):
        try:
            out[pid] = (json.loads(extra) if extra else {}).get("locations") or []
        except ValueError:
            out[pid] = []
    return out


def host_of(board) -> str:
    tenant, wd, _ = board_parts(board["board_key"])
    return f"{tenant}.{wd}".lower()


def _poll_host(group, session_factory, profile, texts, have, stop) -> list[tuple]:
    """Poll one host's boards in turn (a worker thread; no database access) -> [(board, outcome, value)]."""
    http = session_factory()
    out = []
    for b in group:
        if stop.is_set():
            break
        try:
            out.append((b, "ok", _poll(http, b, profile, texts, have)))
        except Blocked as e:
            stop.set()                   # a block stops the whole source, as it did when boards ran in turn
            out.append((b, "blocked", e))
            break
        except _Missing:
            out.append((b, "missing", None))
        except (_Shape, KeyError, TypeError, AttributeError, ValueError):
            out.append((b, "shape", None))
        except requests.RequestException:
            out.append((b, "error", None))
    return out


def fetch(profile, since, *, conn, run_id, session_factory=requests.Session) -> dict:
    """Boards on different hosts are polled in parallel, WORKERS at a time; each host still gets one request
    at a time, DELAY apart, so no site sees more traffic than before (ELM-25). Writes stay on this thread."""
    boards = registry.boards_for(conn, profile, (SOURCE,))
    texts = search_texts(profile)
    have = _known(conn)
    groups: dict[str, list] = {}
    for b in boards:
        groups.setdefault(host_of(b), []).append(b)
    ok_boards: list[str] = []
    blocked: Blocked | None = None
    stop = threading.Event()
    c = {"fetched": 0, "kept": 0, "new": 0, "role": 0, "location": 0, "ok": 0, "missing": 0, "shape": 0,
         "error": 0, "partial": 0}

    def notes():
        return (f"{c['ok']}/{len(boards)} boards ok, {c['missing']} missing, {c['shape']} bad shape, {c['error']} errors, "
                f"{c['partial']} partial; {len(texts)} search texts; {len(groups)} hosts, {WORKERS} at a time")

    with ThreadPoolExecutor(max_workers=max(1, min(WORKERS, len(groups)))) as pool:
        futures = [pool.submit(_poll_host, g, session_factory, profile, texts, have, stop) for g in groups.values()]
        for fut in as_completed(futures):
            for b, outcome, val in fut.result():
                if outcome == "blocked":
                    blocked = blocked or val
                elif outcome == "missing":
                    c["missing"] += 1
                    registry.record_poll(conn, b["id"], profile.name, ok=False, missing=True)
                elif outcome in ("shape", "error"):
                    c[outcome] += 1
                    registry.record_poll(conn, b["id"], profile.name, ok=False)
                else:
                    total, complete, posts = val
                    kept = 0
                    for jid, fields, m in posts:
                        c["fetched"] += 1
                        if fields is None:
                            c[m.reason] += 1
                            continue
                        kept += 1
                        c["new"] += db.upsert_post(conn, SOURCE, jid, fields, run_id=run_id, profile=profile.name)
                    c["kept"] += kept
                    c["ok"] += 1
                    if complete:          # a partly walked board isn't evidence its unseen posts closed
                        ok_boards.append(b["board_key"])
                    else:
                        c["partial"] += 1
                    registry.record_poll(conn, b["id"], profile.name, ok=True, total=total, kept=kept)
                conn.commit()
    if blocked is not None:
        raise Blocked(f"{blocked}; {notes()}; {c['new']} new posts saved before stopping") from blocked
    checked = c["ok"] + c["shape"]
    if checked >= 3 and c["shape"] > checked / 2:
        raise SchemaChanged(f"{c['shape']} of {checked} boards answered with an unexpected shape; {notes()}")
    return {"fetched": c["fetched"], "kept": c["kept"], "new": c["new"],
            "gone": gone_since_last_run(conn, SOURCE, profile.name, run_id, ok_boards), "needs_extraction": 0,
            "dropped": {"role": c["role"], "location": c["location"]}, "notes": notes()}
