"""Shared harness for probing the sources ported from careerindex (linkedin, indeed, glassdoor, hnhiring,
ycombinator). Each spikes/{name}_probe.py calls the source's existing fetcher, fetch(profile, since, conn=...,
run_id=...), against a scratch SQLite DB in spikes/results/ (never data/elastic-match.db), then measures
what landed there and writes spikes/results/{name}_probe.json. Counts and trimmed fields only.

Ground rules (source-probe skill): 403/429/challenge = stop, never push harder; polite delays; no PII.
For the browser sources the probe:
  - launches plain Playwright Chromium
  - lowers challenge_wait_s to CHALLENGE_WAIT_S (the owner may not be at the computer),
  - uses a scratch browser profile dir (never data/browser/),
  - narrows the profile to one intent phrase and one search.
None of this changes config/settings.toml or the profile file: it patches the loaded objects in memory.
"""
from __future__ import annotations

import copy
import json
import re
import statistics
import sqlite3
import sys
import time
import traceback
from datetime import date, datetime, timezone
from pathlib import Path
from urllib import robotparser
from urllib.parse import urlsplit

import requests

HERE = Path(__file__).parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))
sys.stdout.reconfigure(encoding="utf-8")

from distill_repo import board_of  # noqa: E402  same apply-URL parser as the registry
from elastic_match import db  # noqa: E402
from elastic_match.search_map import Profile, load  # noqa: E402

RESULTS = HERE / "results"
UA = {"User-Agent": "Mozilla/5.0 (compatible; elastic-match-probe/0.1)"}
PROFILE = "tech-vancouver"
CHALLENGE_WAIT_S = 60
KEEP_OPEN_S = 1800   # a failed browser run keeps its window open this long, or until the owner closes it
# The live registry (read-only) for overlap: the main checkout's data dir, or this checkout's.
REGISTRY_DBS = [ROOT / "data" / "elastic-match.db", ROOT / "data" / "autojob.db",
                ROOT.parents[2] / "data" / "elastic-match.db", ROOT.parents[2] / "data" / "autojob.db"]


# One folder per probe script, so probes running in parallel don't number over each other's screenshots.
SHOTS = RESULTS / "screens" / Path(sys.argv[0]).stem.removesuffix("_probe")


def shot(page, label: str) -> str | None:
    """Viewport screenshot to spikes/results/screens/{probe}/{n}_{label}.png (git-ignored); returns the path."""
    try:
        SHOTS.mkdir(parents=True, exist_ok=True)
        path = SHOTS / f"{len(list(SHOTS.glob('*.png'))):02d}_{re.sub(r'[^a-z0-9]+', '-', label.lower())[:40]}.png"
        page.screenshot(path=str(path))
        return str(path.relative_to(HERE))
    except Exception:  # noqa: BLE001
        return None


class Stop(SystemExit):
    pass


# --- recon -------------------------------------------------------------------------------------

def robots(base: str, paths: list[str]) -> dict:
    """robots.txt facts: status, size, and whether User-agent * may fetch each path."""
    try:
        r = requests.get(base.rstrip("/") + "/robots.txt", headers=UA, timeout=20)
    except requests.RequestException as e:
        return {"error": type(e).__name__}
    out = {"status": r.status_code, "bytes": len(r.content)}
    if r.status_code in (403, 429):
        out["note"] = "robots.txt itself answered with a block status"
        return out
    if r.ok:
        rp = robotparser.RobotFileParser()
        rp.parse(r.text.splitlines())
        out["allowed_for_*"] = {p: rp.can_fetch("*", base.rstrip("/") + p) for p in paths}
        out["sitemaps"] = (rp.site_maps() or [])[:5]
        out["disallow_lines"] = sum(1 for l in r.text.splitlines() if l.lower().startswith("disallow"))
    return out


# --- scratch DB + patched profile ---------------------------------------------------------------

def scratch_db(name: str) -> sqlite3.Connection:
    RESULTS.mkdir(exist_ok=True)
    path = RESULTS / f"{name}_probe.db"
    for suffix in ("", "-wal", "-shm"):
        Path(str(path) + suffix).unlink(missing_ok=True)
    return db.connect(path)


def narrowed_profile(source: str, phrases: list[str] | None = None, search: dict | None = None,
                     **source_overrides) -> Profile:
    """The tech-vancouver profile, with (optionally) only `phrases` as intent queries and one search entry."""
    cfg = copy.deepcopy(load(PROFILE).cfg)
    if phrases is not None:
        for k, v in cfg["intents"].items():
            v["queries"] = []
        cfg["intents"]["software"]["queries"] = list(phrases)
    s = cfg["sources"].setdefault(source, {})
    if search is not None:
        s["searches"] = [search]
    s.update(source_overrides)
    return Profile(cfg)


# --- request accounting ------------------------------------------------------------------------

