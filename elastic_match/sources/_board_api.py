"""Shared code for the public ATS board API sources: greenhouse, lever, ashby (skill: source-ats-boards).

Each ATS is its own source (own fetch_runs row, own block/schema handling, own source-fetcher
subagent); this module holds what they share. One GET per board returns every open post, so
there is no pagination and no date filter: `since` is ignored, and every poll refreshes
last_seen_at (which is what prune relies on) and lets each run count `gone` posts for churn. Boards come from the registry
(`elastic_match.registry.boards_for`), chosen by the profile (decision 21).

Requests to one host go one at a time, DELAY seconds apart. Greenhouse lists carry no
description, so details are fetched only for kept posts we don't already have one for.

Raises Blocked on 403/429 (the run stops; never retried harder) and SchemaChanged when most
boards answer with an unexpected shape.
"""
from __future__ import annotations

import re
import time

import requests

from elastic_match import db, registry
from elastic_match.sources import Blocked, SchemaChanged

FETCHABLE = ("greenhouse", "lever", "ashby")
DELAY = 0.2
TIMEOUT = 30
UA = {"User-Agent": "elastic-match/0.1"}

GH_LIST = "https://boards-api.greenhouse.io/v1/boards/{key}/jobs"
GH_JOB = "https://boards-api.greenhouse.io/v1/boards/{key}/jobs/{id}?pay_transparency=true"
LEVER_LIST = "https://api.lever.co/v0/postings/{key}?mode=json"
ASHBY_LIST = "https://api.ashbyhq.com/posting-api/job-board/{key}?includeCompensation=true"


class _Missing(Exception):
    pass


class _Shape(Exception):
    pass


def _period(v) -> str | None:
    m = re.search(r"year|month|week|day|hour", str(v or "").lower())
    return m.group(0) if m else None


def location_string(locs: list[str], remote: bool) -> str:
    """One string for the profile's include rule: every location field, plus "remote" from a structured flag."""
    s = "; ".join(dict.fromkeys(loc for loc in locs if loc))
    return f"{s} remote".strip() if remote else s


# --- per-ATS parsing (pure: JSON item -> (job_id, fields, location strings)) ------------------

def parse_greenhouse(item: dict, board) -> tuple[str, dict, list[str]]:
    locs = [(item.get("location") or {}).get("name") or ""]
    f = {"company": item.get("company_name") or board["company"], "title": item.get("title"),
         "url": item.get("absolute_url"), "apply_url": item.get("absolute_url"), "ats": "greenhouse",
         "board_key": board["board_key"], "posted_at": item.get("first_published")}
    return str(item["id"]), f, locs


def greenhouse_details(item: dict) -> dict:
    """Fields from a Greenhouse job detail response."""
    f = {"description_text": item.get("content")}
    offices = [o.get("location") or o.get("name") for o in item.get("offices") or []]
    pay = next((p for p in item.get("pay_input_ranges") or [] if p.get("min_cents") or p.get("max_cents")), None)
    if pay:
        f.update(comp_min=(pay.get("min_cents") or 0) / 100 or None, comp_max=(pay.get("max_cents") or 0) / 100 or None,
                 currency=pay.get("currency_type"))
    return f | ({"_offices": [o for o in offices if o]} if offices else {})


def parse_lever(item: dict, board) -> tuple[str, dict, list[str]]:
    cat = item.get("categories") or {}
    locs = [x for x in (cat.get("allLocations") or [cat.get("location")]) if x]
    wp = item.get("workplaceType")
    parts = [item.get("descriptionPlain") or ""]
    for lst in item.get("lists") or []:
        parts.append(f"<h3>{lst.get('text') or ''}</h3><ul>{lst.get('content') or ''}</ul>")
    parts.append(item.get("additionalPlain") or "")
    sal = item.get("salaryRange") or {}
    f = {"company": board["company"], "title": item.get("text"), "url": item.get("hostedUrl"),
         "apply_url": item.get("applyUrl") or item.get("hostedUrl"), "ats": "lever", "board_key": board["board_key"],
         "posted_at": item.get("createdAt"), "workplace": wp if wp and wp != "unspecified" else None,
         "description_text": "\n\n".join(p.replace("\n", "<br>") if "<" not in p else p for p in parts if p) or None,
         "comp_min": sal.get("min"), "comp_max": sal.get("max"), "currency": sal.get("currency"),
         "comp_period": _period(sal.get("interval"))}
    if not sal and item.get("salaryDescriptionPlain"):
        f["extra"] = {"comp_text": item["salaryDescriptionPlain"]}
    return str(item["id"]), f, locs


