"""HN "Who is hiring?" posts through the official HN Algolia API (skill: source-hn-whoishiring; ELM-17).

1. `search_by_date?tags=story,author_whoishiring` -> the newest "Ask HN: Who is hiring? (Month YYYY)" story.
   When `since` falls before that story was posted, the thread before it is read too, so the last days of
   the previous month aren't missed at a month change.
2. `search_by_date?tags=comment,story_{id}` at a fixed hitsPerPage, page 0, 1, ... until a page brings no
   new objectID (or nbPages is reached). `since` narrows on the API side (`created_at_i>`). Only top-level
   comments (`parent_id == story id`) are posts; replies are chatter.
3. `comment_text` is HTML: paragraph breaks are kept, tags stripped, entities unescaped. The first line is
   "Company | Role | Location | ..."; parsing (header split, seeker skip, resolved_domain) is hnhiring's
   `_post`, so both sources read a post the same way.

ID = comment objectID; URL = https://news.ycombinator.com/item?id={id}; posted_at = created_at.
0.2 s between API calls. 403/429 -> Blocked; a hit without objectID or comment_text -> SchemaChanged.
"""
from __future__ import annotations

import html as htmllib
import re
import time
from datetime import datetime, timezone

import requests

from elastic_match.sources import Blocked, SchemaChanged
from elastic_match.sources import _browser as br
from elastic_match.sources import hnhiring

SOURCE = "hn_whoishiring"
ACCESS = "code"
ALGOLIA = "https://hn.algolia.com/api/v1/search_by_date"
HN_ITEM = "https://news.ycombinator.com/item"
THREAD_PREFIX = "Ask HN: Who is hiring?"
PAGE_SIZE = 200          # fixed: Algolia pages by hitsPerPage, so it must not change between pages
MAX_PAGES = 10
MAX_RESULTS = 100        # kept posts; the profile's max_results overrides it
DELAY = 0.2              # official JSON API
TIMEOUT = 30
UA = {"User-Agent": "Mozilla/5.0 (compatible; elastic-match/0.1)"}


def comment_text(raw: str) -> tuple[str, list[str]]:
    """Algolia comment HTML -> (plain text with one paragraph per line, link hrefs)."""
    raw = raw or ""
    hrefs = [htmllib.unescape(h) for h in re.findall(r'<a\s[^>]*href="([^"]*)"', raw, re.I)]
    text = re.sub(r"<\s*(p|br|/p|pre|/pre)\b[^>]*>", "\n", raw, flags=re.I)
    text = htmllib.unescape(re.sub(r"<[^>]+>", "", text))
    lines = [re.sub(r"[ \t]+", " ", l).strip() for l in text.split("\n")]
    return "\n".join(l for l in lines if l), hrefs


def _get(http, params: dict) -> dict:
    r = http.get(ALGOLIA, params=params, headers=UA, timeout=TIMEOUT)
    if r.status_code in (403, 429):
        raise Blocked(f"{r.status_code} from hn.algolia.com")
    r.raise_for_status()
    data = r.json()
    if not isinstance(data, dict) or not isinstance(data.get("hits"), list):
        raise SchemaChanged("Algolia answer has no hits list")
    return data


def threads(http, cutoff: int | None) -> list[dict]:
    """The newest "Who is hiring?" story, plus the one before it when `cutoff` predates the newest."""
    data = _get(http, {"tags": "story,author_whoishiring", "hitsPerPage": "20"})
    found = [h for h in data["hits"] if (h.get("title") or "").startswith(THREAD_PREFIX)]
    found.sort(key=lambda h: h.get("created_at_i") or 0, reverse=True)
    if not found:
        raise SchemaChanged(f"no '{THREAD_PREFIX}' story by whoishiring on Algolia")
    if any("objectID" not in h for h in found):
        raise SchemaChanged("whoishiring story without objectID")
    if cutoff is not None and len(found) > 1 and cutoff < (found[0].get("created_at_i") or 0):
        return found[:2]
    return found[:1]


