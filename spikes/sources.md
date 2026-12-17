# Candidate job sites

Status: **draft shortlist, 2026-11-20.** This list ranks job sites by how good their leads are expected to be. A site on it is only a *candidate*. It becomes a source after it passes a probe (decision 4 in [docs/decisions.md](../docs/decisions.md)). The target profile is in [README.md](README.md).

## Adopted list (owner's choice, 2026-11-21)

These five sites are the candidates to build on. Everything below this section is background research and no longer sets the plan.

| # | Site | Focus | Access | Notes / to verify |
|---|---|---|---|---|
| 1 | **HiringCafe** (hiring.cafe) | General tech job discovery | Web app, no documented API | **Probed:** excellent data. Plain code is blocked by Cloudflare, but a **browser session works**: the `_next/data/{buildId}/classic.json` route, 0-based `page`, no 403s (see below) |
| 2 | **Wellfound** | Startups | Public role/location pages, no login | **Probed:** passes for discovery; native posts can be used directly (see below). Applying needs a login |
| 3 | **HNHiring** (hnhiring.com) | Software engineering | Web, built on HN's monthly "Who is hiring?" threads | **Probed:** use the official HN Algolia API instead of hnhiring.com (which lags). 242 posts in November 2026. Use directly (see below). **Fetcher built 2026-12-13** (`hn_whoishiring`, §8); hnhiring.com retired |
| 4 | **Built In** | Technology companies | Server-rendered HTML + JSON-LD | **Probed:** plain code, no blocks, 535 dev jobs for Vancouver + remote. No employer apply link (login to apply). Use directly (see below) |
| 5 | **JobFairr** (jobfairr.com) | Canadian tech companies | Sitemap + server-rendered HTML | **Probed:** 504 companies and 7,548 jobs in the sitemap; company pages link to employer ATS URLs. Registry feed, plus direct use for custom-ATS companies (see below) |

**How these fit decision 7** (amended 2026-11-21): it's decided per source whether an aggregator is used only for discovery or for its posts too. The verdicts are below.

## Probe results (2026-11-21)

### 1. HiringCafe: data is excellent, but automated access is blocked