class CountingSession(requests.Session):
    """requests.Session that counts requests per host, keeps `delay` s between non-API requests, and
    stops the probe on 403/429."""

    def __init__(self, delay: float = 3.0, api_hosts: tuple[str, ...] = (), api_delay: float = 0.2):
        super().__init__()
        self.delay, self.api_hosts, self.api_delay = delay, api_hosts, api_delay
        self.log: list[dict] = []
        self._last = 0.0

    def request(self, method, url, *a, **kw):
        host = urlsplit(url).hostname or ""
        gap = self.api_delay if host in self.api_hosts else self.delay
        wait = self._last + gap - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        t0 = time.monotonic()
        r = super().request(method, url, *a, **kw)
        self._last = time.monotonic()
        self.log.append({"host": host, "status": r.status_code, "ms": int((self._last - t0) * 1000)})
        if r.status_code in (403, 429):
            raise Stop(f"HTTP {r.status_code} from {host} after {len(self.log)} requests: "
                       "stopping (never push past bot protection)")
        return r

    def summary(self) -> dict:
        hosts: dict[str, dict] = {}
        for e in self.log:
            h = hosts.setdefault(e["host"], {"n": 0, "statuses": {}})
            h["n"] += 1
            h["statuses"][str(e["status"])] = h["statuses"].get(str(e["status"]), 0) + 1
        return {"requests": len(self.log), "by_host": hosts}


def patch_browser(source: str, nav_log: list):
    """Patch elastic_match.sources._browser for a probe run: plain Chromium, short challenge wait, scratch
    browser profile, and a log of every navigation (url host + path kind + status) and owner-wait."""
    from elastic_match.sources import _browser as br
    base = br.settings()
    br.settings = lambda: base | {"delegate_user_browser_authority": True, "challenge_wait_s": CHALLENGE_WAIT_S}
    br.PROFILE_DIR = RESULTS / "browser"
    real_goto, real_wait = br.goto, br.wait_for_owner

    def goto(page, url, **kw):
        t0 = time.monotonic()
        entry = {"host": urlsplit(url).hostname, "path": urlsplit(url).path[:60], "t": round(time.time(), 1)}
        try:
            resp = real_goto(page, url, **kw)
            entry["status"] = resp.status if resp is not None else None
            try:
                entry["title"] = (page.title() or "")[:80]
            except Exception:  # noqa: BLE001
                pass
            return resp
        except Exception as e:
            entry["error"] = f"{type(e).__name__}: {str(e)[:120]}"
            try:   # what a block page actually holds (trimmed facts only)
                html = page.content()
                entry["block_page"] = {"url_now": page.url[:120], "title": (page.title() or "")[:80],
                                       "html_chars": len(html),
                                       "has_description": "show-more-less-html__markup" in html
                                                          or "description__text" in html,
                                       "has_redirect_script": "location" in html and "<script" in html}
                entry["screenshot"] = shot(page, f"nav-error-{urlsplit(url).hostname}")
            except Exception:  # noqa: BLE001
                pass
            raise
        finally:
            entry["ms"] = int((time.monotonic() - t0) * 1000)
            nav_log.append(entry)

    def wait_for_owner(page, blocked, src, what):
        entry = {"owner_wait": what, "after_navigations": len(nav_log)}
        try:
            entry["url"] = page.url[:120]
            entry["title"] = (page.title() or "")[:80]
        except Exception:  # noqa: BLE001
            pass
        ok = real_wait(page, blocked, src, what)
        entry["cleared"] = ok
        nav_log.append(entry)
        return ok

    br.goto, br.wait_for_owner = goto, wait_for_owner

    # On a failed run (Blocked, error), leave the window open for the owner to examine; close it to finish.
    real_exit = br.Session.__exit__

    def exit_(self, exc_type, exc, tb):
        if exc_type is not None:
            print(f"[probe] {exc_type.__name__}: {exc}", flush=True)
            print(f"[probe] window left open for inspection; close it to finish (max {KEEP_OPEN_S // 60} min)", flush=True)
            tabs = []
            for pg in self.context.pages:
                try:
                    tabs.append({"url": pg.url[:120], "title": (pg.title() or "")[:80],
                                 "screenshot": shot(pg, f"failure-tab{len(tabs)}")})
                except Exception:  # noqa: BLE001
                    pass
            nav_log.append({"kept_open_for_owner": True, "error": f"{exc_type.__name__}: {str(exc)[:120]}",
                            "tabs_at_failure": tabs})
            end = time.monotonic() + KEEP_OPEN_S
            try:
                while time.monotonic() < end and any(not p.is_closed() for p in self.context.pages):
                    self.context.pages[0].wait_for_timeout(1000)
            except Exception:  # noqa: BLE001 - the owner closed the window
                pass
        return real_exit(self, exc_type, exc, tb)

    br.Session.__exit__ = exit_
    return br


