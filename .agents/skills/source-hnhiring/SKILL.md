---
name: source-hnhiring
description: Fetch HN "Who is hiring?" posts from hnhiring.com's month page in a visible Chromium (plain HTTP is blocked by Bunny Shield). Retired in favour of source-hn-whoishiring; use when the Algolia route fails and this fallback is needed, or when it breaks. Don't load it unless a pipeline step or the owner names this source.
disable-model-invocation: true
---

# Source: hnhiring.com (visible Chromium, one month page)

**Retired 2026-12-13 (owner):** [[source-hn-whoishiring]] reads the same posts from the HN Algolia API without a browser (the same 10 kept posts in December 2026). This route stays as a fallback; `status = "retired"` in `config/sources.toml`, and the profile has it `enabled = false`.

**Status:** probe passed 2026-12-13 (`spikes/hnhiring_probe.py`). 2 navigations, both 200, ~7 s. December 2026 was current (no lag). Plain HTTP gets BunnyCDN's "Bunny Shield" JS check (HTTP 403, "Establishing a secure connection ...") on every path, robots.txt included. Code: `elastic_match/sources/hnhiring.py`, `access = "browser"`.

## Access method
1. Homepage `https://hnhiring.com`: take the newest `/month-yyyy` link; `/freelancer/month-yyyy` links are skipped.
2. About 3 s later, the month page `https://hnhiring.com/{month-yyyy}`: every post is a `ul.jobs > li` (223 in December 2026, 123 of them hidden), read in one page-JS pass (`ITEMS_JS`) that returns trimmed fields only.
3. No pagination: one page holds the whole month.
4. The Bunny Shield page is known **by its title only**: the real pages carry the shield script too, so matching `bunny-shield` in the HTML is a false positive. It waits to clear on its own, then gets one fresh-tab retry, then Blocked (decision 29). A 403/429 is Blocked only when the page lacks the site's content (month links / `ul.jobs > li`).

## Fields
- Markup: `li.job > div.container > div.user.green (a = HN username, span.type-info = when) + div.body`. The li's first line is the **username**; the header is the first text of `div.body`.
- Header `Company | Role | Location | ...` -> company, title, location; the include rule reads the role and everything after it.
- When: "about 16 hours ago" for the last day, then an ISO date ("2026-12-11"). Both are parsed.
- ID and URL: month page + `#company-role` fragment. The first body link not on ycombinator.com or hnhiring.com is `extra.resolved_domain`.

## Gotchas
- Job-seeker posts in the "Who wants to be hired?" template (Location / Remote / Willing to relocate / Technologies / Résumé / Email, or "Contact:") turn up in the hiring thread; they are skipped and counted. A few seeker posts with no `|` header still get through ("Hi there, I'm a ..."); the role rule drops them.
- Posts older than `since` are skipped rather than ending the walk: the month is one page already read.

Reference code: `spikes/hnhiring_probe.py`.
