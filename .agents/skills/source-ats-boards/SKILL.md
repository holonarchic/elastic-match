---
name: source-ats-boards
description: Fetch job posts from a company's public Greenhouse, Lever or Ashby board API (plain JSON, no auth, no browser). Use when an Elastic Match fetcher or agent needs a company's openings and the registry gives an ATS board token, or when guessing/verifying a board slug. Don't load it unless a pipeline step or the owner names this source.
disable-model-invocation: true
---

# Source: Greenhouse / Lever / Ashby public board APIs

**Status:** passed the spike (2026-11-15); built 2026-11-22 as three sources (decision 22): `python -m elastic_match.fetch greenhouse`, `lever`, `ashby`. Shared code in `elastic_match/sources/_board_api.py`. Core source: reliable, free, and no LLM tokens needed to fetch. Coverage is partial: mostly mid-size SaaS. The big Vancouver employers use Workday or their own career sites.

## Endpoints (GET, JSON, no auth)

| ATS | URL | Jobs live at | Location fields |
|---|---|---|---|
| Greenhouse | `https://boards-api.greenhouse.io/v1/boards/{token}/jobs` (add `?content=true` for descriptions) | `.jobs[]`: `id`, `title`, `location.name`, `absolute_url`, `updated_at` | `location.name` (free text) |
| Lever | `https://api.lever.co/v0/postings/{token}?mode=json` | top-level array: `id`, `text` (title), `hostedUrl`, `createdAt` (ms), `descriptionPlain` | `categories.location`, `categories.allLocations`, `workplaceType` (`remote`/`hybrid`/`onsite`) |
| Ashby | `https://api.ashbyhq.com/posting-api/job-board/{token}` | `.jobs[]`: `title`, `jobUrl`, `publishedAt`, `descriptionPlain` | `location`, `secondaryLocations[].location`, `isRemote` |

A 404 or a non-list response means the board doesn't exist under that token. An **empty** board usually means the company moved to another ATS.

## How to run it
- Boards come from the SQLite registry (`boards` table, decision 21), filled by `python -m elastic_match.registry refresh` ([[source-tracker-repos]]) and `python -m elastic_match.registry add URL`. The profile's location rule picks which boards are polled. Don't guess slugs unless you have to: guessing missed 15 of 40 companies.
- Each ATS is its own source, polled by its own source-fetcher subagent at one request per 0.2 s to its host; the three run in parallel. Greenhouse lists have no descriptions: details (`/jobs/{id}?pay_transparency=true`) are fetched only for kept posts without one. Lever answers `200 {"ok": false}` for an unknown board; Ashby lists unlisted posts with `isListed: false` (skipped). Ashby compensation needs `?includeCompensation=true`.
- Measured 2026-11-22 (tech-vancouver): 49 boards in 58 s, 8,853 posts seen, 231 kept, all 231 normalized.
- Wait about 0.2 s between requests. A full run of 40 companies takes about 40 s. No blocks seen.
- One request per board returns every open post, so there's no pagination.
- Code: `elastic_match/sources/{greenhouse,lever,ashby}.py` over `elastic_match/sources/_board_api.py`; tests in `tests/test_board_sources.py`. Spikes: `spikes/ats_probe.py`, `spikes/seniority_scan.py`.

## Gotchas
- **Parse the location exactly:** city, region, country and remote scope. `Remote - US` is not `Remote - Canada`. Matching on "remote" let in US-only and Argentina roles.
- Seniority and years asked are **tags**, not filters (decision 8). Extracting "N years" with a regex is noisy, so tag with an LLM step on trimmed descriptions.
- Title regexes over-match ("engineer" catches biotech and IT roles). Classify roles from the description.

## Output
Normalize to the shared post schema and write to SQLite. Return summaries (counts, new IDs), never raw post dumps (decision 1).

## Search vocabulary
Intents, the include rule (role + location) and this source's vocabulary all come from the **search profile** the coordinator passes in (`config/profiles/{profile}.toml`, default in `config/settings.toml`), in its `[sources.greenhouse]`, `[sources.lever]` and `[sources.ashby]` blocks (`mode = "local"`; boards come from the registry). A profile that doesn't list this source doesn't fetch it. Never hard-code roles or places here. Load with `elastic_match.search_map.load(profile)`: use `include(title, location)` on every post before storing it.
