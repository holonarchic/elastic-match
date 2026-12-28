---
name: source-yc-jobs
description: Fetch Y Combinator company job stories ("Company (YC W21) Is Hiring") through the HN Algolia API (ported from careerindex), and feed the ATS boards they link to into the registry. Use when an Elastic Match run reaches the ycombinator source or it breaks. Don't load it unless a pipeline step or the owner names this source.
disable-model-invocation: true
---

# Source: YC job stories (HN Algolia)

**Status:** probe passed 2026-12-13 (`spikes/ycombinator_probe.py`). 9 requests (0.2 s Algolia, 3 s job pages), all 200, no 403/429. robots.txt on ycombinator.com allows `/companies/*/jobs/*`; no sitemap. Code: `elastic_match/sources/ycombinator.py`. Plain HTTP, so a source-fetcher subagent runs it.

## Access method
1. `GET https://hn.algolia.com/api/v1/search_by_date?tags=job&hitsPerPage=30&page=N&numericFilters=created_at_i>{cutoff}`, no auth. The cutoff is the last good fetch, or the profile's `recency`. There is no role or location filter on the API.
2. Posts are in `hits[]`: `objectID` (unique ID), `title` (HN headline), `url` (YC, employer or ATS job page; sometimes missing), `created_at`.
3. **Pagination:** page from 0, always `hitsPerPage=30` (never shrink it: Algolia pages are offsets). Stop on the first page with no new objectID; don't trust `nbPages` or a short page. Cap 3 pages; the result notes when the cap ends the walk.
4. Fail closed on 403/429 (`Blocked`). A missing `hits` list or `objectID` is `SchemaChanged`.

## Fields
- Company from the HN title. Role from the `ycombinator.com/companies/{c}/jobs/{id}-{slug}` URL slug, else from the headline (leading "a"/"an"/dashes stripped).
- The role rule reads `match_text(title)`: headline plurals singularized ("Engineers" to "Engineer"), "MTS" as "member of technical staff". The stored title is unchanged.
- No location, pay or requirements fields: the job page's text (scripts and navigation stripped) stands in for them, and the location rule reads it.

## Use (decision 7: both, owner-confirmed 2026-12-13)
- A role-passing post whose URL is a board of an ATS the pipeline fetches (`registry.board_of`; a source with status "passed" and a fetcher: ashby, greenhouse, lever, workday) goes to the `boards` registry with `discovered_from = ycombinator`. Its page isn't read and the post isn't stored; the board's own source fetches it. Counted as `routed_to_registry` / `new_boards`.
- ycombinator.com and company-site posts are used directly (include rule on the page text).
- Apply path: the employer's site or ATS; no YC login.

## Gotchas
- Volume is low: about 16 stories a month (3.8 a week), mostly US/UK on-site. 0 Vancouver/remote-Canada fits in the 2026-12-13 probe; 2 of 16 were Ashby boards.
- Dover, Ashby and other JavaScript-built pages give under 500 characters of text, so the location rule reads only the title. These drops are counted as `blind_location`. Stories without a URL usually have no `story_text`.
- `board_of` doesn't know Dover (`jobs.dover.com`) or YC's own job pages; they are read directly.

Reference code: `spikes/ycombinator_probe.py`.