- **Access:** `hiring.cafe` redirects to `hiringcafe.com`, a Next.js app with search results embedded in `__NEXT_DATA__`. robots.txt allows `/`, `/jobs/*` and `/recently-posted-jobs`. It disallows `?searchState=` and `?page=` (so no search or pagination), `/api/applyclick`, `/company/` and `/viewjob/`.
- **Data quality is the best of any source so far.** Each hit carries the **source ATS and board token** (for example `taleo_careersection` / `socgen`), the employer's own `apply_url`, dedupe cluster IDs, `is_expired`, an estimated publish date, and LLM-extracted fields: seniority level, minimum years in industry and role, workplace type (remote/hybrid/onsite), cities and countries, comp and currency, and visa sponsorship. That is close to our whole planned normalize/tag step.
- **Blocker:** after about 15 polite requests, Cloudflare returned **HTTP 403 "Just a moment…"** challenges. The terms page sits behind the same challenge, so the terms could not be read. I stopped there; getting past the challenge would mean evading bot protection.
- **Coverage:** the SEO pages in the sitemap are US-centric (`ontario-ca` means Ontario, *California*). Plain `/jobs/canada` and `/jobs/vancouver` pages exist but were challenged before they could be read.
- **Browser probe (2026-11-21, owner's Chrome through Claude in Chrome, logged out):** there was **no Cloudflare challenge** in a real browser.
  - **Endpoint:** `GET /_next/data/{buildId}/classic.json?searchState={url-encoded JSON}&page={N}`. This is the Next.js data route behind `/classic?searchState=…`. `buildId` comes from `window.__NEXT_DATA__.buildId` and changes on every deploy. `page` is **0-based**.
  - **searchState:** `{"searchQuery": "...", "locations": [...]}`. When the location is omitted it defaults to the visitor's geo-IP country (`{"formatted_address":"Canada","types":["country"],"id":"user_country","address_components":[{"long_name":"Canada","short_name":"CA","types":["country"]}],"options":{"flexible_regions":[...]}}`). The UI has many more filters (date posted, experience, salary, workplace type and so on) that map to more searchState keys, which are not yet mapped.
  - **Response (`pageProps`):** `ssrHits`, `ssrPage`, `ssrTotalCount`, `ssrPageSize` (40), `ssrIsLastPage`, `ssrCompanyCount`, `ssrError`. A page holds 40 cards, but `ssrHits` has about 90–100 hits because duplicates are grouped under `collapse_key`, and dedupe with `strict_dedup_cluster_id` (e.g. `grnhse___velora___4507723009`). About 1 MB per page.
  - **Hit shape:** `id`, `objectID`, `source` (e.g. `grnhse`), `board_token`, `apply_url` (the employer's ATS URL), `requisition_id`, `is_expired`, `_geoloc`, `enriched_company_data`, `job_information` (title, views/applies/saves), and `v5_processed_job_data` (85 fields: `core_job_title`, `seniority_level`, `min_industry_and_role_yoe`, `workplace_type`, `formatted_workplace_location`, `yearly_min/max_compensation` + `listed_compensation_currency`, `estimated_publish_date`, `job_category`, `technical_tools`, and more).
  - **Pagination:** walk `page` until `ssrIsLastPage` is true or `ssrHits` comes back empty. "software engineer" in Canada reported 7,945 matches, yet page 198 was already empty, so treat `ssrTotalCount` as approximate. Across pages 0, 2, 3, 9, 10 and 50 there were no duplicate IDs.
  - **Rate:** 16 data-route requests from the browser session (3 s apart, ~0.3–0.9 s each) gave **no 403s**. One background prefetch, `_next/data/{buildId}/insights.json`, did return 403 inside the browser, so some routes are gated even there.
  - **Not tested:** whether plain code (`requests`) can call the data route. The Claude Code auto-mode classifier blocked that test as unauthorized access, since Cloudflare had already cut code off at about 15 requests. Session lifetime was not measured either (one session of about 10 minutes).
- **Verdict (updated): usable through a browser-driven session; not usable from plain code.** The happy path is a fetcher that runs inside a real Chrome session (Claude in Chrome / the browser tool): it reads `buildId` from the page, then calls the data route with `fetch()` for each query and page at about 1 request every 3 s, and hands the hits to the normalizer. The `source` + `board_token` fields also feed the company → board registry. That makes HiringCafe **"browser last"** under decision 1: it needs the owner's Chrome open and is not a headless cron job. If a Cloudflare check appears, the owner completes it. **Decision 7 (owner to confirm):** use directly through browser sessions, and also feed board tokens to the registry. The owner still decides whether to try plain code (robots.txt disallows `?searchState=` and `?page=`, and the terms are waived for probes).

### 2. Wellfound: works without login, with real fits, though ~58% of its posts duplicate ATS boards

**Access method (happy path), code only, no browser:**
1. `GET https://wellfound.com/role/l/{role-slug}/{city}` and `/role/r/{role-slug}` (remote), plus `/location/{city}`. Plain `requests`, no login, no cookies. robots.txt allows these paths.
2. Parse the `<script id="__NEXT_DATA__">` JSON → `props.pageProps.apolloState.data`. Take the `JobListingSearchResult` entries (job) and `StartupResult` entries (company; `highlightedJobListings` links the two). `remoteConfig` can be a `__ref` into the same map.
3. Paginate with `?page=N` until a page is short or repeats page 1 (past the last page the site wraps around).
4. Useful fields: `id`, `title`, `description` (markdown), `locationNames`, `acceptedRemoteLocationNames`, `remoteConfig.kind` (`ONSITE`/`REMOTE`/`ONSITE_OR_REMOTE`), `yearsExperienceMin/Max`, `compensation` (a string to parse), `liveStartAt` (epoch), and `atsSource` (`AtsIntegration::{Greenhouse,Ashby,Lever,Workable}::Listing` or null).
5. Route each post: if `atsSource` is set, map it to that ATS board in the registry and fetch it there. If null, it's a native post: store it as Wellfound-primary.
6. Rate: 1 request every 4 seconds, about 35 requests for a full Vancouver sweep, with no blocks seen. Fail closed on 403/429.

Fragility: this depends on Next.js/Apollo internals rather than a public API, so the shape can change without notice. Keep a schema check in the fetcher.

Script: [wellfound_probe.py](wellfound_probe.py), output `results/wellfound_probe.json`. It read 6 public role and location pages (robots.txt allows them) at one request every 4 seconds. **No blocks.**

| Measure | Result |
|---|---|
| Unique jobs / companies | **110 / 53** from 6 pages (first page of each only; pagination not probed) |
| Imported from an ATS | **64 of 110** (Ashby 41, Greenhouse 20, Lever 3), so our own fetchers would get these directly |
| Native Wellfound posts | 46. **Wellfound is the primary source for these**, and applying needs a Wellfound login |
| Companies new to the registry | **46 of 53** (19 backed by an ATS, 27 native only). Name matching is crude |
| Comp stated | 94 of 110 |
| Years asked stated | 43 of 110 |
| Age | median 46 days; 43 posted within 30 days; **stale ones up to 1,586 days** (Amazon 4+ years, Turo ~2 years) |
| Location labelling | Loose: "Remote worldwide" and multi-city posts are tagged Vancouver. The remote role page is mostly US-only |

**Real fits found (Vancouver or Canada-remote, ≤4 years, recent):**
- Picovoice, *Software Engineer*: Vancouver on-site, 2+ years, $75–150k CAD, 4 days old.
- Suger, *QA Engineer*: Vancouver, $80–100k CAD.
- Altinity, *ClickHouse QA Engineer (Python)*: Canada remote, 4 years, $70–100k.
- Palette, *Founding Backend Engineer*: remote Vancouver/Toronto, 3 years, equity only.
- Clarity, *AI Builder*: Vancouver, $85–185k CAD.

Most of the rest is senior or staff level, US-only, or not engineering.

**Run 2 (full sweep):** 10 role slugs in Vancouver, plus remote software-engineer pages and the Vancouver location page, all fully paginated (`?page=N`, which wraps back to page 1 after the last page). About 35 requests, no blocks.

| Step | Jobs |
|---|---|
| All unique jobs (157 companies) | 279 |
| Engineering titles | 209 |
| Vancouver, or remote open to Canada | 61 |
| Posted ≤ 60 days ago | 22 |
| ≤ 4 years asked, or no years and a non-senior title | **15** (about 10 real after reading them by hand) |

- Per-role catalogue sizes in Vancouver are small: SWE 32, full-stack 26, backend 18, frontend 12, mobile 47, data 35, ML 10, DevOps 8, QA 4, Android 2. A full sweep is cheap.
- ATS imports: Ashby 74, Greenhouse 59, Workable 8, Lever 3 (52%). Native posts: 135.
- Staleness is serious: the median age is 65 days, and the oldest post is 2,039 days. Only 91 of 279 were posted within 30 days.
- New fits on top of run 1: You Are So Studios, *Unity Game Developer / Technical Co-Founder* (Vancouver, equity only; a game-studio bonus fit). WorkWhile, *Software Engineer, Fullstack* (includes Toronto).

**Terms:** the owner waived the terms check for this site (2026-11-21).

**Verdict: pass for discovery, conditional for direct use.**
- *Discovery:* yes. It's cheap, robots-compliant, and finds startup boards the registry lacks.
- *Direct use (decision 7):* only for the **native** posts, since for those Wellfound is the primary source. Posts imported from an ATS should map to the ATS board and be fetched there. Applying to native posts needs a login, so they go in the human-submit queue.
- *Before building:* measure weekly churn by rerunning the sweep, and apply the ghost-job age flag (posts over 60 days old). Pagination and role coverage have been probed (run 2).

### 3. HNHiring → HN Algolia API: verified, use the API

Script: [hn_probe.py](hn_probe.py). There were 3 requests and no blocks.
- `search_by_date?tags=story,author_whoishiring` lists the monthly threads. The November 2026 thread is `50338728`, posted 2026-11-02. "Who wants to be hired?" threads share the same author, so filter on the title.
- `search?tags=comment,story_{id}&hitsPerPage=1000` returned all 381 comments on one page. **242 are top-level** (`parent_id == story id`), and those are the posts. `items/{id}` returns the same 242 as `children[]`, with `text`.
- Text is HTML with entities (`&#x2F;`), so unescape it before parsing. Coverage matches the earlier probe: 19 posts mention Canada and 1 mentions Vancouver.
- **Verdict: pass. Use the posts directly**, and add the companies to the registry. hnhiring.com isn't needed.

### 4. Built In (builtinvancouver.org): plain HTML, works, but no employer apply link

Script: [builtin_probe.py](builtin_probe.py). There were about 80 requests 3 s apart (Cloudflare in front) and **no blocks**. robots.txt allows `/jobs` and `/job`.
- **List pages** are server-rendered: `/jobs/{remote|hybrid|office}/{category}/{subcategory}/{experience…}` plus `?daysSinceUpdated={1|3|7|30}`, `&search=`, `&page=N`. Each card carries `data-job-id` and `data-alias="/job/{slug}/{id}"`, and the page embeds a schema.org `ItemList` (name, URL, short summary). Experience aliases are `internship`, `entry-level`, `junior`, `mid-level`, `senior`, `expert-leader` and `not-specified`, and they can be stacked. Pages hold 10 jobs (12 on page 1). Stop at the first page with no new IDs. The pager advertises page 129, but the results end around page 53.
- Counts: dev-engineering has **535** jobs (Vancouver plus remote-in-Canada), 84 posted in the last 7 days. Hybrid + junior/mid-level has **9**, and remote + junior/mid-level has **126**.
- **Detail pages** embed a schema.org `JobPosting`: title, full description, `datePosted`, `validThrough`, `employmentType`, `jobLocationType` (`TELECOMMUTE`), `applicantLocationRequirements` (country), `jobLocation`, and `hiringOrganization.name`. There was no `baseSalary` in the samples. The JSON-LD script tag is written `application/ld&#x2B;json`.
- **No employer apply URL.** "Apply" needs a Built In login (`force-login-before-apply`). One listed post had `validThrough` in the past, so drop posts by `validThrough`.
- **Verdict: pass. Use the posts directly** for Vancouver and Canada-remote (the experience filter is useful), applying through the human-submit queue. Match companies to the registry **by name**, since no board token is exposed. Wherever the ATS board is known, dedupe against it.

### 5. JobFairr (jobfairr.com): Canadian company directory, best registry feed so far

Found it (it is `jobfairr.com`). Script: [jobfairr_probe.py](jobfairr_probe.py). About 25 requests, no blocks. robots.txt is explicit and friendly: company and job pages, `/jobs/{city}` and `?page=` are allowed, while `seed=`, `random=`, `search=` and `/*/filter_jobs` are disallowed.
- **Sitemap** `https://www.jobfairr.com/sitemap.xml.gz`: one gzipped file (157 KB) listing **504 companies** (`/{company}`), **7,548 job pages** (`/{company}/{job}`) and 163 city/listing pages, each with `lastmod`. 3,872 jobs have `lastmod` within the last 30 days.
- **A company page** (server-rendered Rails) links each of its jobs to the **employer's own apply URL**, so one request per company gives exact ATS boards. In a sample of 20 companies: Greenhouse 4, Ashby 4, Lever 3, Workday 2, SmartRecruiters 1, Rippling 1, BambooHR 1, and custom 5 (Microsoft, Epic Games, Dapper Labs, Indochino, Kardium/Dayforce).
- **A job page** has the title, presence (remote/hybrid/onsite), team, "Posted N days ago", "N+ years experience", the full description and the apply link. There's no JSON-LD, so parse the HTML. Stale posts appear (292 days old in one sample).
- **Verdict: pass.** (a) **Registry feed**: walk the sitemap, then each company page, and run `board_of()` on the apply links to get about 500 Canadian companies with exact boards. (b) **Direct use** only for companies with a custom ATS that our fetchers can't read; re-check those with the sitemap's `lastmod`.

### 6. LinkedIn (2026-12-13): pass in a visible browser, logged out

Script: [linkedin_probe.py](linkedin_probe.py) (`--full` for the profile's real search shape), harness [ported_probe_lib.py](ported_probe_lib.py). It runs the ported fetcher (`elastic_match/sources/linkedin.py`) against a scratch DB. robots.txt disallows `/jobs/` for `*` (recorded only; decision 6, owner's call).
- **Access method:** a visible Playwright Chromium (`run: browser`, main session only, not a headless cron job). Search: `www.linkedin.com/jobs/search/?keywords=&location=&f_TPR=&f_WT=&start=`, 25 server-rendered cards a page (`ul.jobs-search__results-list`). Job page: `ca.linkedin.com/jobs/view/{slug}-{id}`, which gives the description (`.show-more-less-html__markup`) and applicant count. No login, no cookies.
- **The 429 trap:** LinkedIn often answers a logged-out page with **HTTP 429 but serves the full content** under a "Sign in to view more jobs" modal. A really walled page has a 429, no content, and a redirect to the homepage. The fetcher now reads a 429 page when its content is there; a page that is really walled gets **one retry in a fresh tab after 10 s** (the owner's call, 2026-12-12, an exception to "never retry harder"). If the retry is walled too, the run stops, and it still saves the cards already read.
- **The runs:**
  - **Old code, runs 1–5:** the fetcher stopped on the status code. Runs 1, 2 and 4 got a 429 after 7, 3 and 0 job pages; run 3 was interrupted; and run 5 got a 429 on the search page itself.
  - **Stale user agent:** the hard-coded user agent claimed Chrome 131 while Chromium 160 ran, so it disagreed with the browser's client hints. With that override removed, small run 6 was clean (10/10 descriptions).
  - **Full-shape runs** (16 phrases × {Vancouver, Canada remote} = 32 searches, max 10 jobs each):
    - Run 1 stopped on a 429 search page that still held its results.
    - Run 2 stopped on a really walled job page.
    - **Run 3: ok.** 351 navigations in 34 min, 40 of them 429s (10 search, 30 job pages), none fatal. **206 posts, 206 with descriptions** (median 5,520 chars).
- **Data:** company, title, location, posted date (183/206 have one; ages 1–7 days with `f_TPR=r604800`), description, applicant count. **No employer apply link**: `apply_url` is the LinkedIn page, so match companies to the registry by name. 139 companies, **112 new to the registry**. Scope: 96 Vancouver, 110 Canada remote; 32 cards dropped by the role rule, 0 by location.
- **Fix found by the probe:** a job that appeared in several searches got its page fetched again each time (319 job pages for 206 posts). `Tally` now remembers descriptions saved in the same run, which should save about 110 requests per run.
- **Verdict: pass.** (It first carried one condition, that the first real daily run also finish without a fatal block; the owner dropped it on 2026-12-17 under decision 30.) **Decision 7 proposal: discovery plus direct.** Posts are stored as fetched; companies feed the registry by name; applying goes through the employer's ATS when the registry knows it, otherwise the human-submit queue.

### 7. Indeed (2026-12-13): pass in a visible browser, logged out

Script: [indeed_probe.py](indeed_probe.py) (`--full` for the profile's real search shape). It runs the ported fetcher (`elastic_match/sources/indeed.py`) against a scratch DB. robots.txt allows `/jobs`, `/viewjob` and `/cmp/`.
- **Host routing (bug fixed):** a non-country location used to go to `www.indeed.com`, so "Vancouver, BC" searched the US site and every card failed the location rule. A place ending in a Canadian province or territory now goes to `ca.indeed.com`, a US state to `www`, a bare country to that country's host.
- **Layout change:** Indeed moved to React Native Web. `#jobDescriptionText` is gone; the description is `.simple-job-description-html`, in the side panel and on `viewjob`. Stable anchors are `data-testid` values; the `css-*`/`r-*` classes are generated. Cards no longer show a posting age, so `posted_at` stays empty and the search's `fromage=7` bounds it.
- **Decoy cards:** results pages carry hidden cards (`display:none`) with made-up job keys (`abcdef0123456789`, `789abcdef0123456`, …). Their click times out, their `viewjob` page 404s, and opening one drew a Cloudflare 403. The fetcher reads each card's visibility on the live page and never counts, stores, clicks or opens a hidden card.
- **The runs:** small run 1 got 0/19 descriptions (old selector); small run 2, 18/20. Full run 1 (32 searches): 106 posts, 98 with descriptions, 48 navigations, one Cloudflare 403 from a decoy. **Full run 2: ok. 32 navigations in 7.5 min (one per search, no job pages), 0 blocks, 32 hidden cards skipped, 101 posts, 101/101 descriptions** from the side panel (median 5,865 chars). Pay on 367/444 cards. Scope: 41 Vancouver, 47 Canada remote, 13 remote unscoped. 67 companies, 51 new to the registry.
- **Data:** company, title, location, pay text (`extra.comp_text`), description. No employer apply link (stored URL `www.indeed.com/viewjob?jk=`), so match companies to the registry by name.
- **Blocks:** content behind a 403/429 is read; a walled page gets one fresh-tab retry after 10 s; a bot check waits to clear on its own, then one fresh-tab retry, then `blocked` (decision 29).
- **Verdict: pass. Decision 7: discovery plus direct**, as for LinkedIn.

### 8. HN "Who is hiring?" fetcher (2026-12-13): `hn_whoishiring` passes; hnhiring.com retired

Scripts: [hn_whoishiring_probe.py](hn_whoishiring_probe.py), [hnhiring_probe.py](hnhiring_probe.py).
- **hnhiring.com:** plain HTTP now gets BunnyCDN's "Bunny Shield" JS check (HTTP 403, "Establishing a secure connection ...") on every path, robots.txt included. A visible Chromium loads it at once: December 2026 was current (no lag), 223 posts on one month page. The browser fetcher passed (2 navigations, 214 parsed, 8 job-seeker posts skipped, 10 kept). Lesson: the loaded pages carry the shield script too, so detect the check by its **title**, never by `bunny-shield` in the HTML.
- **`hn_whoishiring` (Algolia API, ELM-17):** newest `whoishiring` story, then `search_by_date?tags=comment,story_{id}` at a fixed `hitsPerPage=200`, stop on a page with no new objectID; top-level comments only; the previous thread too when `since` predates the newest one. Parsing is hnhiring's `_post` (header split, seeker skip, resolved domain). **3 API calls, 3 s, no browser.** December 2026: 366 comments, 223 top-level, 215 parsed, 8 seekers skipped, 92 pass the role rule, **10 kept (7 Canada remote, 3 wide remote), the same 10 as the hnhiring.com run**. Real HN item IDs and links; 192 posts with a location (hnhiring: 173).
- **Verdict: `hn_whoishiring` pass, used directly** (it runs unattended in a background source-fetcher). **hnhiring retired by the owner** (same posts, needs a browser); its code stays as a fallback.

### 9. YC job stories (2026-12-13): pass, low volume

Script: [ycombinator_probe.py](ycombinator_probe.py). The official HN Algolia API, `search_by_date?tags=job&hitsPerPage=30&page=N&numericFilters=created_at_i>{cutoff}`, then one plain-HTML GET of the job page for each post that passes the role rule. 9 requests, all 200. robots.txt on ycombinator.com allows `/companies/*/jobs/*`.
- **Paging bug fixed:** the old loop shrank `hitsPerPage` near the cap, which shifts Algolia's offsets. Every page is now 30, and the walk stops on a page with no new objectID.
- **Headlines:** HN titles are headlines ("Product and Agent Infra Engineers"), so the role rule reads them with plurals singularized and "MTS" spelled out; the stored title is unchanged.
- **Volume:** 16 stories in 30 days (3.8 a week), median age 18 days, mostly US/UK on-site. 0 Vancouver or Canada-remote fits; every page that could be read was dropped correctly. 4 drops were blind (JavaScript pages or no URL) and are counted as `blind_location`.
- **Verdict: pass** (owner-confirmed as a validation test; 0 fits is acceptable). **Decision 7: both, owner-confirmed.** A role-passing post on an ATS the pipeline fetches (Ashby, Greenhouse, Lever, Workday) goes to the `boards` registry instead of being read blind, and the post isn't stored (the board's own source fetches it). The probe routed 2 Ashby boards (`ashby:zeit-ai`, already known; `ashby:weave-os`, new). ycombinator.com and company-site posts are used directly.

### 10. Glassdoor (2026-12-13): pass in a visible browser, logged out (decision 30)

Script: [glassdoor_probe.py](glassdoor_probe.py) (`--full` for the real search shape). robots.txt allows `/Job/`, `/job-listing/` and `/Jobs/`.
- **URL search doesn't work.** `jobs.htm?sc.keyword=&locKeyword=Vancouver, BC&fromAge=7` redirects (200) to `www.glassdoor.ca/Job/canada-…-SRCH_IL.0,6_KO7,25.htm`, all of Canada, dropping the location and the date; `p=2` redirects to the same page. So the fetcher drives the UI:
  - type the place into `#searchBar-location` (the `[data-test="location-search-input"]` box is hidden), pick the suggestion by keyboard ("Vancouver, BC (Canada)"), and check the page names the place (`…vancouver-…-SRCH_IL.0,9_IC2278756…`, "651 software developer jobs in Vancouver, BC");
  - the "Date posted" chip (`?fromAge=7`) and, for remote searches, "Remote only"; cards count as remote only when that filter is verified;
  - page with `[data-test="load-more"]` "Show more jobs"; stop on no new job IDs. Overlays (a "Recent searches" dropdown, a "Never Miss an Opportunity" job-alert modal) cover buttons: Escape, close, click once more;
  - the "Zzzzzzzz… didn't load properly" error state gets one "Try again", then one fresh tab, then `blocked`.
- **Card ages** read as "5d", "24h", "30d+" (the last stays empty). Card links point to `fr.glassdoor.ca`; job pages are opened on the results host instead.
- **The runs:** small run 1 (URL route): 30 cards, all Canada-wide, 0 kept. Recon: typing the place once drew a Cloudflare "Just a moment…" (4th session in 10 min). Small run 2: location verified, 10 posts with descriptions after a Cloudflare check on a job page that cleared by itself. Small run 3: search clean, date verified, 9/10 descriptions, then **HTTP 429** on the 10th job page ("Help Us Protect Glassdoor … unusually high number of requests"), after about 7 Glassdoor sessions that day. Small run 4 (side-panel descriptions, after 10 hours): an **interactive Cloudflare "Humans only — Verify you are human"** check on the first navigation; it didn't clear by itself, the fresh-tab retry met it too, and the run stopped `blocked` with 0 posts (decision 29). The check page showed a different IP address from the morning's 429 page, so the session was probably on another network or a VPN.
- **Descriptions now come from the side panel** (click the card, wait until the panel shows that job, "Show more" `[data-test="show-more-cta"]`), with the job page as a fallback. The description has no data-test or id: `[class*="JobDetails_jobDescription"]` (pinned by `panel_dumps`, evening 2026-12-13).
- **Evening runs, usual network (2026-12-13):** small run A: 10/10 descriptions, all from job pages (panel selectors wrong), a Cloudflare check that cleared by itself. Small run B (panel fixed): **10/10 posts with descriptions, 9 from the side panel**, 3 navigations, no blocks; "Show more jobs" paged 66 cards. **Full run:** 17 searches, 47 panel reads, 9 job pages after card clicks that timed out, then a **429 on the 10th job page**; stopped `blocked` with **99 posts** kept. 2 searches ran Canada-wide because the location-box click timed out. Fixes since (untested live): one retry for a failed card click and for the location box.
- **Verdict: pass** (decision 30, 2026-12-17: a probe run stored 10 posts with descriptions). Known limit: a full-shape run can stop on a 429 after about 10 job pages, keeping what it read. **Decision 7: discovery plus direct** (owner-confirmed 2026-12-17), as for LinkedIn and Indeed.

## What makes a lead "effective"

A site scores well when most of these hold:

1. **Primary or near-primary.** The employer wrote the post on its own ATS or careers page. Each hop away from the employer (reposts, scraped mirrors, staffing agencies) adds stale, duplicate and fake posts.
2. **A cost or check on posting.** Paid posting, employer verification or an ATS contract keeps out LMIA sellers and scammers. Free posting with open access is where scams gather.
3. **Freshness signals.** A real posted date, plus closing posts promptly.
4. **Fit to the target.** Software roles, Vancouver or Canada-remote, and intermediate level.
5. **Automated access that is allowed.** A public API or feed is best. Pages behind a login or scraping that breaks the terms count against a site (decision 6).

Even primary sources aren't clean. Greenhouse itself estimates that about 18–22% of the listings on its platform are not tied to real hiring. So ghost-job signals (age, reposts, open longer than 60 days) are still needed at the normalize step, whatever the source.

6. **Time to apply.** Forum reports say LinkedIn posts collect about 100 applications within 1–2 hours, and AI auto-apply bots now flood ATS forms. Seeing a post early is a real advantage, and polling the employer's ATS directly gives it.

**About the evidence.** Most of the published "best job boards in Canada" rankings are vendor listicles and often sponsored. The rankings below rest on how each site works (where its posts come from, who can post), checked against forum opinion (next section). Claims I couldn't verify are marked.

## What forums say (2026-11-21)

Reddit is blocked for my search tool, so this comes from Hacker News, Blind and the survey data those threads cite. **r/cscareerquestionsCAD still needs a manual read by the owner.**

| Claim | Strength | Evidence |
|---|---|---|
| **Referrals beat every board** | Strong and consistent | HN "what's working" thread: every interview one person had in a year came from referrals. Survey numbers vary but point the same way: cold-application callback rates of about 2–5% against 40–60% for referrals (Jobvite), and a 30% hire rate for referrals against 7% for all other methods (Gem 2025). |
| **Applying on the company's careers page beats the big boards** | Moderate. It's one vendor dataset with unknown methodology, but Blind posters agree | 1.2M tracked applications: careers pages 6.87% interview rate, Indeed 2.92%, LinkedIn 1.95%. A Blind thread on Canadian job sites says go straight to career pages (Shopify, Amazon, Microsoft in Vancouver) and that LinkedIn is thin for Vancouver. |
| **LinkedIn is full of reposts and ghost jobs** | Strong as anecdote | HN: "the majority of jobs on LinkedIn right now seem to be reposts"; one poster says ghost listings wasted about 6 months of their search; fake posts harvest personal data. Blind users want plugins to hide reposts. A minority view says LinkedIn has the least spam and the best suggestions. A small 250-application test even found LinkedIn ahead of Indeed. |
| **Indeed screens applications with AI and carries cloned scam posts** | Moderate | HN: "almost every application that goes through that site is also AI filtered". CBC/FTC: scammers copy real employers' old ads (Bell, Scotiabank) and repost them on Indeed and LinkedIn. |
| **HN "Who is hiring?" is the best tech board** | Strong, long-running | Repeatedly named the best board in HN threads. (The separate "Who *wants* to be hired" threads now draw scam replies.) |
| **HiringCafe is the board least flooded with spam** | Moderate | Top answer in HN "job boards not flooded with spam" and named again in the 2026 "job boards good these days" thread. The creator scraped about 1.6M jobs and uses an LLM to extract the fields. One person got an interview from a cold application there. There are complaints about bugs (wrong filter counts). |
| Dice gets recruiter calls | Weak, US | One HN commenter. The calls are from agency recruiters, which doesn't suit this profile. |
| Even careers pages go stale | Data | HN discussion of a study: 28% of postings on company career sites had been open over 90 days. That supports a ghost-job flag at 60 days. |
| Eluta.ca, BCTechJobs.ca, Adzuna | **No forum evidence found** | Only probe data will settle these. |

**What this means for the shortlist:**
- Fetching straight from employer ATS feeds (Tier 1) is backed by both the data and forum opinion. It is also the fastest way to see new posts, which matters against bot floods.
- HiringCafe moves up as a discovery source.
- LinkedIn and Indeed stay discovery-only at most. Neither is a place to apply.
- Referrals win by a wide margin, and no fetcher captures them. That argues for the brand and outreach pillar: tag posts at companies where the owner has a contact.

## Tier 1: primary sources (the employer's own ATS)

These are the core, and they cost no tokens. They are fed by the board registry ([distill_repo.py](distill_repo.py)).

| Site | Access | Status | Notes |
|---|---|---|---|
| Greenhouse | Public board JSON API | **Passed** | Mid-size SaaS |
| Lever | Public postings API | **Passed** | Some boards are empty because the company has moved to another ATS |
| Ashby | Public posting API | **Passed** | Startups and scale-ups |
| Workday | `*.myworkdayjobs.com` CXS JSON endpoint (undocumented) | **Probe next** | About half of the Canadian companies in the registry (169 of 330), including the large Vancouver employers |
| SmartRecruiters | Public postings API | Probe | Shows up in the registry. The run 1 misses may sit here |
| Workable | Public widget/account JSON | Probe | Small and mid-size firms |
| iCIMS, BambooHR, Rippling | Careers HTML, with JSON on some | Later | Each is a few percent of the registry. Use the careers-page watcher |
| Company careers pages (custom) | HTML fetch + diff | Build after discovery | Clio, Shopify, EA and other in-house sites |

## Tier 2: curated or direct-from-employer sites (for discovery)

These sites find companies and boards for the registry. Under decision 7 the post itself is still collected from the primary source.

| Site | Why it's credible | Access | Fit / caveats | Action |
|---|---|---|---|---|
| **Eluta.ca** | Canadian search engine that indexes employers' own career sites, not job boards. Run by the Canada's Top 100 Employers project since 2006 | No public API. Results redirect to the employer site | Strongest Canadian discovery candidate. Its scale claims are self-reported. Check the terms before automating (decision 6) | **Probe:** how many Vancouver dev employers does it find that the registry lacks? |
| **HiringCafe** | Collects from company career pages. Says it skips aggregators and filters out ghost jobs, scams and offshore body shops | Web app, no documented API | Reviews are thin (and some are written by competitors). Unverified whether it reads ATS feeds directly | Probe for Vancouver coverage; use as a discovery list |
| **Levels.fyi Jobs** | Tech-only, salary-aware, aimed at engineers | Web, no public API | About 518 SWE listings from 152 companies in Greater Vancouver right now. 81% are mid to staff level. Where it gets posts is unverified | Use as discovery: compare its company list with the registry |
| **HN "Who is hiring?"** | Founders post directly; small shops | Official Algolia API | **Already probed:** ~20 Canada mentions a month, 0–1 for Vancouver. Good for Canada-remote | Keep for remote roles |
| **YC Work at a Startup** | Only YC companies can post | Public listing, login needed to apply | Mostly US. Canada-remote coverage unknown | Low-priority probe |
| **Wellfound** (ex-AngelList Talent) | Startup-only, with a company profile per post | Login required | Has Vancouver listings. Decision 1 puts sites behind a login last | Later; owner's call |
| **Welcome to the Jungle** (absorbed Otta in 2024) | Curated and reviewed by hand | Web | UK/US focus. Reviews are mixed: fewer posts now show salaries, and applicants report ghosting | Low priority |
| **BCTechJobs.ca** | BC-local; BC Tech calls it the largest local tech job board. Posting is paid (about C$219 per post), which deters scams | Web | Small and mid-size BC tech firms, which are hard to reach elsewhere. Run by BC Jobs Online (bcjobs.ca) | **Probe:** volume and overlap with the registry |
| **We Work Remotely / Remote OK** | Paid posting, remote-only | RSS/JSON feeds | Mostly US-only remote, so remote scope must be checked on every post | Probe the feeds; filter hard to Canada |
| **GitHub tracker repos** (SimplifyJobs etc.) | Curated | Raw JSON | **Already in use** for the registry | Add more repos |

## Tier 3: large general boards (high volume, high noise)

| Site | Notes | Action |
|---|---|---|
| **LinkedIn** | Where most employers and recruiters post. Has many reposts, promoted posts and ghost jobs. No public jobs API, and scraping breaks its terms | Owner's call (decision 6). If used, only for discovery: map each post to the company's primary board |
| **Indeed** (also Glassdoor; Workopolis is now an Indeed white label) | Biggest Canadian reach, including small shops. Mixes in staffing agencies and reposts. The public Publisher API was retired around 2023–24. Current APIs are for employers, partner-gated or paid | Owner's call. Treat Glassdoor and Workopolis as duplicates of Indeed, not separate sources |
| **Adzuna** | An aggregator with an **official API and a free tier** that supports Canada (`/jobs/ca/search`). Quality and duplication are unknown | **Probe** (already planned): how deep is the Vancouver coverage, how many listings are duplicates or agency posts, and how much does it add beyond the registry? |
| Talent.com, Jooble | Aggregators that re-list other boards | Skip unless Adzuna proves aggregators add value |

## Rejected

| Site | Reason |
|---|---|
| **Job Bank Canada** (jobbank.gc.ca) | Full of LMIA-driven and questionable listings. CAFC and CBC report that fake LMIA offers are among the most common job scams in Canada. Lookalike sites such as canadajobbank.org add more confusion. Almost no useful tech roles (from the earlier spike) |
| **Monster / CareerBuilder** | Filed for Chapter 11 in June 2025. The core job board was sold to JobGet. Long a low-signal aggregator |
| **Workopolis** | Not a separate source: a white-label front end for Indeed |
| **Hired.com** | Gone. Wound down in 2020 and later absorbed by Adecco. The domain redirects to LHH |
| **ZipRecruiter** | US-centric. "Vancouver" results mix in Vancouver, WA |
| **Dice** | US-centric and heavy with staffing agencies (my assessment, not verified for Canada) |
| **Generic Canadian niche boards** (ITjobs.ca, Techjobs.ca / the Jobs.ca network) | Show up mainly in vendor listicles. Volume and quality are unverified, and the leads are likely recycled. Revisit only if Tier 1 and 2 leave gaps |

## Probe order

1. **Workday** fetcher spike (the biggest coverage gap).
2. **Eluta.ca** and **BCTechJobs.ca**: can they discover Vancouver employers the registry lacks? (Check the terms first.)
3. **Adzuna API**: does an aggregator add anything beyond the registry? (Count duplicates, agency posts and freshness.)
4. **SmartRecruiters / Workable** public APIs: cheap wins for the registry.
5. **HiringCafe** (backed by forum opinion), then **Levels.fyi**: compare their company lists with the registry.
6. Remote feeds (WWR, Remote OK) with strict Canada-eligibility filtering.

For each probe, measure: Vancouver and Canada-remote dev posts found, how many are new to the registry, scam, agency and duplicate rates, posted-date freshness, and whether automated access is allowed.

## Sources

- [Eluta.ca overtakes Monster.ca (Newswire)](https://newswire.ca/news-releases/elutaca-overtakes-monsterca-job-search-539578282.html), [Betterteam: Eluta](https://www.betterteam.com/ca/eluta-ca)
- [HiringCafe review (Jobright, a competitor)](https://jobright.ai/blog/hiringcafe-review-2026-features-pros-cons-and-alternatives/), [Is HiringCafe legit](https://remote100k.com/blog/is-hiringcafe-legit)
- [Levels.fyi: SWE jobs in Greater Vancouver](https://www.levels.fyi/jobs/title/software-engineer/location/greater-vancouver)
- [Wellfound: Vancouver](https://wellfound.com/location/vancouver), [Otta vs Wellfound (CB Insights)](https://www.cbinsights.com/compare/otta-1-vs-wellfound), [Welcome to the Jungle reviews (Trustpilot)](https://nl-be.trustpilot.com/review/otta.com)
- [BC Tech: BCTechJobs.ca](https://wearebctech.com/member-marketplace-bc-tech-jobs/), [Betterteam: BCTechJobs](https://betterteam.com/ca/bctechjobs-ca)
- [Roam Jobs: remote job boards in Canada](https://roamjobs.com/guides/getting-hired/best-remote-job-boards-in-canada/), [Manatal: tech job boards Canada](https://www.manatal.com/blog/tech-job-boards-canada)
- [Ghost job (Wikipedia)](https://en.wikipedia.org/wiki/Ghost_job), [Fortune: spotting ghost jobs](https://fortune.com/2025/01/28/how-to-spot-ghost-job-listings)
- [CBC: fake LMIA job sales](https://www.cbc.ca/lite/story/1.7253257), [Money.ca: CAFC job scam warning](https://money.ca/employment/canada-job-scams-fraud-cafc-warning-2025), [Moving2Canada: Job Bank legit or scam](https://moving2canada.com/features/canada-job-bank-legit-or-scam/)
- [Bloomberg Law: CareerBuilder + Monster bankruptcy](https://news.bloomberglaw.com/bankruptcy-law/careerbuilder-monster-files-for-bankruptcy-plans-asset-sale), [Workopolis (Wikipedia)](https://en.wikipedia.org/wiki/Workopolis), [Underdog.io: Vettery and Hired](https://underdog.io/blog/the-rise-and-fall-of-vettery-and-hired)
- [Indeed Sponsored Jobs API docs](https://docs.indeed.com/sponsored-jobs-api/), [100hires: Indeed API guide](https://100hires.com/indeed-api.html)
- [Adzuna developer overview](https://developer.adzuna.com/overview)
- Forum threads: [HN: job boards good these days (2026)](https://news.ycombinator.com/item?id=49816567), [HN: job boards not flooded with spam](https://news.ycombinator.com/item?id=44815871), [HN: job seekers, what's working](https://news.ycombinator.com/item?id=46588695), [HN: Hiring Cafe](https://news.ycombinator.com/item?id=42803304), [HN: scraped 1.6M jobs](https://news.ycombinator.com/item?id=42806955), [HN: LinkedIn ghost jobs](https://news.ycombinator.com/item?id=48884204), [HN: 28% of career-site posts open 90+ days](https://news.ycombinator.com/item?id=49818698), [HN: Who wants to be hired spam](https://news.ycombinator.com/item?id=50142714), [Blind: best job sites for Canada](https://www.teamblind.com/post/best-job-sites-for-canada-23wfbw8t), [Blind: reposted jobs plugin](https://www.teamblind.com/post/can-someone-please-develop-a-chrome-plugin-to-hide-reposted-jobs-on-linkedin-pbsr6zp7)
- Callback data (vendor sources, treat cautiously): [Interview Guys: applications to get hired](https://blog.theinterviewguys.com/how-many-applications-it-takes-to-get-hired-in-2025/), [Referrals land more IT jobs](https://thisisanitsupportgroup.com/blog/referrals-land-more-it-jobs-than-resumes-2026/), [Indeed vs LinkedIn test](https://www.autoapplymax.com/blog/indeed-vs-linkedin-which-is-better)
- [CBC: fake job postings using real company names](https://amp.cbc.ca/news/canada/calgary/unemployed-calgary-job-seekers-online-scams-1.5484202), [FTC: scammers hijacking job ads](https://www.consumer.ftc.gov/consumer-alerts/2023/05/scammers-are-hijacking-job-ads-heres-how-spot-fakes)