def parse_ashby(item: dict, board) -> tuple[str, dict, list[str]]:
    locs = [item.get("location") or ""] + [s.get("location") or "" for s in item.get("secondaryLocations") or []]
    wp = item.get("workplaceType") or ("Remote" if item.get("isRemote") else None)
    comp = item.get("compensation") or {}
    sal = next((c for c in comp.get("summaryComponents") or [] if c.get("compensationType") == "Salary"), None)
    f = {"company": board["company"], "title": item.get("title"), "url": item.get("jobUrl"),
         "apply_url": item.get("applyUrl") or item.get("jobUrl"), "ats": "ashby", "board_key": board["board_key"],
         "posted_at": item.get("publishedAt"), "workplace": wp,
         "description_text": item.get("descriptionHtml") or item.get("descriptionPlain")}
    if sal:
        f.update(comp_min=sal.get("minValue"), comp_max=sal.get("maxValue"), currency=sal.get("currencyCode"),
                 comp_period=_period(sal.get("interval")))
    elif comp.get("compensationTierSummary"):
        f["extra"] = {"comp_text": comp["compensationTierSummary"]}
    return str(item["id"]), f, locs


PARSERS = {"greenhouse": parse_greenhouse, "lever": parse_lever, "ashby": parse_ashby}


# --- HTTP ------------------------------------------------------------------------------------

def _get(http, url):
    r = http.get(url, headers=UA, timeout=TIMEOUT)
    if r.status_code in (403, 429):
        raise Blocked(f"{r.status_code} from {url.split('/')[2]}")
    if r.status_code == 404:
        raise _Missing(url)
    r.raise_for_status()
    try:
        return r.json()
    except ValueError as e:
        raise _Shape(url) from e


def list_board(http, board) -> list[dict]:
    ats, key = board["ats"], board["board_key"]
    if ats == "greenhouse":
        data = _get(http, GH_LIST.format(key=key))
        jobs = data.get("jobs") if isinstance(data, dict) else None
    elif ats == "lever":
        data = _get(http, LEVER_LIST.format(key=key))
        if isinstance(data, dict) and data.get("ok") is False:   # Lever answers 200 {"ok": false} for unknown boards
            raise _Missing(key)
        jobs = data if isinstance(data, list) else None
    else:
        data = _get(http, ASHBY_LIST.format(key=key))
        jobs = data.get("jobs") if isinstance(data, dict) else None
        if jobs is not None:
            jobs = [j for j in jobs if j.get("isListed", True)]
    if jobs is None:
        raise _Shape(f"{ats}:{key}")
    return jobs


def _poll(http, ats: str, source: str, board, profile, have_desc: set) -> list[tuple]:
    """One board -> [(job_id, fields or None, Match)]: fields None when the include rule drops the post."""
    out = []
    for it in list_board(http, board):
        jid, fields, locs = PARSERS[ats](it, board)
        remote = (fields.get("workplace") or "").lower() == "remote"
        m = profile.include(fields.get("title") or "", location_string(locs, remote))
        if not m.keep:
            out.append((jid, None, m))
            continue
        if ats == "greenhouse" and db.post_id(source, jid) not in have_desc:
            time.sleep(DELAY)
            try:   # a failed detail call costs this post its description, not the board
                det = greenhouse_details(_get(http, GH_JOB.format(key=board["board_key"], id=jid)))
            except (_Missing, _Shape, requests.RequestException):
                det = {}
            offices = det.pop("_offices", [])
            locs = locs + [o for o in offices if o not in locs]
            fields |= det
        fields["location_raw"] = location_string(locs, remote)
        fields["scope"], fields["intents"] = m.scope, list(m.intents)
        fields["extra"] = (fields.get("extra") or {}) | {"locations": [loc for loc in locs if loc]}
        out.append((jid, fields, m))
    return out


