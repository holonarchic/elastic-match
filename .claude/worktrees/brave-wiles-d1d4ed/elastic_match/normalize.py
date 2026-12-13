"""Normalize fetched posts into the common post format (decision 20).

    python -m elastic_match.normalize [--run-id ID] [--source S] [--retry-dropped] [--db PATH]

Works on posts at stage `fetched` and cleans them in place. A post that passes validation moves
to `normalized` and is ready for dedupe. Everything up to `deduped` is acquisition; matching
starts after it. Deterministic and domain-agnostic: it knows geography, currencies and dates,
but nothing about job types or the places a profile wants. Prints counts only.

The common format (columns of `posts` after this step):

    company, title     plain text: entities decoded, whitespace collapsed, casing kept
    url, apply_url     absolute http(s), tracking parameters and fragment removed
    location_raw       kept exactly as fetched (the profile's include rule reads it)
    locations          JSON list of {"city", "region", "country"}: every place the post names.
                       country is ISO 3166 alpha-2, region a short code where one exists (BC, WA, NSW)
    city/region/country the first entry of `locations`
    workplace          onsite | hybrid | remote | null (null = the post doesn't say)
    remote_scope       JSON list of where remote work is open: alpha-2 country codes and/or areas
                       (global, north_america, americas, europe, emea, latam, apac); null if not stated
    comp_min/comp_max  numbers, min <= max; currency is an ISO 4217 code or null ("$" alone is null)
    comp_period        year | month | week | day | hour | null (never guessed from the size of the number)
    posted_at          ISO 8601 UTC datetime, or a bare YYYY-MM-DD when the source gives only a date
    description_text   plain text (HTML converted), content_hash recomputed from it

Truthfulness: a field the post doesn't state stays null; nothing here infers pay, dates or seniority.

Required to pass: company, title, url or apply_url, and some place or a workplace/remote scope.
A post that fails goes to `needs_extraction` when an unextracted raw page exists, otherwise to
`dropped`; the reason is stored in `extra.normalize_error` and counted in the stage_runs row.
`--retry-dropped` puts posts dropped here back to `fetched` (after a fetcher fix).

Optional hints fetchers can put in `extra` (see elastic_match/sources/__init__.py):
    locations          list of location strings (else location_raw is parsed)
    remote_countries   list of countries/areas where remote is allowed (structured flags)
    remote_scope_text  free text about where remote is allowed (posting-extractor)
    comp_text          free-text pay, parsed only when comp_min/comp_max are empty
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import pycountry

from elastic_match import db

WORKPLACES = ("onsite", "hybrid", "remote")
PERIODS = ("year", "month", "week", "day", "hour")
AREAS = ("global", "north_america", "americas", "europe", "emea", "latam", "apac")

# --- geography -------------------------------------------------------------------------------

_COUNTRY_ALIASES = {
    "usa": "US", "u.s.": "US", "u.s.a.": "US", "u.s": "US", "united states of america": "US", "america": "US",
    "uk": "GB", "u.k.": "GB", "great britain": "GB", "britain": "GB", "england": "GB", "scotland": "GB",
    "wales": "GB", "northern ireland": "GB", "south korea": "KR", "korea": "KR", "russia": "RU", "vietnam": "VN",
    "taiwan": "TW", "czech republic": "CZ", "czechia": "CZ", "turkey": "TR", "iran": "IR", "holland": "NL",
    "the netherlands": "NL", "uae": "AE", "bolivia": "BO", "venezuela": "VE", "tanzania": "TZ", "moldova": "MD",
    "laos": "LA", "syria": "SY", "ivory coast": "CI", "macedonia": "MK", "the philippines": "PH",
}
_AREA_WORDS = {
    "worldwide": "global", "global": "global", "anywhere": "global", "international": "global",
    "north america": "north_america", "americas": "americas", "the americas": "americas",
    "europe": "europe", "eu": "europe", "emea": "emea", "latam": "latam", "latin america": "latam",
    "south america": "latam", "apac": "apac", "asia": "apac", "asia pacific": "apac", "asia-pacific": "apac",
}
_REGION_COUNTRIES = ("US", "CA", "AU")   # short region codes are only common in postings for these


def _country_index() -> tuple[dict, dict, dict]:
    names, a2, a3 = {}, {}, {}
    for c in pycountry.countries:
        a2[c.alpha_2] = c.alpha_2
        a3[c.alpha_3] = c.alpha_2
        for n in (c.name, getattr(c, "common_name", None), getattr(c, "official_name", None)):
            if n and "," not in n:
                names[n.lower()] = c.alpha_2
    names.update(_COUNTRY_ALIASES)
    return names, a2, a3


def _region_index() -> tuple[dict, dict]:
    codes, names = {}, {}
    for cc in reversed(_REGION_COUNTRIES):   # earlier countries win shared codes (WA: Washington, not W. Australia)
        for s in pycountry.subdivisions.get(country_code=cc):
            if s.parent_code:
                continue
            short = s.code.split("-", 1)[1]
            codes[short] = (cc, short)
            names[s.name.lower()] = (cc, short)
    names["québec"] = codes["QC"]
    names["washington dc"] = names["washington d.c."] = codes["DC"]
    return codes, names


_COUNTRY_NAMES, _ALPHA2, _ALPHA3 = _country_index()
_REGION_CODES, _REGION_NAMES = _region_index()
_COUNTRY_ALIASES_UPPER = {"UK": "GB", "USA": "US"}
_NOT_COUNTRY = {"LA"}
_CITY_NAMED_LIKE_REGION = {"new york", "washington"}   # "<name>, <other region code>" is still the city   # Los Angeles far more often than Laos

_SEG_SPLIT = re.compile(r"\s*(?:;|\||•|\n|\s/\s|\bor\b)\s*", re.I)
_TOK_SPLIT = re.compile(r"\s*(?:,|/|\(|\)|\[|\]|:|\s[-–—]\s|^[-–—]\s|\s[-–—]$)\s*")
_REMOTE = re.compile(r"\b(fully remote|remote|anywhere|distributed|work from home|wfh|telecommute|telecommuting|virtual)\b", re.I)
_HYBRID = re.compile(r"\bhybrid\b", re.I)
_ONSITE = re.compile(r"\b(on[- ]?site|in[- ]office|in[- ]person)\b", re.I)
_FILLER = re.compile(r"\b(only|based|within|in|from|friendly|preferred|ok|okay|first|eligible|residents?|"
                     r"timezones?|time zones?|hours|location|locations|office|offices)\b", re.I)
_IGNORE = {"multiple", "various", "flexible", "tbd", "n/a", "na", "other", "any", "see description", "global hq"}


class _Loc:
    __slots__ = ("city", "region", "country", "closed")

    def __init__(self):
        self.city = self.region = self.country = None
        self.closed = False

    def empty(self) -> bool:
        return not (self.city or self.region or self.country)

    def out(self) -> dict:
        return {"city": self.city, "region": self.region, "country": self.country}


def _classify(tok: str, cur: _Loc) -> tuple[str, object] | None:
    low = tok.lower()
    if low in _AREA_WORDS:
        return "area", _AREA_WORDS[low]
    if re.fullmatch(r"[A-Za-z]{2}", tok):
        code = tok.upper()
        if cur.city and not cur.region and code in _REGION_CODES:   # "San Francisco, CA" is California
            return "region", _REGION_CODES[code]
        if tok.isupper() and code in _COUNTRY_ALIASES_UPPER:
            return "country", _COUNTRY_ALIASES_UPPER[code]
        if tok.isupper() and code in _NOT_COUNTRY:
            return "city", tok
        if tok.isupper() and code in _ALPHA2:
            return "country", code
        if tok.isupper() and code in _REGION_CODES:
            return "region", _REGION_CODES[code]
        return None
    if re.fullmatch(r"[A-Z]{3}", tok):
        if tok in _COUNTRY_ALIASES_UPPER:
            return "country", _COUNTRY_ALIASES_UPPER[tok]
        if tok in _REGION_CODES and (cur.city or tok not in _ALPHA3):   # NSW, QLD
            return "region", _REGION_CODES[tok]
        if tok in _ALPHA3:
            return "country", _ALPHA3[tok]
    if low in _COUNTRY_NAMES:
        if cur.city and not cur.region and low in _REGION_NAMES:   # "Atlanta, Georgia"
            return "region", _REGION_NAMES[low]
        return "country", _COUNTRY_NAMES[low]
    if low in _REGION_NAMES:
        return "region", _REGION_NAMES[low]
    if low in _IGNORE or not re.search(r"[^\W\d_]", tok) or re.search(r"\d+\s+(more|other)\b|^&", low):
        return None
    return "city", tok


def _is_place(words: list[str], codes_only: bool) -> bool:
    t = " ".join(words)
    if codes_only:
        return bool(re.fullmatch(r"[A-Z]{2,3}", t)) and _classify(t, _Loc()) is not None
    k = _classify(t, _Loc())
    return k is not None and k[0] in ("region", "country")


def _split_glued(tok: str) -> list[str]:
    """'Vancouver BC' -> ['Vancouver', 'BC']; 'BC Toronto' -> ['BC', 'Toronto']. Full names are only split
    off the end, so 'Mexico City' and 'Quebec City' stay whole."""
    words, k = tok.split(), _classify(tok, _Loc())
    if len(words) < 2 or (k is not None and k[0] != "city"):
        return [tok]
    for n in (2, 1):
        if len(words) > n and _is_place(words[-n:], codes_only=False):
            return _split_glued(" ".join(words[:-n])) + [" ".join(words[-n:])]
    if len(words) > 1 and _is_place(words[:1], codes_only=True):
        return [words[0]] + _split_glued(" ".join(words[1:]))
    return [tok]


def _parse_segment(seg: str) -> tuple[list[dict], set[str], dict]:
    """One location string -> (locations, areas, flags{remote,hybrid,onsite})."""
    flags = {"remote": bool(_REMOTE.search(seg)), "hybrid": bool(_HYBRID.search(seg)), "onsite": bool(_ONSITE.search(seg))}
    areas: set[str] = set()
    if re.search(r"\banywhere\b", seg, re.I):
        areas.add("global")
    text = _ONSITE.sub(" ", _HYBRID.sub(" ", _REMOTE.sub(" ", seg)))
    tokens = []
    for raw in _TOK_SPLIT.split(text):
        t = " ".join(_FILLER.sub(" ", raw or "").split()).strip(" .-–—/")
        if t:
            tokens.extend(_split_glued(t))
    locs, cur, region_was_name = [], _Loc(), None

    def flush():
        nonlocal cur
        if not cur.empty():
            locs.append(cur.out())
        cur = _Loc()

    for t in tokens:
        k = _classify(t, cur)
        if k is None:
            continue
        kind, val = k
        if kind == "area":
            areas.add(val)
        elif kind == "city":
            if cur.closed or cur.city or cur.region:
                flush()
            cur.city = t
        elif kind == "region":
            cc, code = val
            if (cur.region and not cur.city and not cur.closed and region_was_name and cur.country == cc
                    and re.fullmatch(r"[A-Z]{2,3}", t)
                    and (code == cur.region or region_was_name.lower() in _CITY_NAMED_LIKE_REGION)):
                cur.city, cur.region = region_was_name, None   # "New York, NY", "Washington, DC"
            if cur.closed or cur.region:
                flush()
            region_was_name = t if not re.fullmatch(r"[A-Z]{2,3}", t) else None
            if cur.country and cur.country != cc:
                flush()
            cur.region, cur.country = code, cc
        else:  # country
            if cur.closed or (cur.country and not (cur.region and cur.country == val)):
                flush()
            cur.country = val
            if cur.city or cur.region:
                cur.closed = True
    flush()
    return locs, areas, flags


def parse_locations(strings: list[str]) -> dict:
    """Location strings -> {locations, areas, remote_countries, remote, hybrid, onsite}."""
    out = {"locations": [], "areas": set(), "remote_countries": set(), "remote": False, "hybrid": False,
           "onsite": False, "explicit_remote": False}
    for s in strings:
        # "Remote (US or Canada)" is one segment: alternatives inside brackets stay together
        s = re.sub(r"\(([^)]*)\)", lambda m: "(" + re.sub(r"\s+or\s+|\s*[/|;•]\s*", ", ", m.group(1)) + ")", s or "")
        for seg in _SEG_SPLIT.split(s):
            if not seg.strip():
                continue
            locs, areas, flags = _parse_segment(seg)
            for loc in locs:
                if loc not in out["locations"]:
                    out["locations"].append(loc)
            out["areas"] |= areas
            if flags["remote"]:
                out["explicit_remote"] = True
                out["remote_countries"] |= {loc["country"] for loc in locs if loc["country"]}
            for f in ("remote", "hybrid", "onsite"):
                out[f] |= flags[f]
    return out


def _scope_from(items) -> set[str]:
    got: set[str] = set()
    for it in items or []:
        p = parse_locations([str(it)])
        got |= p["areas"] | {loc["country"] for loc in p["locations"] if loc["country"]}
    return got


# --- workplace, pay, dates, text, urls -------------------------------------------------------

_WORKPLACE_MAP = {
    "onsite": "onsite", "on site": "onsite", "office": "onsite", "in office": "onsite", "in person": "onsite",
    "hybrid": "hybrid", "remote": "remote", "telecommute": "remote", "fully remote": "remote", "remote ok": "remote",
    "onsite or remote": "remote", "remote or onsite": "remote",   # remote is allowed
}


def norm_workplace(v) -> str | None:
    """Source workplace values (ONSITE, on-site, TELECOMMUTE, ONSITE_OR_REMOTE, ...) -> enum; unknown -> None."""
    if not v:
        return None
    return _WORKPLACE_MAP.get(re.sub(r"[\s_-]+", " ", str(v).strip().lower()))


_PERIOD_MAP = {
    "year": "year", "yearly": "year", "annual": "year", "annually": "year", "annum": "year", "yr": "year",
    "y": "year", "pa": "year", "salary": "year", "month": "month", "monthly": "month", "mo": "month",
    "week": "week", "weekly": "week", "wk": "week", "day": "day", "daily": "day", "hour": "hour",
    "hourly": "hour", "hr": "hour", "h": "hour",
}


def norm_period(v) -> str | None:
    if not v:
        return None
    return _PERIOD_MAP.get(re.sub(r"[^a-z]", "", re.sub(r"^\s*(?:per\s+|an?\s+|/\s*)", "", str(v).lower())))


_CUR_SYMBOLS = {"C$": "CAD", "CA$": "CAD", "CAD$": "CAD", "US$": "USD", "USD$": "USD", "A$": "AUD", "AU$": "AUD",
                "NZ$": "NZD", "S$": "SGD", "HK$": "HKD", "€": "EUR", "£": "GBP", "₹": "INR"}


def norm_currency(v) -> str | None:
    if not v:
        return None
    s = str(v).strip().upper()
    if s in _CUR_SYMBOLS:
        return _CUR_SYMBOLS[s]
    return s if re.fullmatch(r"[A-Z]{3}", s) and pycountry.currencies.get(alpha_3=s) else None


_AMOUNT = re.compile(r"(?<![\w.])(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s*([kKmML])?(?![\w%])")
_MULT = {"k": 1e3, "m": 1e6, "l": 1e5}   # L = lakh (₹12L)
_PERIOD_TEXT = re.compile(r"(?:\bper|\ban|\ba|/)\s*(year|annum|yr|month|mo|week|wk|day|hour|hr)\b|"
                          r"\b(annual(?:ly)?|yearly|monthly|weekly|daily|hourly)\b|\b(p\.?a\.?)(?!\w)", re.I)


def parse_comp(text: str | None) -> dict:
    """Free-text pay -> {comp_min, comp_max, currency, comp_period}; unstated parts are None."""
    out = {"comp_min": None, "comp_max": None, "currency": None, "comp_period": None}
    if not text:
        return out
    t = re.sub(r"\d+(?:\.\d+)?\s*%", " ", text.split("•")[0])
    for sym in sorted(_CUR_SYMBOLS, key=len, reverse=True):
        if sym in (t.upper() if sym.isascii() else t):
            out["currency"] = _CUR_SYMBOLS[sym]
            break
    if not out["currency"]:
        for code in re.findall(r"\b[A-Z]{3}\b", t):
            if norm_currency(code):
                out["currency"] = code
                break
    m = _PERIOD_TEXT.search(t)
    if m:
        out["comp_period"] = norm_period(next(g for g in m.groups() if g))
    nums = []
    for n, mult in _AMOUNT.findall(t):
        nums.append([float(n.replace(",", "")), _MULT[mult.lower()] if mult else None])
    if not nums:
        return out
    if len(nums) >= 2 and (nums[0][1] is None) != (nums[1][1] is None):   # "$75 - 150k"
        known = nums[0][1] or nums[1][1]
        for x in nums[:2]:
            if x[1] is None and x[0] < 1000:
                x[1] = known
    vals = [n * (mult or 1) for n, mult in nums[:2]]
    if len(vals) == 2:
        out["comp_min"], out["comp_max"] = min(vals), max(vals)
    elif re.search(r"\bup to\b|\bmax(imum)?\b", t, re.I):
        out["comp_max"] = vals[0]
    elif re.search(r"\bfrom\b|\bmin(imum)?\b|\bstarting\b|\+", t, re.I):
        out["comp_min"] = vals[0]
    else:
        out["comp_min"] = out["comp_max"] = vals[0]
    return out


def _num(v) -> float | None:
    try:
        return float(str(v).replace(",", "")) if v not in (None, "") else None
    except ValueError:
        return None


_RELATIVE = re.compile(r"(\d+)\s*\+?\s*(minute|hour|day|week|month)s?\s+ago", re.I)


def norm_posted_at(v, seen_at: str | None = None) -> str | None:
    if v in (None, ""):
        return None
    if isinstance(v, (int, float)) or re.fullmatch(r"\d{9,13}(\.\d+)?", str(v).strip()):
        x = float(v)
        if x < 1e8:   # not an epoch (e.g. an age in days): the fetcher converts those
            return None
        x = x / 1000 if x > 1e11 else x
        return datetime.fromtimestamp(x, timezone.utc).isoformat(timespec="seconds")
    s = str(v).strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return s
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        d = d.replace(tzinfo=timezone.utc) if d.tzinfo is None else d.astimezone(timezone.utc)
        return d.isoformat(timespec="seconds")
    except ValueError:
        pass
    base = datetime.fromisoformat(seen_at) if seen_at else datetime.now(timezone.utc)
    low = s.lower()
    if low in ("today", "just now", "just posted"):
        return base.date().isoformat()
    if low == "yesterday":
        return (base - timedelta(days=1)).date().isoformat()
    m = _RELATIVE.search(low)
    if m:
        n, unit = int(m.group(1)), m.group(2).lower()
        delta = {"minute": timedelta(minutes=n), "hour": timedelta(hours=n), "day": timedelta(days=n),
                 "week": timedelta(weeks=n), "month": timedelta(days=30 * n)}[unit]
        return (base - delta).date().isoformat()
    return None


class _Text(HTMLParser):
    BLOCK = {"p", "div", "br", "ul", "ol", "li", "tr", "section", "article", "h1", "h2", "h3", "h4", "h5", "h6",
             "blockquote", "pre", "table", "hr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self._skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip += 1
        elif tag == "li":
            self.parts.append("\n- ")
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self._skip = max(0, self._skip - 1)
        elif tag in self.BLOCK and tag != "li":
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


_TAG = re.compile(r"<\s*/?\s*[a-zA-Z][^>]*>")


def clean_text(s: str | None) -> str | None:
    """Plain text from text or HTML (also HTML that was escaped once, as Greenhouse sends it)."""
    if s is None:
        return None
    if not _TAG.search(s) and _TAG.search(html.unescape(s)):
        s = html.unescape(s)
    if _TAG.search(s):
        p = _Text()
        p.feed(s)
        p.close()
        s = "".join(p.parts)
    else:
        s = html.unescape(s)
    lines = [" ".join(line.split()) for line in s.replace("\r", "\n").replace("\xa0", " ").split("\n")]
    out = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return out or None


def clean_line(s: str | None) -> str | None:
    if s is None:
        return None
    out = " ".join(html.unescape(str(s)).replace("\xa0", " ").split())
    return out or None


_TRACKING = re.compile(r"^(utm_\w+|gclid|fbclid|msclkid|mc_cid|mc_eid|_hs\w+|ref|referrer|gh_src|trk|trackingid)$", re.I)


def clean_url(u: str | None) -> str | None:
    if not u:
        return None
    u = str(u).strip()
    if u.startswith("//"):
        u = "https:" + u
    try:
        parts = urlsplit(u)
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
        return None
    q = urlencode([(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not _TRACKING.match(k)])
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, q, ""))


# --- the stage -------------------------------------------------------------------------------

def _extra(row) -> dict:
    try:
        v = json.loads(row["extra"]) if row["extra"] else {}
        return v if isinstance(v, dict) else {"_value": v}
    except (TypeError, ValueError):
        return {"_raw": row["extra"]}


def normalize_post(row) -> tuple[dict, list[str]]:
    """One posts row -> (clean fields, problems). Pure: no database access."""
    extra = _extra(row)
    f: dict = {
        "company": clean_line(row["company"]),
        "title": clean_line(row["title"]),
        "url": clean_url(row["url"]),
        "apply_url": clean_url(row["apply_url"]),
        "description_text": clean_text(row["description_text"]),
    }
    f["content_hash"] = db.content_hash(f["description_text"]) or row["content_hash"]

    loc_strings = extra.get("locations") or [row["location_raw"] or ""]
    if isinstance(loc_strings, str):
        loc_strings = [loc_strings]
    geo = parse_locations([str(s) for s in loc_strings])
    f["locations"] = json.dumps(geo["locations"], ensure_ascii=False) if geo["locations"] else None
    first = geo["locations"][0] if geo["locations"] else {}
    f["city"], f["region"], f["country"] = first.get("city"), first.get("region"), first.get("country")

    wp = norm_workplace(row["workplace"])
    if wp is None:
        wp = "remote" if geo["remote"] else "hybrid" if geo["hybrid"] else "onsite" if geo["onsite"] else None
    f["workplace"] = wp

    scope: set[str] = set()
    if wp == "remote":
        prior = row["remote_scope"]
        if prior:
            try:
                scope = set(json.loads(prior)) if prior.startswith("[") else _scope_from([prior])
            except ValueError:
                scope = _scope_from([prior])
        scope = scope or _scope_from(extra.get("remote_countries")) or _scope_from(
            [extra["remote_scope_text"]] if extra.get("remote_scope_text") else [])
        if not scope:
            # places named in the remote segment, else (flag only, or "Remote - Multiple Locations") every country listed
            countries = geo["remote_countries"] or {loc["country"] for loc in geo["locations"] if loc["country"]}
            scope = set(countries) | geo["areas"]
    f["remote_scope"] = json.dumps(sorted(scope)) if scope else None

    cmin, cmax = _num(row["comp_min"]), _num(row["comp_max"])
    cur, period = norm_currency(row["currency"]), norm_period(row["comp_period"])
    if cmin is None and cmax is None and extra.get("comp_text"):
        parsed = parse_comp(str(extra["comp_text"]))
        cmin, cmax = parsed["comp_min"], parsed["comp_max"]
        cur, period = cur or parsed["currency"], period or parsed["comp_period"]
    if cmin is not None and cmax is not None and cmin > cmax:
        cmin, cmax = cmax, cmin
    f.update(comp_min=cmin, comp_max=cmax, currency=cur, comp_period=period)
    f["posted_at"] = norm_posted_at(row["posted_at"], row["first_seen_at"])

    problems = []
    if not f["company"]:
        problems.append("no_company")
    if not f["title"]:
        problems.append("no_title")
    if not (f["url"] or f["apply_url"]):
        problems.append("no_url")
    if not (geo["locations"] or f["workplace"] or f["remote_scope"]):
        problems.append("no_location")
    if row["posted_at"] not in (None, "") and f["posted_at"] is None:
        extra["posted_raw"] = row["posted_at"]
    extra.pop("normalize_error", None)
    if problems:
        extra["normalize_error"] = problems
    f["extra"] = json.dumps(extra, ensure_ascii=False) if extra else None
    return f, problems


def normalize(conn, run_id: str | None = None, source: str | None = None, retry_dropped: bool = False) -> dict:
    flt, args = "(? IS NULL OR run_id = ?) AND (? IS NULL OR source = ?)", (run_id, run_id, source, source)
    if retry_dropped:
        conn.execute(f"UPDATE posts SET stage = 'fetched', updated_at = ? WHERE stage = 'dropped' "
                     f"AND json_extract(extra, '$.normalize_error') IS NOT NULL AND {flt}", (db.now(), *args))
    rows = conn.execute(f"SELECT * FROM posts WHERE stage = 'fetched' AND {flt}", args).fetchall()
    unextracted = {r[0] for r in conn.execute("SELECT post_id FROM raw_pages WHERE extracted_at IS NULL")}
    ok = to_extract = dropped = 0
    reasons: dict[str, int] = {}
    for i, row in enumerate(rows, 1):
        fields, problems = normalize_post(row)
        if not problems:
            stage, ok = "normalized", ok + 1
        elif row["id"] in unextracted:
            stage, to_extract = "needs_extraction", to_extract + 1
        else:
            stage, dropped = "dropped", dropped + 1
        for p in problems:
            reasons[p] = reasons.get(p, 0) + 1
        conn.execute(f"UPDATE posts SET {', '.join(f'{k} = ?' for k in fields)}, stage = ?, updated_at = ? WHERE id = ?",
                     (*fields.values(), stage, db.now(), row["id"]))
        if i % 200 == 0:
            conn.commit()
    failed = to_extract + dropped
    out = {"stage": "normalize", "run_id": run_id, "source": source, "checked": len(rows), "normalized": ok,
           "to_extraction": to_extract, "dropped": dropped, "reasons": reasons}
    if rows:
        db.record_stage(conn, run_id=run_id, source=source, stage="normalize", n_in=len(rows), n_out=ok,
                        n_failed=failed, notes=json.dumps({"to_extraction": to_extract, "dropped": dropped, **reasons}))
    conn.commit()
    return out


def main(argv=None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="python -m elastic_match.normalize")
    ap.add_argument("--run-id")
    ap.add_argument("--source")
    ap.add_argument("--retry-dropped", action="store_true")
    ap.add_argument("--db")
    a = ap.parse_args(argv)
    print(json.dumps(normalize(db.connect(a.db), a.run_id, a.source, a.retry_dropped)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
