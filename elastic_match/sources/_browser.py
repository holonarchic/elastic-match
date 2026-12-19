"""Shared Playwright runtime for the browser sources ported from careerindex: linkedin, indeed, glassdoor
(ported from careerindex, 2026-12-13).

Each run opens a visible Chromium window (careerindex launched it headed too), so the owner can watch it
and clear a bot check by hand. The fetch-manager runs these sources from the main session, one at a
time; they are never given to a background source-fetcher subagent.

    python -m elastic_match.sources._browser login indeed     # sign in once; the session persists
    python -m elastic_match.sources._browser logout indeed

Settings come from config/settings.toml [browser]:
    delegate_user_browser_authority
                      Launches the browser the way the owner would use it: AutomationControlled
                      blink feature off, navigator.webdriver reported false, and a desktop Chrome
                      user agent. Owner's call (decision 6); false launches a plain Playwright
                      Chromium.
    challenge_wait_s  how long a run waits for the owner to clear a security check or sign-in wall
    nav_retries       extra tries, with backoff, for a navigation that times out

Sources with a sign-in (indeed, glassdoor) use a persistent browser profile in data/browser/{source}/
(gitignored: it holds the owner's session cookies); a signed-in profile gets more result pages.
"""
from __future__ import annotations

import argparse
import math
import shutil
import sys
import time
import tomllib
from dataclasses import dataclass
from datetime import datetime, timezone

from elastic_match import db
from elastic_match.search_map import CONFIG
from elastic_match.sources import Blocked

ROOT = CONFIG.parent
PROFILE_DIR = ROOT / "data" / "browser"
LOGIN_MARK = ".signed_in"
POLL = 3.0
BACKOFF = 5.0
DEFAULTS = {"delegate_user_browser_authority": True, "challenge_wait_s": 300, "nav_retries": 2}
HIDE_AUTOMATION_ARGS = ["--disable-blink-features=AutomationControlled"]
WEBDRIVER_SCRIPT = "Object.defineProperty(navigator, 'webdriver', { get: () => false })"
LOGIN_URLS = {"indeed": "https://secure.indeed.com/auth",
              "glassdoor": "https://www.glassdoor.com/profile/login_input.htm"}


def settings() -> dict:
    try:
        with open(CONFIG / "settings.toml", "rb") as f:
            cfg = tomllib.load(f).get("browser", {})
    except FileNotFoundError:
        cfg = {}
    return DEFAULTS | cfg


# --- the search plan: careerindex's SearchFilters, filled from the profile --------------------------

@dataclass(frozen=True)
class Filters:
    location: str | None = None
    seniorities: tuple[str, ...] = ()       # decision 8: leave unset; the URL builders still support it
    work_types: tuple[str, ...] = ()        # remote | hybrid | onsite
    recency: str | None = None              # day | week | month
    max_results: int | None = None          # kept posts per term and search

    @property
    def remote_only(self) -> bool:
        return self.work_types == ("remote",)


def recency_since(since: str | None, now: datetime | None = None) -> str | None:
    """The narrowest site recency window that still covers everything since the last good fetch."""
    if not since:
        return None
    try:
        t = datetime.fromisoformat(since.replace("Z", "+00:00"))
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    age = (now or datetime.now(timezone.utc)) - t
    days = age.total_seconds() / 86400
    return "day" if days <= 1 else "week" if days <= 7 else "month" if days <= 30 else None


def searches(profile, source: str, since: str | None) -> list[tuple[str, Filters]]:
    """(term, filters) pairs: every intent phrase (profile.plan) for every entry of the source's `searches`.
    `recency` in the profile wins; otherwise it is derived from `since`."""
    s = profile.sources().get(source, {})
    terms = list(dict.fromkeys(t for qs in profile.plan(source).values() for t in qs))
    recency = s.get("recency") or recency_since(since)
    out = []
    for e in s.get("searches") or [{}]:
        f = Filters(location=e.get("location"), seniorities=tuple(e.get("seniorities", s.get("seniorities", ()))),
                    work_types=tuple(e.get("work_types", ())), recency=e.get("recency", recency),
                    max_results=e.get("max_results", s.get("max_results")))
        out += [(t, f) for t in terms]
    return out


def page_limit(f: Filters, page_size: int, max_pages: int) -> int:
    return min(math.ceil(f.max_results / page_size), max_pages) if f.max_results else max_pages


# --- counts ----------------------------------------------------------------------------------

class Tally:
    def __init__(self, conn, source: str):
        self.conn, self.source = conn, source
        self.fetched = self.kept = self.new = self.role = self.location = 0
        self.notes: list[str] = []
        self.have_desc = {r[0] for r in conn.execute(
            "SELECT id FROM posts WHERE source = ? AND description_text IS NOT NULL", (source,))}

    def has_description(self, job_id: str) -> bool:
        return db.post_id(self.source, job_id) in self.have_desc

    def drop(self, m) -> None:
        setattr(self, m.reason, getattr(self, m.reason) + 1)

    def save(self, job_id: str, fields: dict, *, run_id, profile) -> None:
        self.kept += 1
        self.new += db.upsert_post(self.conn, self.source, job_id, fields, run_id=run_id, profile=profile.name)
        self.conn.commit()
        if fields.get("description_text"):   # a job seen again in a later search of this run needs no detail page
            self.have_desc.add(db.post_id(self.source, job_id))

    def result(self, extra_note: str = "") -> dict:
        notes = "; ".join(n for n in [*dict.fromkeys(self.notes), extra_note] if n)
        return {"fetched": self.fetched, "kept": self.kept, "new": self.new, "needs_extraction": 0,
                "dropped": {"role": self.role, "location": self.location}, "notes": notes}