def fetch_ats(ats: str, profile, *, conn, run_id, session_factory=requests.Session) -> dict:
    """Poll every registry board of one ATS that the profile selects; the source name is the ATS name."""
    source = ats
    boards = registry.boards_for(conn, profile, (ats,))
    have_desc = {r[0] for r in conn.execute(
        "SELECT id FROM posts WHERE source = ? AND description_text IS NOT NULL", (source,))}
    http = session_factory()
    ok_boards: list[str] = []
    c = {"fetched": 0, "kept": 0, "new": 0, "role": 0, "location": 0, "ok": 0, "missing": 0, "shape": 0, "error": 0}

    def notes():
        return f"{c['ok']}/{len(boards)} boards ok, {c['missing']} missing, {c['shape']} bad shape, {c['error']} errors"

    for b in boards:
        time.sleep(DELAY)
        try:
            posts = _poll(http, ats, source, b, profile, have_desc)
        except Blocked as e:
            conn.commit()
            raise Blocked(f"{e}; {notes()}; {c['new']} new posts saved before stopping") from e
        except _Missing:
            c["missing"] += 1
            registry.record_poll(conn, b["id"], profile.name, ok=False, missing=True)
        except (_Shape, KeyError, TypeError, AttributeError):
            c["shape"] += 1
            registry.record_poll(conn, b["id"], profile.name, ok=False)
        except requests.RequestException:
            c["error"] += 1
            registry.record_poll(conn, b["id"], profile.name, ok=False)
        else:
            kept = 0
            for jid, fields, m in posts:
                c["fetched"] += 1
                if fields is None:
                    c[m.reason] += 1
                    continue
                kept += 1
                c["new"] += db.upsert_post(conn, source, jid, fields, run_id=run_id, profile=profile.name)
            c["kept"] += kept
            c["ok"] += 1
            ok_boards.append(b["board_key"])
            registry.record_poll(conn, b["id"], profile.name, ok=True, total=len(posts), kept=kept)
        conn.commit()
    checked = c["ok"] + c["shape"]
    if checked >= 3 and c["shape"] > checked / 2:
        raise SchemaChanged(f"{c['shape']} of {checked} boards answered with an unexpected shape; {notes()}")
    return {"fetched": c["fetched"], "kept": c["kept"], "new": c["new"],
            "gone": gone_since_last_run(conn, source, profile.name, run_id, ok_boards), "needs_extraction": 0,
            "dropped": {"role": c["role"], "location": c["location"]}, "notes": notes()}


def gone_since_last_run(conn, source: str, profile_name: str, run_id: str | None, ok_boards: list[str]) -> int | None:
    """Kept posts the previous good run saw that this run didn't, on boards that answered this time
    (a board that failed isn't evidence its jobs closed). A count for churn only: nothing is marked closed;
    vanished posts expire through elastic_match.prune. None when there's no earlier good run to compare with."""
    if not run_id:
        return None
    prev = conn.execute("SELECT run_id FROM fetch_runs WHERE source = ? AND profile IS ? AND status = 'ok' "
                        "AND run_id IS NOT NULL AND run_id != ? ORDER BY at DESC, id DESC LIMIT 1",
                        (source, profile_name, run_id)).fetchone()
    if not prev:
        return None
    n = 0
    for i in range(0, len(ok_boards), 500):
        chunk = ok_boards[i:i + 500]
        n += conn.execute(f"SELECT COUNT(*) FROM posts WHERE source = ? AND profile IS ? AND last_run_id = ? "
                          f"AND board_key IN ({','.join('?' * len(chunk))})",
                          (source, profile_name, prev[0], *chunk)).fetchone()[0]
    return n
