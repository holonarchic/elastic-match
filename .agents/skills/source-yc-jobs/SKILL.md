---
name: source-yc-jobs
description: Fetch Y Combinator company job stories ("Company (YC W21) Is Hiring") through the HN Algolia API (ported from careerindex). Use when an Elastic Match run reaches the ycombinator source or it breaks.
disable-model-invocation: true
---

# Source: YC job stories (HN Algolia)

**Status:** ported from careerindex 2026-12-13 (decision 23); **unprobed** (decision 4). Code: `elastic_match/sources/ycombinator.py`. Plain HTTP, so a source-fetcher subagent runs it.

- `GET https://hn.algolia.com/api/v1/search_by_date?tags=job&hitsPerPage=30&page=N&numericFilters=created_at_i>{cutoff}`: up to 3 pages. The cutoff is the last good fetch, or the profile's `recency`.
- Company from the HN title; role from the `ycombinator.com/companies/{c}/jobs/{id}-{role-slug}` URL, else from the title.
- Role rule first; then the job page's text (scripts and navigation stripped) is fetched. The posts have no location field, so the location rule reads that page text (loose; ranking reads the post again). Hits without a URL keep only their title and usually fail the location rule.
