"""Spike: probe Indeed's job search through the ported browser fetcher (logged out).

Access method: a visible Playwright Chromium opens {host}/jobs?q=&l=&fromage=&remotejob=&start= (the
fetcher routes "Vancouver, BC" to ca.indeed.com by its province, "Canada" to ca.indeed.com with no `l`),
reads the cards in one pass, then for each kept card (3 s apart) clicks it and reads the side panel; an
empty panel falls back to {host}/viewjob?jk= in a second tab, 3 s later (a request of its own).

Default (small): one phrase, max_results 10, logged out (1 page), two passes: (a) the profile's
"Vancouver, BC" as the fetcher builds it, (b) the profile's "Canada" + remote. Stops after a blocked pass.
--full: the profile's real search shape (every intent phrase x every search), max_results 10 per search,
one run. Writes spikes/results/indeed_full_probe.json.

Diagnostics: card locations, dates and pay as parsed, and for the first 3 cards their data-testids and
text (to fix the date selector); hidden (decoy) cards skipped, with why and the patterned-key
cross-check (each of the 16 hex digits once), plus any patterned key that was visible; every side-panel read (its step:
ok / no_link / click_failed / navigated / stale / empty); on an empty panel, the counts of the panel
selectors, the frames holding #jobDescriptionText, the URL, open tabs, and a screenshot
(spikes/results/screens/indeed/); every job-page fallback (chars read or error); and a navigation summary.
Security-check waits (left to clear on their own; the owner doesn't clear them) are logged in
`navigations` as check_wait entries. Challenge wait 60 s, scratch browser profile and scratch DB (see ported_probe_lib).

Usage: python spikes/indeed_probe.py [--full]
Writes spikes/results/indeed_probe.json.
"""
import sys
import time
from urllib.parse import urlsplit

import ported_probe_lib as lib
from elastic_match.sources import indeed

FULL = "--full" in sys.argv
NAME = "indeed"
OUT = "indeed_full" if FULL else NAME
PHRASES = ["software developer"]
SEARCHES = {"city": {"location": "Vancouver, BC"},
            "canada_remote": {"location": "Canada", "work_types": ["remote"]}}
MAX_SHOTS = 6
# What might hold the job panel (current and older layouts); counted on every empty panel.
PANEL_SELECTORS = {
    "description_new": ".simple-job-description-html",
    "description_heading": '[data-testid="vj-job-description-heading"]',
    "viewjob_main": '[data-testid="viewjob-main-content"]',
    "description": "#jobDescriptionText",
    "description_wrap": ".jobsearch-JobComponent-description",
    "job_component": ".jobsearch-JobComponent",
    "pane_wrapper": "#jobsearch-ViewjobPaneWrapper",
    "right_pane": ".jobsearch-RightPane",
    "vjs_container": "#vjs-container",
    "panel_iframe": "iframe#vjs-container-iframe",
    "viewjob_iframe": "iframe[src*='viewjob']",
    "dialog": "[role='dialog']",
    "auth_input": "#login-email-input",
    "any_card": "[data-jk]",
}

recon = {"robots": lib.robots("https://ca.indeed.com", ["/jobs", "/viewjob", "/cmp/"])}
nav: list = []
lib.patch_browser(NAME, nav)
diag = {"card_locations": [], "cards_with_date": 0, "cards_with_pay": 0, "cards": 0, "card_markup": [], "panel": [],
        "job_page": [], "hidden": [], "patterned_visible": [], "visibility_unread": 0, "browser": None}
CARD_SAMPLES = 3   # cards per pass whose data-testids and text are logged (to fix the date selector)

_extract = indeed.extract_cards