def top_level_comments(http, story: dict, cutoff: int | None) -> tuple[list[dict], int]:
    """Every top-level comment on `story` (newer than `cutoff`), and the number of API pages read."""
    sid = str(story["objectID"])
    seen, out, page = set(), [], 0
    while page < MAX_PAGES:
        params = {"tags": f"comment,story_{sid}", "hitsPerPage": str(PAGE_SIZE), "page": str(page)}
        if cutoff is not None:
            params["numericFilters"] = f"created_at_i>{cutoff}"
        time.sleep(DELAY)
        data = _get(http, params)
        new = 0
        for h in data["hits"]:
            if "objectID" not in h or "comment_text" not in h:
                raise SchemaChanged("Algolia comment hit without objectID or comment_text")
            if h["objectID"] in seen:
                continue
            seen.add(h["objectID"])
            new += 1
            if str(h.get("parent_id")) == sid:
                out.append(h)
        page += 1
        if not new or page >= int(data.get("nbPages") or 0):
            break
    return out, page


def parse_comment(hit: dict, skipped: dict | None = None) -> dict | None:
    """One post from a top-level comment, through hnhiring's parser; None for a seeker or no header."""
    text, hrefs = comment_text(hit.get("comment_text") or "")
    if not text:
        if skipped is not None:
            skipped["empty"] = skipped.get("empty", 0) + 1
        return None
    first = text.split("\n")[0]
    url = f"{HN_ITEM}?id={hit['objectID']}"
    p = hnhiring._post(first, text, hrefs, (hit.get("created_at") or "")[:10], url, None, skipped)
    if p is None:
        return None
    return p | {"id": str(hit["objectID"]), "url": url, "posted_at": hit.get("created_at") or p["posted_at"]}


def _cutoff(profile_source: dict, since: str | None) -> int | None:
    if profile_source.get("recency"):
        return int(time.time()) - {"day": 86400, "week": 604800, "month": 2592000}[profile_source["recency"]]
    if since:
        t0 = datetime.fromisoformat(since.replace("Z", "+00:00"))
        return int((t0 if t0.tzinfo else t0.replace(tzinfo=timezone.utc)).timestamp())
    return None


def fetch(profile, since, *, conn, run_id, session_factory=requests.Session) -> dict:
    s = profile.sources().get(SOURCE, {})
    cap = s.get("max_results", MAX_RESULTS)
    cutoff = _cutoff(s, since)
    t = br.Tally(conn, SOURCE)
    http = session_factory()
    skipped: dict = {}
    pages = 0
    stories = threads(http, cutoff)
    for story in stories:
        hits, n = top_level_comments(http, story, cutoff)
        pages += n
        for hit in hits:
            if t.kept >= cap:
                t.notes.append(f"stopped at max_results {cap}")
                break
            p = parse_comment(hit, skipped)
            if p is None:
                continue
            t.fetched += 1
            m = profile.include(p["title"], p["location_text"])
            if not m.keep:
                t.drop(m)
                continue
            extra = {"locations": [p["location"]] if p["location"] else [], "thread": story.get("title"), **p["hints"]}
            if p["resolved_domain"]:
                extra["resolved_domain"] = p["resolved_domain"]
            t.save(p["id"], {"company": p["company"], "title": p["title"], "url": p["url"],
                             "location_raw": p["location_text"] or None, "posted_at": p["posted_at"],
                             "description_text": p["raw_text"], "scope": m.scope, "intents": list(m.intents),
                             "extra": extra}, run_id=run_id, profile=profile)
    if skipped:
        t.notes.append(", ".join(f"{n} {k.replace('_', ' ')} skipped" for k, n in sorted(skipped.items())))
    return t.result(f"{len(stories)} thread(s): {', '.join(x.get('title', '')[len(THREAD_PREFIX):].strip() for x in stories)}; "
                    f"{pages} comment pages")
