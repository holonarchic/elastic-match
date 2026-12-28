---
name: source-workday
description: Fetch job posts from a company's Workday career site ({tenant}.{wdN}.myworkdayjobs.com) through its public CXS JSON API (plain HTTP POST/GET, no auth, no browser). Use when an Elastic Match fetcher or agent needs a Workday employer's openings and the registry gives a "tenant/wdN/site" board key. Don't load it unless a pipeline step or the owner names this source.
disable-model-invocation: true
---

# Source: Workday career sites (public CXS JSON API)

**Status:** probe passed 2026-12-09 (`spikes/workday_probe.py`, results in `spikes/results/workday_probe.json`): 12 Vancouver/Canada boards, 139 requests 3 s apart, no 403/429/challenge (126 x 200, 12 x 400 from the deliberate limit=50 test, 1 x 404 from the deliberate missing-site test), mean latency 0.7 s. Built 2026-12-09 as `python -m elastic_match.fetch workday` (`elastic_match/sources/workday.py`, tests in `tests/test_workday.py`). robots.txt isn't served (`/robots.txt` answers a JSON 406), so there's nothing to record there. The API is undocumented: it's the JSON the career site's own front end calls.

## Access method
1. Board key from the registry: `tenant/wdN/site` (parsed from apply URLs by `elastic_match.registry.board_of`). Boards come from `registry.boards_for(conn, profile, ("workday",))` (decision 21).
2. List: `POST https://{tenant}.{wdN}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs`, JSON body `{"appliedFacets": {}, "limit": 20, "offset": N, "searchText": "..."}`. Answer: `{total, jobPostings[], facets[], userAuthenticated}`. Each item: `title`, `externalPath` (`/job/{loc-slug}/{title-slug}_{reqId}`), `locationsText`, `postedOn`, `bulletFields` (usually [reqId]), and on some tenants `timeType` / `remoteType`.
3. Detail: `GET https://{tenant}.{wdN}.myworkdayjobs.com/wday/cxs/{tenant}/{site}{externalPath}` -> `jobPostingInfo`: `jobDescription` (HTML), `location`, `additionalLocations[]` (multi-location posts), `timeType`, `startDate` (YYYY-MM-DD, the posting date; on all 21 sampled), `endDate` (sometimes), `postedOn`, `jobReqId`, `country.descriptor`, `externalUrl` (the public post URL, also the apply entry), `remoteType` (rare). Plus `hiringOrganization.name` (a legal entity like "0000050007 Royal Bank of Canada"; use the registry company instead).
4. **Pagination:** `limit` max 20 (`limit: 50` -> HTTP 400 on every board). `offset` starts at 0. Most tenants give `total` only on the first page (0 afterwards); some repeat it (RBC, Expedia). Stop at `offset >= total` from the first page, or on a page with no new `externalPath`. **Trap:** an offset past the end doesn't return empty; it wraps around and serves posts again (offset 2000 on an 848-post board returned 20 posts).
5. Wait between requests (fetcher: `DELAY = 1.0` s, one request at a time per host, `WORKERS = 6` hosts in parallel; probe used 3 s). Fail closed on 403/429 or a challenge page. Unknown site -> `404 {"errorCode": "S21", "message": "not found: Job_Posting_Site_ID=..."}`.

## Native filters (decision 8)
- `searchText` narrows: nonsense text gives total 0 on every board. But it also matches descriptions, and phrases match loosely ("developer" -> 683 of 848 Motorola posts, 39 of 48 at Best Buy with 5% real role matches). Results come by relevance, so the fetcher stops a series on the first page where no title passes the profile's role rule. Measured share of first-page titles passing the role rule for "software engineer": 0-100%, median ~40%.
- Facets (`appliedFacets: {param: [id, ...]}`) work (Canada/Vancouver facets gave exactly the facet count) but **parameter names and value ids differ per tenant**: `locations`, `locationCountry`, `Location_Country`, `Country`/`City`, `primaryLocation`, `locationHierarchy2`, and nested groups (`locationMainGroup`). Not used: no shared vocabulary, and a location facet would hide Canada-remote posts. The include rule does the location cut.
- No date filter: `since` is ignored. Every poll refreshes `last_seen_at`.

## How the fetcher runs a board
1. Blank search page 1 -> board `total` (health) and the first 20 posts.
2. If the board needs no more pages than there are search texts, walk it whole (blank search). Otherwise one series per text from `profile.plan("workday")` (`[sources.workday.params]` in the profile), up to `MAX_PAGES` = 10 per series.
3. `profile.include(title, locationsText)` on each post. `locationsText` reads "N Locations" for multi-location posts (up to 40% of a board); those are judged after the detail call, from `location` + `additionalLocations`.
4. Details only for kept posts without a stored description. Stored at stage `fetched`: `posted_at` = `startDate` (else "Posted N Days Ago" converted; "Posted 30+ Days Ago" is only a bound, kept in `extra.posted_text`), `workplace` = `remoteType` when given, `extra`: `locations`, `time_type`, `req_id`, `country`, `end_date`, `posted_text`.
5. Board health through `registry.record_poll`; `gone` is counted only on boards where every series reached its end.

## Use (decision 7)
Direct feed: Workday is the employer's own ATS (primary). Apply path is the Workday site, reached from `externalUrl` (not probed); Workday normally asks for a candidate account per tenant: a human-submit queue unless the owner grants a channel.

## Gotchas
- **`total` is capped at 2000** (Accenture, NVIDIA): a blank walk of a big tenant can't see everything; search texts are the only way in.
- **Stub items:** a search page can hold an item with only `bulletFields` (no title or path; seen on Allstate at offset 80). The fetcher skips them; a page made only of stubs counts as a bad shape.
- **Slow:** the first live run (tech-vancouver, 28 boards, 12 search texts, DELAY 1 s) took 27 min and saw 5,249 posts, keeping 37. 11 boards stopped a series at the relevance tail or the page cap (`partial`, no `gone` count there). Fewer search texts, or a lower MAX_PAGES, make it faster. The 2026-12-12 run took 31 min (28 boards, 7,675 posts listed, 42 kept); since ELM-25 hosts run 6 at a time, so a run takes about as long as its biggest board (roughly 7 min). Boards listed twice in different letter case are merged by `registry merge-case`.
- **Location labels are messy:** office codes and store numbers ("11954 Brampton", "Toronto - Bay St", "Indiana, US Offsite", "UBC Vancouver Campus - Vancouver, BC, Canada", "Canada - British Columbia - Vancouver"). Remote is usually only a word in the location ("Pennsylvania Remote Work", "Spain - Remote"), rarely a `remoteType` field.
- Site names are case-insensitive (`DanaherJobs` = `danaherjobs`, same total), and the tracker repos list both spellings for ~10 companies, so the registry can hold one board twice. Dedupe merges the posts, but the board is polled twice.
- Big tenants post many sites (`autodesk/wd1/Ext` holds 6 posts; campus, referral and "private" sites exist). Some registry boards are student/referral portals.
- Schema check: list answers must be a dict with a `jobPostings` list and an int `total`; items need `externalPath` and `title`; details need `jobPostingInfo`. When most boards fail it, the fetcher raises SchemaChanged.

Reference code: `spikes/workday_probe.py`, `elastic_match/sources/workday.py`.

## Search vocabulary
Intents, the include rule and this source's search texts come from the search profile (`[sources.workday]`, `mode = "native"`, `[sources.workday.params]` = searchText phrases per intent). Never hard-code roles or places here or in the fetcher (decision 12).
