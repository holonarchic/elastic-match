---
name: source-probe
description: The standard Elastic Match process for testing a new job source and working out its fetch strategy (the access method / happy path) - recon, picking the access route, writing a probe script, measuring, the decision 7 verdict, the report, and packaging the result as a source-* skill. Use whenever the owner names a new job site, board, ATS, API or list to try, or when an existing source breaks and must be re-probed.
---

# Probing a new job source

A probe answers one question: **how will the pipeline fetch this site's posts in production, and can that be relied on?** It does not collect jobs. Posts found during a probe are only evidence of data quality. Decision 4 says a site stays a *candidate* until it passes a probe.

The finished examples are the `source-*` skills (ats-boards, wellfound, builtin, jobfairr, hn-whoishiring, hiringcafe, tracker-repos) and the matching scripts in `spikes/`. Copy them.

## Ground rules (owner decisions)

- **Terms of service:** the owner waived ToS checks for probes on 2026-11-21. Don't stop to read terms. Still record what robots.txt allows and disallows, because it's a cheap fact and the owner may weigh it later (decision 6).
- **Polite rates:** one request every 3–4 s for HTML or undocumented routes, about 0.2 s for official JSON APIs. Cap pages. Probes are small, usually 3–80 requests.
- **Keep context small:** scripts and page JS return counts and trimmed fields, never raw pages. A single HiringCafe page was about 250k tokens.
- **No PII and no secrets** in scripts or results. `spikes/results/` is git-ignored.

## Step 1: Recon (a handful of requests)

Find out what the site exposes before writing a parser:

1. `robots.txt`: allowed paths, disallowed query params, sitemap links.
2. Sitemap (`sitemap.xml`, `.xml.gz`, sitemap index): it often lists every company and job URL with `lastmod`, which gives you enumeration and incremental runs for free (JobFairr).
3. One list page and one detail page, fetched with plain `requests`. Look for:
   - a documented or public API (HN Algolia, ATS board APIs)
   - embedded JSON: `<script id="__NEXT_DATA__">` (Next.js, sometimes Apollo state: Wellfound, HiringCafe), schema.org `JobPosting` / `ItemList` JSON-LD (Built In; watch for `application/ld&#x2B;json`)
   - data attributes on cards (`data-job-id`) in server-rendered HTML
   - **outbound apply links** to an employer ATS. Run them through `board_of()` in `spikes/distill_repo.py`.
