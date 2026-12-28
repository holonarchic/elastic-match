---
name: source-hn-whoishiring
description: Fetch Hacker News monthly "Who is hiring?" posts through the official HN Algolia API (free JSON, no auth). Use when an Elastic Match fetcher or agent needs HN hiring posts, small-company or founder-posted roles, or Canada-remote leads. Prefer it over hnhiring.com, which is retired. Don't load it unless a pipeline step or the owner names this source.
disable-model-invocation: true
---

# Source: HN "Who is hiring?" (Algolia API)

**Status:** verified 2026-11-21 (`spikes/hn_probe.py`, 3 requests). The November 2026 thread `50338728` had 381 comments, **242 of them top-level posts**; 19 mention Canada and 1 mentions Vancouver (another ~38 a month are remote roles open to Canada, North America or worldwide). It's useful for **Canada-remote and small shops**, and almost useless for Vancouver on-site.

**Fetcher built 2026-12-13** (ELM-17): `elastic_match/sources/hn_whoishiring.py`, probe `spikes/hn_whoishiring_probe.py`. 3 requests, 3 s. December 2026: 366 comments, 223 top-level, 215 parsed, 8 seeker posts skipped, 92 pass the role rule, 10 kept (7 Canada remote, 3 wide remote): the same 10 as the hnhiring.com browser run. Plain HTTP, so a source-fetcher subagent runs it.

hnhiring.com shows the same posts, but plain HTTP is blocked by Bunny Shield there, so it needs a browser; it is retired in favour of this API ([[source-hnhiring]]).

## Access method
1. Find the monthly thread (posted by the `whoishiring` account):
   `GET https://hn.algolia.com/api/v1/search_by_date?tags=story,author_whoishiring&hitsPerPage=20`
   Pick the hit whose `title` starts with "Ask HN: Who is hiring?" and take its `objectID`. Skip the "wants to be hired" and "Freelancer" threads.
2. Fetch its comments: `GET https://hn.algolia.com/api/v1/search_by_date?tags=comment,story_{storyId}&hitsPerPage=200&page=N` (fixed hitsPerPage; stop on a page with no new objectID or at nbPages; add `numericFilters=created_at_i>{since}` for incremental runs). Keep only **top-level** comments (`parent_id == storyId`); those are the posts, replies are chatter. When `since` predates the newest thread, read the previous thread too. (`GET /api/v1/items/{storyId}` returns the nested tree, with posts in `children[]`, as an alternative.)
3. Fields: `objectID`, `author`, `created_at`, `parent_id`, `story_id`, and `comment_text` (HTML with entities such as `&#x2F;`; run `html.unescape` and strip tags). On `items/`, the field is `text`. Link to a post as `https://news.ycombinator.com/item?id={objectID}`.
4. One thread a month, so poll daily during the first week of the month, then weekly. A few requests per run, so rate isn't a concern.
5. 0.2 s between calls. 403/429 -> Blocked; a hit without objectID or comment_text -> SchemaChanged.

## Parsing
`comment_text` is HTML (`<p>` paragraphs, `&#x2F;` entities): keep paragraph breaks, strip tags, unescape. The first line is `Company | Role | Location | ...`, parsed with hnhiring's `_post` (header split, `resolved_domain` = first link not on ycombinator.com). Seeker posts in the "Who wants to be hired?" template (Location / Remote / Willing to relocate / Technologies / Résumé / Email, or "Contact:") turn up in the hiring thread and are skipped. ID = objectID; URL = `https://news.ycombinator.com/item?id={id}`; posted_at = created_at. Check the remote scope on every post ("REMOTE (US)" is not Canada).

## Use (decision 7)
Use the posts directly, since founders post here first. Also add each company (and any ATS link found in the post) to the registry as discovery for [[source-ats-boards]] and the career-page watcher.

## Search vocabulary
Intents, the include rule (role + location) and this source's vocabulary all come from the **search profile** the coordinator passes in (`config/profiles/{profile}.toml`, default in `config/settings.toml`), in its `[sources.hn_whoishiring]` block. A profile that doesn't list this source doesn't fetch it. Never hard-code roles or places here. Load with `elastic_match.search_map.load(profile)`: use `plan("hn_whoishiring")` for site params and `include(title, location)` on every post before storing it.