def extract_cards(html):
    cards = _extract(html)
    diag["cards"] += len(cards)
    diag["cards_with_date"] += sum(c["posted_at"] is not None for c in cards)
    diag["cards_with_pay"] += sum("pay" in c for c in cards)
    diag["card_locations"].extend(c["location"][:50] for c in cards)
    if len(diag["card_markup"]) < CARD_SAMPLES:
        s = indeed.br.soup(html)
        for c in cards[:CARD_SAMPLES - len(diag["card_markup"])]:
            a = s.select_one(f'a[data-jk="{c["jk"]}"]')
            li = a.find_parent("li") if a is not None else None
            if li is None:
                continue
            diag["card_markup"].append({
                "posted_at": c["posted_at"], "pay": c.get("pay"),
                "testids": [[e.get("data-testid"), " ".join(e.get_text(" ").split())[:80]]
                            for e in li.select("[data-testid]")][:30],
                "text": " ".join(li.get_text(" ").split())[:400]})
    return cards


def _count(page, sel) -> int | None:
    try:
        return len(page.query_selector_all(sel))
    except Exception:  # noqa: BLE001
        return None


def panel_state(page, jk) -> dict:
    out = {"url": page.url[:160], "vjk_in_url": f"vjk={jk}" in (page.url or ""),
           "counts": {k: _count(page, s) for k, s in PANEL_SELECTORS.items()},
           "card_link": _count(page, f'a[data-jk="{jk}"]')}
    try:
        frames = page.frames
        out["frames"] = len(frames)
        out["frames_with_description"] = [f.url[:100] for f in frames[1:]
                                          if any(_count(f, s) for s in indeed.DESCRIPTION_SELECTORS)]
        out["tabs_open"] = len(page.context.pages)
        out["viewport"] = page.viewport_size
    except Exception:  # noqa: BLE001
        pass
    return out


_read_panel = indeed._read_panel


def read_panel(page, jk):
    if diag["browser"] is None:
        try:
            diag["browser"] = {"user_agent": page.evaluate("navigator.userAgent"), "viewport": page.viewport_size}
        except Exception:  # noqa: BLE001
            diag["browser"] = {}
    t0 = time.monotonic()
    r = _read_panel(page, jk)
    entry = {"step": r["step"], "chars": len(r["text"] or ""), "ms": int((time.monotonic() - t0) * 1000)}
    shots = sum("screenshot" in e for e in diag["panel"])
    if not r["text"]:
        entry["state"] = panel_state(page, jk)
        if shots < MAX_SHOTS:
            entry["screenshot"] = lib.shot(page, f"empty-panel-{r['step']}")
    elif not any(e["step"] == "ok" and "screenshot" in e for e in diag["panel"]):
        entry["screenshot"] = lib.shot(page, "panel-ok")   # one good panel, for comparison
    diag["panel"].append(entry)
    return r


_job_page = indeed._job_page


def job_page(dp, url):
    entry = {"host": urlsplit(url).hostname}
    try:
        raw = _job_page(dp, url)
        entry["chars"] = len(raw or "")
        if not raw and sum("screenshot" in e for e in diag["job_page"]) < MAX_SHOTS:
            entry["screenshot"] = lib.shot(dp, "empty-job-page")
        return raw
    except Exception as e:
        entry["error"] = f"{type(e).__name__}: {str(e)[:120]}"
        raise
    finally:
        diag["job_page"].append(entry)


def patterned(jk: str) -> bool:
    """Cross-check only (not the filter): the decoy keys seen so far use each of the 16 hex digits once."""
    return len(jk) == 16 and len(set(jk.lower())) == 16


_visible_cards = indeed.visible_cards


def visible_cards(cards, vis):
    shown, hidden = _visible_cards(cards, vis)
    if vis is None:
        diag["visibility_unread"] += 1
    for c in hidden:
        diag["hidden"].append({"jk": c["jk"], "why": (vis or {}).get(c["jk"], "not in live page"),
                               "patterned": patterned(c["jk"]), "company": c["company"][:40]})
    diag["patterned_visible"] += [c["jk"] for c in shown if patterned(c["jk"])]
    return shown, hidden


_check_clears = indeed._check_clears


