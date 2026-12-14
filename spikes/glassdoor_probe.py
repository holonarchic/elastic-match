"""Spike: probe Glassdoor's UI-driven job search through the ported browser fetcher (logged out).

Access method: a visible Playwright Chromium opens glassdoor.com/Job/jobs.htm?sc.keyword=&locKeyword=&fromAge=
(it redirects to glassdoor.ca's all-of-Canada search), sets the location through #searchBar-location (type,
pick the matching suggestion, submit, verify the page names it), tries the "Date posted" / "Remote only" chips
when the URL dropped those filters, pages with "Show more jobs" ([data-test="load-more"]), then opens each
kept card's description, pay and rating from the side panel (card click, 2.5 s apart plus jitter; the job page
only when the panel read fails). The error state ("This page
didn't load properly") gets Try again once, then one fresh-tab reload, then Blocked. Challenge wait 60 s,
scratch browser profile and scratch DB (see ported_probe_lib). The owner watches the window; on a failure it
stays open.

Default (small), two passes:
  (a) "small": one phrase, one search (Vancouver, BC), max_results 10, recency week: one results page plus
      up to 10 job pages.
  (b) "paging": the same phrase and search, no max_results, panel and job pages skipped (cards only): up to 3 pages,
      i.e. 2 "Show more jobs" clicks, so the log shows whether load-more works or hits the error state.
--full: the profile's real search shape (every intent phrase x both searches), capped at max_results 10 per
search (one page each), as linkedin_probe.py --full. Writes spikes/results/glassdoor_full_probe.json.

"steps" logs every step of the fetcher (glassdoor._step): the URL opened and where it ended, the location
typed and the suggestions seen, the URL after submitting, the chips, each load-more click and its outcome,
error states, Try again and fresh-tab outcomes, Cloudflare waits (cleared on its own, in the fresh tab, or blocked), and per page every new card's location
and date text (what the include rule saw). Error states, Cloudflare and an unverified location are
screenshotted (spikes/results/screens/glassdoor/).

Usage: python spikes/glassdoor_probe.py [--full]
Writes spikes/results/glassdoor_probe.json.
"""
import sys
import time
from urllib.parse import urlsplit

import ported_probe_lib as lib
from elastic_match.sources import glassdoor

FULL = "--full" in sys.argv
NAME = "glassdoor"
OUT = "glassdoor_full" if FULL else NAME
PHRASES = ["software developer"]
SEARCH = {"location": "Vancouver, BC"}
SHOOT = {"error_state", "try_again", "fresh_tab", "cloudflare", "cloudflare_cleared", "cloudflare_blocked",
         "location_not_verified", "location_box_missing",
         "click_failed", "submitted", "date_chip", "remote_chip"}

recon = {"robots": lib.robots("https://www.glassdoor.com", ["/Job/", "/job-listing/", "/Jobs/", "/partner/"])}
nav: list = []
lib.patch_browser(NAME, nav)
steps: list = []


def _short(url) -> str:
    u = urlsplit(url or "")
    return (u.netloc + u.path + ("?" + u.query if u.query else ""))[:200]


def step(tab, kind, **facts):
    e = {"step": kind, "t": round(time.time(), 1), "after_navigations": len(nav)}
    for k, v in facts.items():
        e[k] = _short(v) if k == "url" else v
    if "user_agent" not in recon:
        try:
            recon["user_agent"] = tab.evaluate("navigator.userAgent")
        except Exception:  # noqa: BLE001
            pass
    if kind in SHOOT:
        e["screenshot"] = lib.shot(tab, f"{kind}")
    steps.append(e)
    if kind not in ("page",):
        print(f"[step] {kind} {({k: v for k, v in e.items() if k not in ('t', 'after_navigations')})}", flush=True)


glassdoor._step = step

# The side panel's markup is unconfirmed: for the first PANEL_DUMPS card clicks, log every [data-test] element
# and id outside the cards (80 chars of text each) and screenshot the page, so the run pins the selectors.
PANEL_DUMPS = 3
PANEL_DUMP_JS = """() => {
  const out = [];
  for (const e of document.querySelectorAll('[data-test], [id]')) {
    if (e.closest('[data-test="jobListing"], li[data-jobid]')) continue;
    const t = (e.innerText || '').replace(/\\s+/g, ' ').trim();
    if (!t) continue;
    out.push({tag: e.tagName.toLowerCase(), data_test: e.getAttribute('data-test'), id: e.id || null,
              text: t.slice(0, 80)});
    if (out.length >= 150) break;
  }
  // the description has no data-test or id (2026-12-13): also log the panel's text blocks by class
  const h = document.querySelector('[data-test="job-details-header"]');
  let box = h;
  while (box && box.parentElement && box.parentElement !== document.body
         && !box.parentElement.querySelector('[data-test="jobListing"], li[data-jobid]')) box = box.parentElement;
  if (box) for (const e of box.querySelectorAll('div, section, article')) {
    const t = (e.innerText || '').replace(/\\s+/g, ' ').trim();
    if (t.length < 200 || e.contains(h)) continue;
    out.push({tag: e.tagName.toLowerCase(), class: String(e.className).slice(0, 120), chars: t.length,
              text: t.slice(0, 80)});
    if (out.length >= 200) break;
  }
  return out;
}"""
panel_dumps: list = []
real_read_panel = glassdoor._read_panel


