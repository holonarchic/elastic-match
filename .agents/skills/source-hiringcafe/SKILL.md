---
name: source-hiringcafe
description: Fetch HiringCafe search results through the owner's real Chrome session by calling the site's Next.js data route with in-page fetch(). Plain HTTP gets Cloudflare 403s. Use when an Elastic Match agent needs HiringCafe jobs or the ATS board tokens they carry. Don't load it unless a pipeline step or the owner names this source.
disable-model-invocation: true
---

# Source: HiringCafe (browser session only)

**Status:** browser probe passed 2026-11-21. **Plain code is blocked:** Cloudflare returns 403 "Just a moment…" after about 15 requests. Never try to get past a challenge or CAPTCHA. If one appears, stop and ask the owner to complete it in their Chrome.

**Target fetcher:** a local Playwright-based MCP drives a real Chrome (the owner's over CDP, or a visible browser with a saved profile), runs the fetch loop below, writes hits straight to SQLite and returns only counts. No stealth plugins. On a challenge it pauses for the owner. Until that MCP exists, the manual browser method below works, for an agent with a browser tool that reaches the owner's Chrome (with none, report the source as deferred), but **never return raw hits into context**: a page is about 250k tokens.

## Access method (inside the owner's Chrome)
1. Open a **new** tab and navigate to `https://hiringcafe.com/`. In the real browser there was no challenge.
2. Read `buildId = window.__NEXT_DATA__.buildId`. It changes on every deploy, so read it fresh each session.
3. Run this JavaScript in the page:
   ```js
   const ss = encodeURIComponent(JSON.stringify({searchQuery: q /*, locations: [...] */}));  // q: each query from the profile plan("hiringcafe")
   const r = await fetch(`/_next/data/${buildId}/classic.json?searchState=${ss}&page=${p}`);
   const pp = (await r.json()).pageProps;
   ```
4. **Pagination:** `page` starts at **0**. Walk pages until `pp.ssrIsLastPage` is true or `pp.ssrHits` is empty. `ssrTotalCount` is approximate: 7,945 claimed, yet page 198 was empty.
5. Wait about 3 s between requests. A run of 16 requests saw no 403s.
6. Return **summaries** from the page script (counts, plus the trimmed fields you need), never the roughly 1 MB raw page, and write to SQLite (decision 1). Close the tab when done.

## Getting data out (decision 13)
No per-posting step is needed: each hit already holds the full posting (`v5_processed_job_data`, `apply_url`, board token). Don't open job pages: robots.txt disallows `/viewjob/`, and every extra navigation risks Cloudflare.

The hits must reach SQLite **in code, never through the session's context**. What a page script returns lands in context, so only counts may come back that way.
- **Pipeline runs use the Playwright MCP only**: it receives the page data in Python and writes it straight to SQLite (`elastic-match.db.upsert_post`), returning counts. Until it exists, HiringCafe is deferred in runs.
- A probe-style check in the browser is fine for development, as long as the script returns only counts.

## searchState
`{"searchQuery": "...", "locations": [...]}`. Without `locations` it defaults to the visitor's geo-IP country:
`{"formatted_address":"Canada","types":["country"],"id":"user_country","address_components":[{"long_name":"Canada","short_name":"CA","types":["country"]}],"options":{"flexible_regions":["anywhere_in_continent","anywhere_in_world"]}}`.
The other UI filters (date posted, experience, salary, workplace) are **not mapped yet**. To map one, apply it in the UI and read the `searchState` in the URL.

## Response
`pageProps`: `ssrHits`, `ssrPage`, `ssrPageSize` (40 cards), `ssrTotalCount`, `ssrIsLastPage`, `ssrError`. `ssrHits` holds about 90–100 hits per page, because duplicate posts are grouped by `collapse_key`. Dedupe on `strict_dedup_cluster_id` (e.g. `grnhse___velora___4507723009`).

Fields on each hit: `id`, `source` (e.g. `grnhse`), `board_token`, `apply_url` (the employer's ATS), `requisition_id`, `is_expired`, `_geoloc`, `enriched_company_data`, `job_information`, and `v5_processed_job_data`, which has 85 fields such as `core_job_title`, `seniority_level`, `min_industry_and_role_yoe`, `workplace_type`, `formatted_workplace_location`, `yearly_min/max_compensation`, `listed_compensation_currency`, `estimated_publish_date`, `job_category` and `technical_tools`. These cover most of our normalize/tag step.

## Use (decision 7, owner to confirm)
Use the posts directly, **and** feed `source` + `board_token` into the registry so [[source-ats-boards]] can poll those boards headlessly.

## Unknowns
How long a session stays valid (only one session of about 10 minutes was observed). Whether plain code works on the data route (untested: blocked as unauthorized access, and robots.txt disallows `?searchState=`/`?page=`). The `insights.json` data route returned 403 even inside the browser.

## Search vocabulary
Intents, the include rule (role + location) and this source's vocabulary all come from the **search profile** the coordinator passes in (`config/profiles/{profile}.toml`, default in `config/settings.toml`), in its `[sources.hiringcafe]` block. A profile that doesn't list this source doesn't fetch it. Never hard-code roles or places here. Load with `elastic_match.search_map.load(profile)`: use `plan("hiringcafe")` for site params and `include(title, location)` on every post before storing it.