def run_fetch(module, profile, *, conn, session=None, since=None) -> dict:
    """Call module.fetch; Blocked / SchemaChanged / Stop are findings, not crashes."""
    from elastic_match.sources import Blocked, SchemaChanged
    t0 = time.monotonic()
    kw = {"session_factory": (lambda: session)} if session is not None else {}
    try:
        res = {"status": "ok", **module.fetch(profile, since, conn=conn, run_id="probe", **kw)}
    except Blocked as e:
        res = {"status": "blocked", "error": str(e)}
    except SchemaChanged as e:
        res = {"status": "schema_changed", "error": str(e)}
    except Stop as e:
        res = {"status": "blocked", "error": str(e)}
    except Exception as e:  # noqa: BLE001
        RESULTS.mkdir(exist_ok=True)
        (RESULTS / f"{module.SOURCE}_probe_traceback.txt").write_text(traceback.format_exc(), encoding="utf-8")
        res = {"status": "error", "error": f"{type(e).__name__}: {str(e)[:200]}"}
    conn.commit()
    res["duration_s"] = round(time.monotonic() - t0, 1)
    return res


# --- measurement --------------------------------------------------------------------------------

def _norm_company(s: str | None) -> str:
    s = (s or "").lower()
    s = re.sub(r"\(.*?\)", " ", s)
    s = re.sub(r"\b(inc|ltd|llc|corp|corporation|co|limited|technologies|technology|labs|software|group|the)\b\.?", " ", s)
    return re.sub(r"[^a-z0-9]+", "", s)


def registry_companies() -> tuple[set[str], str | None]:
    for p in REGISTRY_DBS:
        if p.exists():
            try:
                c = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True)
                names = {_norm_company(r[0]) for r in c.execute("SELECT company FROM boards") if r[0]}
                c.close()
                return names - {""}, p.name
            except sqlite3.Error:
                continue
    return set(), None


def measure(conn, *, today: date | None = None, samples: int = 6) -> dict:
    today = today or datetime.now(timezone.utc).date()
    rows = [dict(r) for r in conn.execute("SELECT company, title, location_raw, scope, intents, url, apply_url, "
                                          "posted_at, description_text, extra FROM posts")]
    out: dict = {"stored": len(rows)}
    if not rows:
        return out
    scopes: dict[str, int] = {}
    for r in rows:
        scopes[r["scope"] or "none"] = scopes.get(r["scope"] or "none", 0) + 1
    out["by_scope"] = scopes
    ages = []
    for r in rows:
        try:
            ages.append((today - date.fromisoformat((r["posted_at"] or "")[:10])).days)
        except ValueError:
            pass
    out["posted_at_present"] = len(ages)
    if ages:
        out["age_days"] = {"median": statistics.median(ages), "max": max(ages), "min": min(ages),
                           "share_under_30d": round(sum(a < 30 for a in ages) / len(ages), 2)}
    out["with_description"] = sum(bool(r["description_text"]) for r in rows)
    out["median_desc_chars"] = int(statistics.median([len(r["description_text"] or "") for r in rows]))
    # employer link: an ATS board in apply_url, url, or the description's links / resolved_domain
    ats: dict[str, int] = {}
    for r in rows:
        extra = json.loads(r["extra"] or "{}")
        cands = [r["apply_url"], r["url"], *(re.findall(r"https?://[^\s\"'<>)]+", r["description_text"] or ""))]
        if extra.get("resolved_domain"):
            cands.append("https://" + extra["resolved_domain"])
        kinds = {board_of(u)[0] for u in cands if u and board_of(u)[1]}
        for k in kinds or {"none"}:
            ats[k] = ats.get(k, 0) + 1
    out["ats_link_in_post"] = ats
    reg, reg_name = registry_companies()
    comps = {_norm_company(r["company"]) for r in rows} - {""}
    out["companies"] = len(comps)
    if reg:
        out["registry"] = reg_name
        out["companies_in_registry"] = len(comps & reg)
        out["companies_new_to_registry"] = len(comps - reg)
    out["samples"] = [{"company": (r["company"] or "")[:40], "title": (r["title"] or "")[:70],
                       "location": (r["location_raw"] or "")[:70], "scope": r["scope"], "posted_at": r["posted_at"],
                       "desc_chars": len(r["description_text"] or "")} for r in rows[:samples]]
    return out


def write(name: str, payload: dict) -> None:
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / f"{name}_probe.json").write_text(json.dumps(payload, indent=1, ensure_ascii=False, default=str),
                                                encoding="utf-8")
    m = payload.get("measured", {})
    print(json.dumps({"fetch": payload.get("fetch"), "stored": m.get("stored"), "by_scope": m.get("by_scope"),
                      "age_days": m.get("age_days"), "ats": m.get("ats_link_in_post"),
                      "new_to_registry": m.get("companies_new_to_registry")}, ensure_ascii=False, default=str))
    print(f"wrote results/{name}_probe.json")
