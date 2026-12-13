# Sourcing handoff, part 3: probing the five ported sources (2026-12-13)

Continues [sourcing-2026-12-13b.md](sourcing-2026-12-13b.md), whose first open choice was "probe the five sources". LinkedIn is done; Indeed, Glassdoor, HN Hiring and YC are not.

## Where the work is

- Branch `claude/dazzling-noyce-d17b9f` (worktree `.claude/worktrees/dazzling-noyce-d17b9f`), pushed, **no PR yet**. Two commits on top of `9b1d6e4`:
  - `6c1b9cf`: LinkedIn probe passed, fetcher fixes, write-up.
  - `0af4b33`: "Lessons from past probes" in the `source-probe` skill.
- Tests: 445 passed, 1 skipped (Python 3.12).
- **Uncommitted in the worktree:** the probe scripts `spikes/indeed_probe.py`, `glassdoor_probe.py`, `hnhiring_probe.py` and `ycombinator_probe.py`.
- **Uncommitted in the main checkout, not on this branch:** the owner's own edit to `.claude/skills/source-probe/SKILL.md`, which removes the "bot checks are a hard stop" rule. It touches a different part of the file from `0af4b33`, so they should merge cleanly.
- Probe data is in `spikes/results/` (git-ignored): `linkedin_full_probe.json` (run 3, the passing run), `.run1` and `.run2` (the earlier full runs), and the screenshots in `screens_full_run1/`.

## Probe harness

`spikes/ported_probe_lib.py` runs a ported fetcher's own `fetch()` against a scratch DB, `spikes/results/{name}_probe.db`, never `data/`. For browser sources it also:
- uses a scratch browser profile (`spikes/results/browser/`);
- sets the challenge wait to 60 s;
- logs every navigation (status, title, and for a block whether the content was present);
- on failure, keeps the window open for up to 30 minutes until the owner closes it, and screenshots every tab.

Each `spikes/{name}_probe.py` narrows the profile in memory: one phrase and one search, max 10 jobs.

Run browser probes in the background with `PYTHONIOENCODING=utf-8 PYTHONUNBUFFERED=1 python spikes/{name}_probe.py`, without piping through `tail`; check progress with `count(*)` and `max(updated_at)` on the scratch DB.

## Status of the five sources

| Source | Status | Notes |
|---|---|---|
| **LinkedIn** | **Passed 2026-12-13**, one condition (`config/sources.toml`) | Full shape, 32 searches × 10 jobs: 206/206 posts with descriptions, 351 navigations in 34 min, 40 HTTP 429s, none fatal. **Condition:** the first real daily run must also finish without a fatal block. Write-up: `spikes/sources.md` §6, and the `source-browser-boards` skill. |
| **Indeed** | Unprobed; one bug found | `resolve_host_and_location` sends any location that isn't a country to `www.indeed.com`, so "Vancouver, BC" searched the US site and all 16 cards failed the location rule. An interrupted 3-pass run (before the user-agent fix) patched the host to `ca.indeed.com` in memory: 6 posts kept, **0 descriptions** (the inline click-to-read detail didn't work). `spikes/indeed_probe.py` already does the three passes (city on www, city on ca, Canada remote). |
| **Glassdoor** | Unprobed | `spikes/glassdoor_probe.py` is written but has never run. Known paging bugs from the earlier review are still open (the `p=` parameter versus "follows next"; the location-dropped retry only on page 1). |
| **HN Hiring** | Unprobed | `spikes/hnhiring_probe.py` is written but has never run. It checks which month hnhiring.com shows against the newest HN thread; the 2026-11 probe saw it lag by months. |
| **YC jobs** | Probe ran 2026-12-12 22:04, **not yet reviewed or written up** | Last month: 16 job stories, about 3.8 a week. Hosts: 4 ycombinator.com, 2 Ashby, 2 without a URL, the rest on company sites. 7 passed the role rule; the fetcher kept **0** (9 dropped by role, 7 by location). Low volume, and most are US-onsite; it may be worth keeping only as a registry feed. The page-size paging bug from the earlier review is still open. |

## What changed in the fetchers (commit `6c1b9cf`)

- **LinkedIn 429s:** LinkedIn often serves full search and job pages with HTTP 429 under a "Sign in to view more jobs" modal. The fetcher now reads such a page when its content is there.
- **One retry:** a page that is really walled (no content, redirected to the homepage) gets **one retry in a fresh tab after `RETRY_WAIT` = 10 s**. That's the owner's call, an exception to the package's "never retry harder" rule. If the retry is walled too, the run stops `blocked` after saving the cards it already read, so `since` doesn't advance.
- **User agents:** the hard-coded user agents (Chrome 131 for LinkedIn, Chrome 124 on Linux for Indeed and Glassdoor) are removed; Chromium 160 now sends its own. The stale ones disagreed with the browser's client hints and are the likely reason the early LinkedIn runs were limited.
- **Clicks:** the modal-dismiss and "show more" clicks give up after 2 s instead of hanging for 30 s.
- **Shared `Tally`:** it remembers descriptions saved earlier in the same run, so a job that appears in several searches gets one detail page. This cuts about 110 of LinkedIn's 319 job-page requests; Indeed and Glassdoor get the same fix.

## Next steps

1. **Indeed:**
   - Fix the host routing so a Canadian city goes to `ca.indeed.com`, either by mapping province or state suffixes to a country host or with a `country` key on each search in the profile.
   - Find out why the inline description click came back empty (screenshot the job panel).
   - Probe small, then at full shape, as for LinkedIn.
2. **Glassdoor:** fix the two paging bugs, then probe.
3. **HN Hiring:** run `spikes/hnhiring_probe.py` (plain HTTP, quick).
4. **YC:** review `spikes/results/ycombinator_probe.json`, decide between registry feed and direct use, and fix the paging bug.
5. For each source that passes: write it up in `spikes/sources.md`, `spikes/README.md` and its skill, and set `status = "passed"` in `config/sources.toml`, as was done for LinkedIn.
6. Open a PR for the branch when the owner wants it reviewed. The first real daily LinkedIn run then settles its condition.

## Notes for the next session

- Rate limits tighten when runs are close together. LinkedIn runs 1, 2 and 5, within about 25 minutes, hit a 429 after 7 job pages, then 3, then on the search page itself. Space retests out.
- The owner watches the probe window and will report what they see. Leave the window open on failure and check what they report against the screenshots.
- General lessons from all this are in the `source-probe` skill, under "Lessons from past probes".
