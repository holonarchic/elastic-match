---
name: source-wellfound
description: Fetch startup job posts from Wellfound's public role/location pages with plain HTTP (no login, no browser) by parsing the embedded Next.js Apollo state. Use when an Elastic Match fetcher or agent needs Wellfound jobs, or must route Wellfound posts to their ATS board. Don't load it unless a pipeline step or the owner names this source.
disable-model-invocation: true
---

# Source: Wellfound (public role/location pages)

**Status:** probe passed 2026-11-21. Code only, no login. About 35 requests for a full Vancouver sweep, with no blocks.

## Access method
1. `GET https://wellfound.com/{path}` with plain `requests` and no cookies. Paths:
   - `role/l/{role-slug}/{city}`, e.g. `role/l/software-engineer/vancouver`. Role slugs come from the profile's `plan("wellfound")` and the city from its `city` key
   - `role/r/{role-slug}` (remote; mostly US-only)
   - `location/{city}`
   - Role slugs that worked: software-engineer, full-stack-engineer, backend-engineer, frontend-engineer, android-developer, mobile-developer, data-engineer, machine-learning-engineer, devops-engineer, qa-engineer, plus (2026-11-21) ai-engineer, python-developer, ios-developer, game-developer.
   - **An unknown slug returns 303 → `/location/{city}`.** Fetch with `allow_redirects=False` and treat a 303 as a broken mapping.
2. Take the JSON in `<script id="__NEXT_DATA__">` → `props.pageProps.apolloState.data` (fall back to `apolloState` itself).
3. Jobs are the entries with `__typename == "JobListingSearchResult"`. Companies are `StartupResult`, and each company's `highlightedJobListings[].__ref` (`"...:{jobId}"`) links it to its jobs. `remoteConfig` may be a `{"__ref": ...}` that points into the same map.
4. **Pagination:** `?page=N` starting at 2. Stop when a page is empty, has fewer than 20 jobs, or holds only IDs you've already seen. **Past the last page the site wraps back to page 1.**
5. Wait 4 s between requests. Fail closed on 403/429: stop, and never push past bot protection.

## Fields
`id`, `title`, `description` (markdown), `locationNames`, `acceptedRemoteLocationNames`, `remoteConfig.kind` (`ONSITE`/`REMOTE`/`ONSITE_OR_REMOTE`), `yearsExperienceMin/Max`, `compensation` (a string; parse it), `liveStartAt` (epoch s), `atsSource`.

## Routing (decision 7 verdict)
- `atsSource` set (`AtsIntegration::{Greenhouse,Ashby,Lever,Workable}::Listing`, about 58% of posts): add the company to the registry and fetch from that ATS board ([[source-ats-boards]]). Wellfound is only the discovery path for these.
- `atsSource` null: a native post. Store it with Wellfound as the primary source. **Applying needs a Wellfound login**, so queue it for human submission.

## Gotchas
- Location tags are loose: "Remote worldwide" and multi-city posts show up under Vancouver. Re-check the remote scope.
- Some posts are years old (up to 1,586 days). Flag ghost posts using `liveStartAt`, at 60 days.
- This depends on Next.js/Apollo internals, not a public API. Keep a schema check that fails loudly.

Reference code: `spikes/wellfound_probe.py`. Run it with `python`, not `python -I` (requests lives in user site-packages).

## Search vocabulary
Intents, the include rule (role + location) and this source's vocabulary all come from the **search profile** the coordinator passes in (`config/profiles/{profile}.toml`, default in `config/settings.toml`), in its `[sources.wellfound]` block. A profile that doesn't list this source doesn't fetch it. Never hard-code roles or places here. Load with `elastic_match.search_map.load(profile)`: use `plan("wellfound")` for site params and `include(title, location)` on every post before storing it.