def check_clears(page, what):
    """Log each wait for a security check to clear on its own, beside the navigations."""
    entry = {"check_wait": what, "after_navigations": len(nav)}
    try:
        entry["title"] = (page.title() or "")[:80]
    except Exception:  # noqa: BLE001
        pass
    t0 = time.monotonic()
    entry["cleared"] = ok = _check_clears(page, what)
    entry["waited_s"] = round(time.monotonic() - t0, 1)
    if not ok:
        entry["screenshot"] = lib.shot(page, "check-did-not-clear")
    nav.append(entry)
    return ok


indeed.extract_cards, indeed._read_panel, indeed._job_page = extract_cards, read_panel, job_page
indeed._check_clears = check_clears
indeed.visible_cards = visible_cards


def nav_summary(navs: list) -> dict:
    navs = [n for n in navs if "host" in n]
    blocks = [i for i, n in enumerate(navs) if "error" in n and ("429" in n["error"] or "403" in n["error"])]
    return {"navigations": len(navs), "hosts": sorted({n["host"] for n in navs}),
            "search_pages": sum(n["path"].startswith("/jobs") for n in navs),
            "job_pages": sum(n["path"].startswith("/viewjob") for n in navs),
            "status_200": sum(n.get("status") == 200 for n in navs), "blocked_status": len(blocks),
            "first_block_at_nav": blocks[0] + 1 if blocks else None,
            "minutes": round((navs[-1]["t"] - navs[0]["t"]) / 60, 1) if navs else 0}


def steps(entries: list) -> dict:
    out: dict = {}
    for e in entries:
        out[e["step"]] = out.get(e["step"], 0) + 1
    return out


def run(label, prof) -> dict:
    for v in diag.values():
        if isinstance(v, list):
            v.clear()
    diag["cards"] = diag["cards_with_date"] = diag["cards_with_pay"] = diag["visibility_unread"] = 0
    n0 = len(nav)
    plan = indeed.br.searches(prof, NAME, None)
    conn = lib.scratch_db(f"{NAME}_{label}")
    res = lib.run_fetch(indeed, prof, conn=conn)
    desc = conn.execute("SELECT count(*), sum(description_text IS NOT NULL) FROM posts").fetchone()
    res["posts_with_description"] = f"{desc[1] or 0}/{desc[0]}"
    res["nav_summary"] = nav_summary(nav[n0:])
    res["panel_steps"] = steps(diag["panel"])
    res["job_page_reads"] = {"n": len(diag["job_page"]), "with_text": sum(bool(e.get("chars")) for e in diag["job_page"]),
                             "errors": sum("error" in e for e in diag["job_page"])}
    res["cards_with_date"] = f"{diag['cards_with_date']}/{diag['cards']}"
    res["cards_with_pay"] = f"{diag['cards_with_pay']}/{diag['cards']}"
    res["hidden_cards_skipped"] = len(diag["hidden"])
    res["hidden_not_patterned"] = sum(not h["patterned"] for h in diag["hidden"])
    res["patterned_but_visible"] = len(diag["patterned_visible"])
    res["visibility_unread_pages"] = diag["visibility_unread"]
    print(label, res, flush=True)
    return {"searches": len(plan), "search_urls": [indeed.build_search_url(t, f, 0) for t, f in plan][:4],
            "fetch": res, "browser": diag["browser"], "card_locations": list(diag["card_locations"])[:60],
            "card_markup": list(diag["card_markup"]), "hidden_cards": list(diag["hidden"]),
            "patterned_visible": list(diag["patterned_visible"]),
            "panel_reads": list(diag["panel"]), "job_page_reads": list(diag["job_page"]),
            "measured": lib.measure(conn)}


passes = {}
if FULL:
    passes["full"] = run("full", lib.narrowed_profile(NAME, max_results=10, recency="week"))
else:
    for label, search in SEARCHES.items():
        passes[label] = run(label, lib.narrowed_profile(NAME, PHRASES, search, max_results=10, recency="week"))
        if passes[label]["fetch"]["status"] == "blocked":
            break
first = next(iter(passes.values()))
lib.write(OUT, {"recon": recon, "passes": passes, "navigations": nav,
                "fetch": {k: v["fetch"] for k, v in passes.items()} if not FULL else first["fetch"],
                "measured": first["measured"]})