def read_panel(sp, jid, preselected, rd, t):
    res = real_read_panel(sp, jid, preselected, rd, t)
    if len(panel_dumps) < PANEL_DUMPS:
        d = {"jid": jid, "preselected": preselected, "outcome": res[1],
             "description_chars": len((res[0] or {}).get("text") or ""), "url": _short(sp.url)}
        try:
            d["elements"] = sp.evaluate(PANEL_DUMP_JS)
        except Exception as e:  # noqa: BLE001
            d["elements_error"] = type(e).__name__
        d["screenshot"] = lib.shot(sp, f"panel-{len(panel_dumps)}-{res[1][:20]}")
        panel_dumps.append(d)
        print(f"[panel] {jid} {res[1]} desc={d['description_chars']} elements={len(d.get('elements', []))}", flush=True)
    return res


glassdoor._read_panel = read_panel


def nav_summary(conn, entries: list, step_entries: list) -> dict:
    navs = [n for n in entries if "host" in n]
    blocks = [i for i, n in enumerate(navs) if "error" in n and ("429" in n["error"] or "403" in n["error"])]
    desc = conn.execute("SELECT count(*), sum(description_text IS NOT NULL) FROM posts").fetchone()
    kinds: dict = {}
    for s in step_entries:
        kinds[s["step"]] = kinds.get(s["step"], 0) + 1
    return {
        "navigations": len(navs),
        "search_pages": sum(n["path"].startswith("/Job/") for n in navs),
        "job_pages": sum(not n["path"].startswith("/Job/") for n in navs),
        "status_200": sum(n.get("status") == 200 for n in navs),
        "blocked_status": len(blocks),
        "first_block_at_nav": blocks[0] + 1 if blocks else None,
        "owner_waits": sum("owner_wait" in n for n in entries),
        "steps": kinds,
        "load_more": [s.get("outcome") for s in step_entries if s["step"] == "load_more"],
        "panel": {o: sum(1 for s in step_entries if s["step"] == "panel" and s.get("outcome") == o)
                  for o in sorted({s.get("outcome") for s in step_entries if s["step"] == "panel"})},
        "minutes": round((navs[-1]["t"] - navs[0]["t"]) / 60, 1) if navs else 0,
        "posts_with_description": f"{desc[1] or 0}/{desc[0]}",
    }


def one(label: str, prof, *, skip_job_pages: bool = False) -> dict:
    n0, s0 = len(nav), len(steps)
    real = glassdoor._detail, glassdoor._read_panel, glassdoor.DELAY, glassdoor.JITTER
    if skip_job_pages:   # cards only: no panel clicks, no job pages (a failed read keeps the card data), no wait
        def no_detail(*a, **kw):
            raise RuntimeError("probe: job pages skipped in this pass")
        glassdoor._detail, glassdoor.DELAY, glassdoor.JITTER = no_detail, 0, 0
        glassdoor._read_panel = lambda *a, **kw: (None, "skipped by the probe")
    conn = lib.scratch_db(OUT if FULL else f"{NAME}_{label}")
    try:
        res = lib.run_fetch(glassdoor, prof, conn=conn)
    finally:
        glassdoor._detail, glassdoor._read_panel, glassdoor.DELAY, glassdoor.JITTER = real
    mine = steps[s0:]
    res["nav_summary"] = nav_summary(conn, nav[n0:], mine)
    res["pages"] = [{"page": s["page"], "new_cards": s["new_cards"],
                     "locations": sorted({c["location"] for c in s["cards"]}),
                     "dates": [c["posted"] for c in s["cards"]]} for s in mine if s["step"] == "page"]
    print(label, {k: v for k, v in res.items() if k != "pages"}, flush=True)
    return {"fetch": res, "steps": mine, "panel_dumps": list(panel_dumps), "measured": lib.measure(conn)}


if FULL:
    prof = lib.narrowed_profile(NAME, max_results=10, recency="week")
    plan = glassdoor.br.searches(prof, NAME, None)
    recon["searches"] = len(plan)
    recon["search_url"] = glassdoor.build_search_url(plan[0][0], plan[0][1], 0)
    r = one("full", prof)
    lib.write(OUT, {"recon": recon, "fetch": r["fetch"], "steps": r["steps"], "panel_dumps": r["panel_dumps"],
                    "navigations": nav,
                    "measured": r["measured"]})
else:
    passes = {}
    prof = lib.narrowed_profile(NAME, PHRASES, SEARCH, max_results=10, recency="week")
    recon["search_url"] = glassdoor.build_search_url(PHRASES[0], glassdoor.br.searches(prof, NAME, None)[0][1], 0)
    passes["small"] = one("small", prof)
    if passes["small"]["fetch"]["status"] != "blocked":
        passes["paging"] = one("paging", lib.narrowed_profile(NAME, PHRASES, SEARCH, recency="week"),
                               skip_job_pages=True)
    lib.write(NAME, {"recon": recon, "passes": passes, "navigations": nav,
                     "fetch": {k: v["fetch"]["status"] for k, v in passes.items()},
                     "measured": passes["small"]["measured"]})