def location_string(loc: str, f: Filters) -> str:
    """The card's location for the include rule, plus "remote" when the search asked only for remote jobs."""
    return f"{loc} remote".strip() if f.remote_only else loc


# --- the browser -------------------------------------------------------------------------------

class Session:
    """A visible Chromium for one source run. `persistent` keeps cookies in data/browser/{source}/."""

    def __init__(self, source: str, *, user_agent: str | None = None, persistent: bool = False,
                 hide: bool | None = None):     # None: [browser] delegate_user_browser_authority
        self.source, self.user_agent, self.persistent, self.hide = source, user_agent, persistent, hide
        self.signed_in = persistent and (PROFILE_DIR / source / LOGIN_MARK).exists()

    def __enter__(self):
        from playwright.sync_api import sync_playwright
        cfg = settings()
        hide = bool(cfg["delegate_user_browser_authority"]) if self.hide is None else self.hide
        args = HIDE_AUTOMATION_ARGS if hide else []
        opts = {"user_agent": self.user_agent} if hide and self.user_agent else {}   # None: Chromium's own UA
        self._pw = sync_playwright().start()
        try:
            if self.persistent:
                d = PROFILE_DIR / self.source
                d.mkdir(parents=True, exist_ok=True)
                self._browser = None
                self.context = self._pw.chromium.launch_persistent_context(str(d), headless=False, args=args, **opts)
            else:
                self._browser = self._pw.chromium.launch(headless=False, args=args)
                self.context = self._browser.new_context(**opts)
            if hide:
                self.context.add_init_script(WEBDRIVER_SCRIPT)
        except BaseException:
            self._pw.stop()
            raise
        return self

    def __exit__(self, *exc):
        for close in (self.context.close, *( [self._browser.close] if self._browser else [])):
            try:
                close()
            except Exception:  # noqa: BLE001 - the window may already be gone
                pass
        self._pw.stop()
        return False


def goto(page, url: str, *, wait_until: str = "domcontentloaded", timeout: int = 30_000, referer: str | None = None,
         retries: int | None = None):
    """page.goto with retries and backoff on navigation timeouts. Stops on 403/429 (Blocked)."""
    from playwright.sync_api import TimeoutError as PWTimeout
    n = settings()["nav_retries"] if retries is None else retries
    for i in range(n + 1):
        try:
            resp = page.goto(url, wait_until=wait_until, timeout=timeout, referer=referer)
            break
        except PWTimeout:
            if i == n:
                raise
            time.sleep(BACKOFF * 2 ** i)
    if resp is not None and resp.status in (403, 429):
        raise Blocked(f"{resp.status} from {url.split('/')[2]}")
    return resp


def wait_for_owner(page, blocked, source: str, what: str) -> bool:
    """careerindex's onCaptchaRequired: tell the owner, then wait while they clear the check in the window.
    True once `blocked(page)` is false; False after challenge_wait_s. Nothing here solves a check."""
    limit = float(settings()["challenge_wait_s"])
    print(f"[{source}] {what}: clear it in the Chromium window; waiting up to {int(limit)} s", file=sys.stderr, flush=True)
    end = time.monotonic() + limit
    while time.monotonic() < end:
        time.sleep(POLL)
        try:
            if not blocked(page):
                return True
        except Exception:  # noqa: BLE001 - the page is mid-navigation while the owner works
            continue
    return False


def soup(html: str):
    from bs4 import BeautifulSoup
    return BeautifulSoup(html or "", "html.parser")


def text_of(el) -> str:
    """Rough innerText: block text on separate lines."""
    return el.get_text("\n", strip=True) if el is not None else ""


# --- sign-in (careerindex beginLogin) ---------------------------------------------------------

def login(source: str) -> int:
    if source not in LOGIN_URLS:
        print(f"{source} has no sign-in; sources with one: {', '.join(LOGIN_URLS)}", file=sys.stderr)
        return 2
    with Session(source, persistent=True) as s:
        page = s.context.pages[0] if s.context.pages else s.context.new_page()
        try:
            page.goto(LOGIN_URLS[source], wait_until="domcontentloaded", timeout=30_000)
        except Exception:  # noqa: BLE001 - the owner can navigate by hand
            pass
        print(f"Sign in to {source} in the Chromium window, then close the window.", flush=True)
        while s.context.pages:
            time.sleep(1)
    (PROFILE_DIR / source / LOGIN_MARK).write_text(datetime.now(timezone.utc).isoformat(timespec="seconds"))
    print(f"{source}: signed-in profile saved in data/browser/{source}/")
    return 0


def logout(source: str) -> int:
    shutil.rmtree(PROFILE_DIR / source, ignore_errors=True)
    print(f"{source}: browser profile removed")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m elastic_match.sources._browser")
    ap.add_argument("action", choices=["login", "logout"])
    ap.add_argument("source")
    a = ap.parse_args(argv)
    return login(a.source) if a.action == "login" else logout(a.source)


if __name__ == "__main__":
    sys.exit(main())
