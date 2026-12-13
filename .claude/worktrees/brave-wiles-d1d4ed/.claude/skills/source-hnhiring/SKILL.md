---
name: source-hnhiring
description: Fetch HN "Who is hiring?" posts from hnhiring.com's month page (ported from careerindex). Use when an Elastic Match run reaches the hnhiring source or it breaks. For the thread itself through the HN Algolia API, see source-hn-whoishiring.
disable-model-invocation: true
---

# Source: hnhiring.com

**Status:** ported from careerindex 2026-12-13 (decision 23); **unprobed** (decision 4). Code: `elastic_match/sources/hnhiring.py`. Plain HTTP, so a source-fetcher subagent runs it.

- The homepage's first `/month-yyyy` link is the current month; that page lists every post (`ul.jobs li.job`, hidden ones included).
- First text line `Company | Role | Location | ...`; `SEEKING` posts are skipped. The include rule reads the role and everything after it on that line.
- Posts are newest first: the walk stops at the last good fetch (or the profile's `recency`). Capped at `max_results` (default 100) kept posts.
- ID and URL: the month page plus a `#company-role` fragment. The first non-HN link in the body is stored as `extra.resolved_domain`.
- Caveat from the [[source-hn-whoishiring]] probe (2026-11): hnhiring.com lagged the thread by months. Check the month the probe sees.
