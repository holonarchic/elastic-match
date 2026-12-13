---
name: source-hn-whoishiring
description: Fetch Hacker News monthly "Who is hiring?" posts through the official HN Algolia API (free JSON, no auth). Use when an Elastic Match fetcher or agent needs HN hiring posts, small-company or founder-posted roles, or Canada-remote leads. Prefer it over hnhiring.com, which lags.
disable-model-invocation: true
---

# Source: HN "Who is hiring?" (Algolia API)

**Status:** verified 2026-11-21 (`spikes/hn_probe.py`, 3 requests). The November 2026 thread `50338728` had 381 comments, **242 of them top-level posts**; 19 mention Canada and 1 mentions Vancouver (another ~38 a month are remote roles open to Canada, North America or worldwide). It's useful for **Canada-remote and small shops**, and almost useless for Vancouver on-site.

`hnhiring.com` indexes the same threads but showed August 2026 as its latest month in November. Use the API instead.

## Access method
1. Find the monthly thread (posted by the `whoishiring` account):
   `GET https://hn.algolia.com/api/v1/search_by_date?tags=story,author_whoishiring&hitsPerPage=20`
   Pick the hit whose `title` starts with "Ask HN: Who is hiring?" and take its `objectID`. Skip the "wants to be hired" and "Freelancer" threads.
2. Fetch its comments:
   `GET https://hn.algolia.com/api/v1/search?tags=comment,story_{storyId}&hitsPerPage=1000`
   Keep only **top-level** comments (`parent_id == storyId`). Those are the posts; replies are chatter. Alternatively, `GET /api/v1/items/{storyId}` returns the full nested tree, with posts in `children[]`.
   Both routes returned the same 242 posts. One search page held all 381 comments (`nbPages` 1).
3. Fields: `objectID`, `author`, `created_at`, `parent_id`, `story_id`, and `comment_text` (HTML with entities such as `&#x2F;`; run `html.unescape` and strip tags). On `items/`, the field is `text`. Link to a post as `https://news.ycombinator.com/item?id={objectID}`.
4. One thread a month, so poll daily during the first week of the month, then weekly. A couple of requests per run, so rate isn't a concern.

## Parsing
Posts are free text, conventionally `Company | Role | Location | REMOTE/ONSITE | Comp | URL`. Prefilter with a cheap regex (location or remote words, role words), then run an LLM parse on the survivors to get title, location and remote scope, years, comp and apply link. Check the remote scope on every post ("REMOTE (US)" is not Canada).

## Use (decision 7)
Use the posts directly, since founders post here first. Also add each company (and any ATS link found in the post) to the registry as discovery for [[source-ats-boards]] and the career-page watcher.

## Search vocabulary
Intents, the include rule (role + location) and this source's vocabulary all come from the **search profile** the coordinator passes in (`config/profiles/{profile}.toml`, default in `config/settings.toml`), in its `[sources.hn_whoishiring]` block. A profile that doesn't list this source doesn't fetch it. Never hard-code roles or places here. Load with `elastic_match.search_map.load(profile)`: use `plan("hn_whoishiring")` for site params and `include(title, location)` on every post before storing it.
