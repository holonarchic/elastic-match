---
name: source-jobfairr
description: Use JobFairr (jobfairr.com), a directory of ~500 Canadian tech companies, via its gzipped sitemap and server-rendered company pages to extract employer ATS boards, and job pages for companies with custom career sites. Use when an Elastic Match agent needs to grow the Canadian company → board registry or fetch JobFairr jobs. Don't load it unless a pipeline step or the owner names this source.
disable-model-invocation: true
---

# Source: JobFairr (sitemap → company pages → employer ATS)

**Status:** probe passed 2026-11-21 (`spikes/jobfairr_probe.py`). About 25 requests 3 s apart and no blocks (Cloudflare sits in front). robots.txt allows company and job pages, `/jobs/{city}` and `?page=`. It **disallows** `seed=`, `random=`, `search=`, `oldest=`, `_=` and `/*/filter_jobs`, so don't use those.

## Access method
1. `GET https://www.jobfairr.com/sitemap.xml.gz`: one gzip file (157 KB) with every URL and its `lastmod`.
   - `/{company}`: company page (504 of them)
   - `/{company}/{job-slug}`: job page (7,548 of them)
   - `/jobs/{city}` and `/companies/...`: listings (skip them; the sitemap already covers everything)
2. **Registry feed:** `GET /{company}`. It's server-rendered, and each of the company's jobs links to the employer's apply URL. Take every external `href` except jobfairr, linkedin, glassdoor and cdn-cgi, and run `board_of()` from `spikes/distill_repo.py` to get the `ats:board` entries. In a sample of 20 companies, 15 had a known ATS (Greenhouse, Ashby, Lever, Workday, SmartRecruiters, Rippling, BambooHR) and 5 were custom (Microsoft, Epic Games, Dapper Labs, Indochino, Kardium/Dayforce).
3. **Direct use** only for companies with a custom ATS: `GET /{company}/{job}`. There's no JSON-LD, so parse the HTML. It shows the title, presence (Remote/Hybrid/Onsite), team, "Posted N Days Ago", "N+ Years Experience", the full description and the Apply link (employer URL).
4. **Incremental runs:** diff the sitemap against the last run and refetch only the companies and jobs with a new `lastmod`. On 2026-11-21, 3,872 of the 7,548 jobs had changed within 30 days.

## Gotchas
- Stale posts are listed (one was 292 days old). Apply the 60-day ghost-job flag.
- Wait about 3 s between requests; a full company sweep is about 504 requests (~25 min). Fail closed on 403/429.
- Feeds [[source-ats-boards]] and the [[source-tracker-repos]] registry; dedupe on the board.

## Search vocabulary
Intents, the include rule (role + location) and this source's vocabulary all come from the **search profile** the coordinator passes in (`config/profiles/{profile}.toml`, default in `config/settings.toml`), in its `[sources.jobfairr]` block. A profile that doesn't list this source doesn't fetch it. Never hard-code roles or places here. Load with `elastic_match.search_map.load(profile)`: use `plan("jobfairr")` for site params and `include(title, location)` on every post before storing it.