4. Where do the posts come from? Employer-written (primary), imported from an ATS (Wellfound's `atsSource`), or re-listed from other boards? This decides the decision 7 verdict.
5. If the page is client-rendered or code gets blocked: open it in a new tab of the owner's signed-in browser, run a search, and read the page's network requests to find the data endpoint. If you have no browser tool, stop here and tell the owner what is left to check. Record its request and response shape.

## Step 2: Choose the access route

Take the first route on this ladder that works (decision 1: code first, browser last):

| Rank | Route | Example |
|---|---|---|
| 1 | Official or public JSON API | HN Algolia, Greenhouse/Lever/Ashby |
| 2 | Sitemap + server-rendered pages | JobFairr |
| 3 | Embedded JSON in HTML (`__NEXT_DATA__`, JSON-LD) | Wellfound, Built In |
| 4 | Plain HTML parsing | JobFairr job pages |
| 5 | Browser session calling the site's own data route with in-page `fetch()` | HiringCafe |
| — | Discovery only: mine apply URLs into the registry, never a post feed | tracker repos |

Prefer routes that let the **site narrow results** (search terms, category, location, date, remote flags) before anything is fetched (decision 8). The intents to translate come from the search profiles in `config/profiles/` (every profile that should use this site): map each enabled intent to the site's own vocabulary (slugs, category paths, query fields) and **verify each value**. Sites often fall back silently on an unknown value (Built In returns the parent category; Wellfound 303s to the location page), so record how to detect a bad mapping. Seniority, years asked and fit are **never** fetch filters. They are tags. If the site lists titles before details (slugs, list cards), match titles before fetching details.

## Step 3: Write the probe script

Create `spikes/{name}_probe.py` in the shape of `builtin_probe.py` and `jobfairr_probe.py`:

- A module docstring describing the access method, plus `Usage: python spikes/{name}_probe.py` and the output path.
- `sys.stdout.reconfigure(encoding="utf-8")`, because the Windows console is GBK.
- `UA = {"User-Agent": "Mozilla/5.0 (compatible; elastic-match-probe/0.1)"}`, `DELAY = 3` and a `MAX_PAGES` cap.
- One `get()` helper that sleeps, then **exits on 403/429** with the message "stopping (never push past bot protection)".
- A pagination walker that stops when a page has **no new IDs**, not when the pager or the total count says so.
- Write the measurements to `spikes/results/{name}_probe.json` and print a short summary.
- Run it with `python spikes/{name}_probe.py`, **not** `python -I`, because `requests` lives in user site-packages.

For a browser route, the "script" is JavaScript run in the page with your browser tool. It must return summaries only. Save the working snippet in the skill.

## Step 4: Measure (the checklist)

Fill in every row. "Unknown" is an acceptable answer, as long as you say why.

| Area | What to record |
|---|---|
| Endpoint | Exact URL patterns, method, required params, auth or cookies (should be none) |
| Native filters | Which parameters narrow by role, location, remote, date; which values worked |
| Data shape | Where the posts live (JSON path / selector), key fields mapped to the shared schema: company, title, location/remote scope, comp, requirements/years, date posted, URL, unique ID |
| Employer link | Is the employer apply URL or ATS board token exposed? (decides registry value and dedupe) |
| Pagination | Param, start index (0 or 1), page size, how to tell the end. Watch for traps: wraparound to page 1 (Wellfound), a pager that overstates the last page (Built In), approximate totals (HiringCafe) |
| Rate & blockers | Requests made, delay, any 403/429/challenge and when it appeared, routes gated even in a browser |
| Volume for target | Posts that pass the active profile's include rule (`elastic_match.search_map`) |
| Freshness | Posted dates available? Median age, share under 30 days, oldest post, expiry fields (`validThrough`, `is_expired`) |
| Overlap | Share of posts that duplicate ATS boards already in the registry; companies new to the registry |
| Label quality | Location/remote labels accurate? ("Remote" that means US-only, Vancouver WA, Ontario CA) |
| Apply path | Automatable via employer ATS, or login on the site → human-submit queue |
| Fragility | Public contract or internal app state (Next.js/Apollo, buildId per deploy)? What schema check the fetcher needs |
| Refresh cadence | How often it changes and how to poll incrementally (sitemap `lastmod`, date params, monthly thread) |

## Lessons from past probes (LinkedIn, 2026-12-13)

How the LinkedIn browser probe went from blocked on every run to 206/206 posts. Apply these to any probe, browser routes most of all.

**Debugging a block**
- **The status code isn't the verdict; the content is.** LinkedIn served full search and job pages with HTTP 429 under a sign-in modal. Before calling a page blocked, check whether the data selector is in it. Record both facts for each block: status, and whether the content was present.
- **Look at the failing page; don't guess.** In probe runs, leave the browser window open on failure until the owner closes it, screenshot every tab (`spikes/results/screens/{probe}/`, git-ignored), and log each tab's URL and title. The owner's look plus the screenshot found both 429 patterns: content under a modal, and a redirect to the homepage when it's really walled. Note that the probe's results tab and its job tab are different tabs.
- **Compare with the owner's own browser.** If a guest Chrome loads the page and the fetcher doesn't, compare what the two send. The hard-coded user agent claimed Chrome 131 while Chromium 160 ran, so it disagreed with the client hints. Never hard-code a user agent in a browser fetcher; log `browser.version` in recon.
- **Rate limits tighten across runs close together.** Runs 1, 2 and 5 within about 25 minutes hit a 429 after 7 job pages, then 3, then on the search page. Keep a per-run table (time, where the block came, what was saved), and space retests out instead of reading one bad run as the site's limit.

**Proving a route**
- **Small, then real shape.** A clean 10-post run is the pass (decision 30), but it says nothing about rate limits. Still run the profile's real search shape (every phrase × every search), capped per search (`--full`), and report navigations, the number of 429s, where the first block came, and posts with descriptions.
- **Count requests per unique post.** Comparing 319 job pages with 206 posts exposed a fetcher that refetched jobs seen in an earlier search of the same run.
- **When everything drops, print what the filter saw.** Indeed's 16/16 location drops came from routing "Vancouver, BC" to the US host. Log card locations before blaming the site.

**Fetcher behaviour on a block**
- **Keep what was already read.** On a block, save the cards already parsed (without descriptions; a later run fills them in), stop requesting, and still end the run `blocked` so `since` doesn't advance past posts that were never read.
- **Retries are the owner's call.** A retry must be bounded (LinkedIn: one fresh tab after 10 s, then stop), documented in the module as an exception to "never retry harder", and covered by a test that counts requests.

**Running probes from the session**
- **Stream background output.** `python probe.py | tail` hides everything until the process exits, including "window left open" messages. Use `PYTHONUNBUFFERED=1` without `tail`, and check progress through the scratch DB (`count(*)`, `max(updated_at)`).
- **A running process keeps the code it started with.** Edits apply to the next run only; say so when the owner is watching the window.
- **Windows console:** one-off prints of page titles need `PYTHONIOENCODING=utf-8` (GBK crashes on characters like ™ or —).

## Lessons from the four-source probes (Indeed, Glassdoor, HN, YC, 2026-12-13)

- **A 0 result is a selector question first.** Indeed's descriptions came back empty because the site had moved to a new layout (`#jobDescriptionText` gone), not because of a wall. Screenshot the page, then list the innermost elements holding most of the text, with their `id`/`data-testid`, in one recon. Select on `data-testid`/ids, never on generated `css-*`/`r-*` classes.
- **Check that the site honoured the search.** Glassdoor redirected `locKeyword=Vancouver, BC` and `p=2` to its all-of-Canada page with a 200. Log the final URL and title of every results page and the card locations; when every card drops on location, the search is wrong, not the filter. If URL parameters are ignored, drive the site's own search box and buttons.
- **Decoy content exists.** Indeed hides cards with made-up job keys; opening one drew a Cloudflare 403. Read card visibility on the live page and never touch a hidden card. Obviously patterned IDs are a cross-check, not the filter.
- **Detect a challenge by the challenge page, not by its script.** hnhiring's real pages carry the Bunny Shield script too; matching it in the HTML stopped a clean run. Match the title.
- **Plain HTTP blocked doesn't mean the site is closed.** hnhiring returned 403 to code and loaded at once in a plain Chromium. Try a browser before failing a source, and compare it with any free API for the same data (the HN Algolia API kept the same posts with no browser).
- **Fixed page sizes on offset APIs.** Algolia pages are offsets of `hitsPerPage`; shrinking it on a later page skips or repeats hits. Keep it fixed and stop on a page with no new IDs.
- **Prefer reads that cost no page load.** Indeed's side panel gives every description from the results page (32 navigations for 101 posts); one job page per post hit Glassdoor's rate limit after 9 pages. Budget sessions per site per day: about 7 Glassdoor sessions in a day drew a Cloudflare check on search and a 429 on job pages.
- **Bot checks** wait to clear on their own, then get one fresh-tab retry, then the run stops `blocked` (decision 29).

## Step 5: Verdict

- **Pass / conditional / fail**, with the one-line reason. **Pass condition (decision 30):** one probe run keeps and stores at least 10 posts, each with a description. Then set `status = "passed"` in `config/sources.toml`.
- **Decision 7 (per source):** discovery only (feeds the company → board registry), direct use (posts stored with this site as primary), or both. A common split is: ATS-backed posts route to their board, native posts are used directly.
- **Code or browser:** a browser route requires the owner's Chrome and can't run as a headless cron job. Say so.
- Verdicts for decision 7 are proposals. **The owner confirms them before any fetcher is built.**

## Step 6: Report to the owner

Start with the access method. Mention jobs last, and only briefly.

```
## {Site}: {one-line verdict}
Access method: {route, endpoint pattern}
Request pattern: {filters, pagination, stop rule, delay}
Data: {where posts live, key fields, employer link yes/no}
Reliability: {requests made, blocks seen, fragility}
Coverage/freshness: {target-profile counts, age, overlap with registry}
Decision 7 proposal: {discovery / direct / both + routing}
What to build: {fetcher outline, schema check, cadence}
Open questions: {unmeasured items}
```

## Step 7: Record it

1. `spikes/sources.md`: a "Probe results" section for the site, and update its row in the adopted list or tier table.
2. `spikes/README.md`: update the "Verdict so far" table.
3. `docs/handoff.md`: update the probe status and next steps if a handoff is active.
4. Add a `[sources.{name}]` block to each profile in `config/profiles/` that should use the site, with the site's mode (native / slug / local / prefilter / discovery) and verified vocabulary per intent. Facts about the site (valid values, traps) go in its skill, not the profile. Run `python -m pytest tests` and, if the site exposes titles and locations, measure the cut the way `spikes/search_map_eval.py` does.
5. **Package the access method as `.agents/skills/source-{name}/SKILL.md`** using the template below, then run `python scripts/sync_agents.py` to copy it to the other agents. If a re-probe changes what we know, update that skill.
6. If the owner made a new decision, add it to `docs/decisions.md` (and its one-line summary to AGENTS.md). Working preferences go there too, not in one agent's own memory.

### Template for `source-{name}/SKILL.md`

```
---
name: source-{name}
description: Fetch {Site} job posts {how: plain HTTP / API / browser session} by {mechanism}. Use when an Elastic Match fetcher or agent needs {Site} jobs{, or the ATS boards they carry}. Don't load it unless a pipeline step or the owner names this source.
disable-model-invocation: true
---

# Source: {Site} ({route in a few words})

**Status:** probe {passed/conditional} {date} (`spikes/{name}_probe.py`). {N} requests {delay} apart, {blocks seen}. robots.txt {allows/disallows}.

## Access method
1. {endpoint + params}
2. {where the data lives + how to parse it}
3. **Pagination:** {param, start, stop rule, traps}
4. Wait {N} s between requests. Fail closed on 403/429.

## Fields
{key fields and their meaning}

## Use (decision 7{, owner to confirm})
{discovery / direct / routing rules; apply path}

## Gotchas
{staleness, location labels, fragility, schema check}

Reference code: `spikes/{name}_probe.py`.
```

Then hand off: fetchers are built later as bulk-fetch MCP tools that write to SQLite and return summaries (decision 1).
