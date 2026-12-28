---
name: source-tracker-repos
description: Distill GitHub job-tracker repos (e.g. SimplifyJobs) into the company → ATS board registry by parsing apply URLs. Discovery only, never a post feed. Use when an Elastic Match agent needs to grow or refresh the board registry, or to extract an ATS and board token from any apply URL. Don't load it unless a pipeline step or the owner names this source.
disable-model-invocation: true
---

# Source: GitHub tracker repos → board registry (discovery only)

**Status:** run 2026-11-15. One repo (SimplifyJobs/New-Grad-Positions, 18.7k listings) gave 3,971 companies, 3,208 with a parsed board. In Canada: 330 companies, 259 with a parsed board. In Vancouver: 66 and 48. **Decision 7 default:** the repos are only for discovery. We poll the primary boards ourselves and see posts before the repo does.

## Access method
1. `GET https://raw.githubusercontent.com/SimplifyJobs/New-Grad-Positions/dev/.github/scripts/listings.json`. One request, no auth. Each item has `company_name`, `url` (apply link), `locations[]` and `company_url`.
2. Parse the ATS and board identifier from each `url`:

| ATS | Pattern | Board id |
|---|---|---|
| greenhouse | `(boards\|job-boards)(.eu)?.greenhouse.io/{token}` (also `embed/job_board?for={token}`) | token |
| lever | `jobs.lever.co/{token}` | token |
| ashby | `jobs.ashbyhq.com/{token}` | token |
| workday | `{tenant}.{wdN}.myworkdayjobs.com/[xx-XX/]{site}` | `tenant/wdN/site` |
| smartrecruiters | `(jobs\|careers).smartrecruiters.com/{co}` | co |
| workable | `apply.workable.com/{co}` | co |
| icims / bamboohr | `{co}.icims.com` / `{co}.bamboohr.com` | co |
| rippling | `ats.rippling.com/{co}` | co |
| anything else | — | `custom` (needs the career-page watcher) |

3. Merge the results into `spikes/results/registry.json`, one entry per company: `boards` (a set of `ats:board`), `canada` and `vancouver` flags from the locations, and `sources`.

## Notes
- The slugs are **exact**: they fix the misses from guessing slugs (D-Wave, Fortinet, Diligent).
- Workday is the largest board type, about half of the Canadian companies, so a Workday fetcher is the next priority. Only Greenhouse, Lever and Ashby have proven fetchers so far ([[source-ats-boards]]).
- This repo is US- and new-grad-centred. Add more repos to `SOURCES` for wider coverage.
- The same URL parser applies to any apply link we come across: HN posts, Wellfound `atsSource`, HiringCafe `apply_url`.

Code: `elastic_match/registry.py` (`python -m elastic_match.registry refresh`; repo URLs in `config/sources.toml` `[tracker_repos] urls`). It writes the SQLite `boards` table (decision 21) and keeps each company's posted locations as a sample, which profiles use to pick boards. `spikes/distill_repo.py` and `spikes/results/registry.json` are the superseded prototype. Measured 2026-11-22: 18,530 listings, 3,355 boards.

## Search vocabulary
Intents, the include rule (role + location) and this source's vocabulary all come from the **search profile** the coordinator passes in (`config/profiles/{profile}.toml`, default in `config/settings.toml`), in its `[sources.tracker_repos]` block. A profile that doesn't list this source doesn't fetch it. Never hard-code roles or places here. Load with `elastic_match.search_map.load(profile)`: use `plan("tracker_repos")` for site params and `include(title, location)` on every post before storing it.
