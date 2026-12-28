---
name: source-builtin
description: Fetch Built In Vancouver (builtinvancouver.org) job posts with plain HTTP by parsing server-rendered list pages and schema.org JobPosting JSON-LD on detail pages. Use when an Elastic Match fetcher or agent needs Built In jobs, or Vancouver / Canada-remote posts filtered by experience level. Don't load it unless a pipeline step or the owner names this source.
disable-model-invocation: true
---

# Source: Built In Vancouver (plain HTML + JSON-LD)

**Status:** probe passed 2026-11-21 (`spikes/builtin_probe.py`). About 80 requests 3 s apart and no blocks (Cloudflare sits in front). robots.txt allows `/jobs` and `/job`.

## List pages
`GET https://builtinvancouver.org/jobs/{remote?}/{category}/{subcategory?}/{experience…}?daysSinceUpdated=N&search=...&page=N`
- The path segments are built in this order and are all optional:
  - remote preference: `remote`, `hybrid`, `office`
  - category: e.g. `dev-engineering`
  - experience (stackable): `internship`, `entry-level`, `junior`, `mid-level`, `senior`, `expert-leader`, `not-specified`
  - subcategory (verified 2026-11-21): `dev-engineering/{mobile,artificial-intelligence,qa,devops}` and `data-analytics/data-engineering` work. **An unknown subcategory silently returns the whole parent category** (`android`, `ios`, `front-end`, `back-end`, `full-stack`, `machine-learning` all do). Check that the page `<title>` names the subcategory.
- `daysSinceUpdated` takes 1, 3, 7 or 30. The location defaults to the site's city (Vancouver, plus remote roles open to Canada).
- Cards: `data-job-id="{id}"`, with the link in `data-alias="/job/{slug}/{id}"`. The page also embeds a schema.org `ItemList` (name, URL, summary).
- **Pagination:** `&page=N`, with 10 jobs a page (12 on page 1). Stop at the first page with no new IDs. Ignore the pager's last-page number: it advertised page 129, but results ended around page 53.
- Sizes on 2026-11-21: dev-engineering 535 jobs, of which 84 were posted in the last 7 days. `remote/dev-engineering/junior/mid-level` had 126 and `hybrid/.../junior/mid-level` had 9.

## Detail pages
`GET /job/{slug}/{id}`. Parse `<script type="application/ld&#x2B;json">` (note the entity-encoded `+`) and find the `@graph` item with `@type == "JobPosting"`. Fields: `title`, `description` (HTML), `datePosted`, `validThrough`, `employmentType`, `jobLocationType` (`TELECOMMUTE` means remote), `applicantLocationRequirements.name` (e.g. `CAN`), `jobLocation.address`, `hiringOrganization.name`, `industry`. There was no `baseSalary` in the samples.

## Gotchas
- **No employer apply URL is exposed.** Apply needs a Built In login, so route posts to the human-submit queue. Match the company to the registry **by name** to dedupe against ATS-sourced posts.
- Drop posts whose `validThrough` is in the past: listed posts can be expired.
- Wait about 3 s between requests. Fail closed on 403/429.
- Decision 8: filter with the site's own parameters (remote preference, category, `daysSinceUpdated`), then apply the keyword include rule. **Don't** use the experience path segments as a filter: seniority is a tag. If you want them for a targeted query, run a broad query alongside.

## Search vocabulary
Intents, the include rule (role + location) and this source's vocabulary all come from the **search profile** the coordinator passes in (`config/profiles/{profile}.toml`, default in `config/settings.toml`), in its `[sources.builtin]` block. A profile that doesn't list this source doesn't fetch it. Never hard-code roles or places here. Load with `elastic_match.search_map.load(profile)`: use `plan("builtin")` for site params and `include(title, location)` on every post before storing it.
