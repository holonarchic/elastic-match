# Sourcing handoff, part 2 (MVP 1 Sourcing, 2026-12-13, evening)

Covers what landed on main after PR 17, the review of that work, and the choices still open. The earlier part-1 handoff (merged PRs 7–14 and the first tech-vancouver run) was deleted on 2026-12-13; it is in git history at commit `91bcf6e`.

## What landed on main after PR 17

Four commits went straight to main with no pull request or review:

| Commit | What changed |
|---|---|
| `489dd19` | Reverts PR 16, the interrupted first LinkedIn port. |
| `316534a` | Ports five careerindex fetchers to Python (decision 23): `linkedin`, `indeed`, `glassdoor` (Playwright, visible Chromium, shared `elastic_match/sources/_browser.py`) and `hnhiring`, `ycombinator` (plain HTTP, shared `_careerindex.py`). Adds 656 lines of offline tests (`tests/test_careerindex_sources.py`), the five sources in `config/sources.toml` and the tech-vancouver profile, skills `source-browser-boards`, `source-hnhiring` and `source-yc-jobs`, and amends decisions 9 and 23. |
| `3e9ef35` | Retitles decision 9 to match its amendment: LinkedIn, Indeed and Glassdoor run in the ported Playwright fetchers; HiringCafe stays on the built-in-browser route until it has a fetcher. |
| `479b79c` | Renames the `[browser]` launch setting to its current name, `delegate_user_browser_authority`, in `config/settings.toml`, `_browser.py`, decision 9 and the `source-browser-boards` skill. Behaviour is unchanged. |

How the browser sources run now: the fetch-manager starts them one at a time from the main session (`run: browser`), never in a background source-fetcher. LinkedIn uses the logged-out public search. Indeed and Glassdoor keep a persistent profile in `data/browser/{source}/` that the owner signs in to with `python -m elastic_match.sources._browser login {source}`, which raises the page limit. On a security check or sign-in wall a run waits `[browser] challenge_wait_s` (300 s) for the owner, then continues or stops as `blocked`. `nav_retries` (2) adds retries with backoff on navigation timeouts.

Tests on main (`479b79c`): 438 passed, 1 skipped on Python 3.13; 436 passed, 3 skipped on Python 3.12 (decision 5). The two extra skips on 3.12 are resume PDF tests that need `pypdf`, which isn't in `requirements.txt`.

## Review findings (read-only review, 2026-12-13)

1. **All five new sources are unprobed** (`status = "unprobed"` in `config/sources.toml`), so `fetch` refuses to run them (decision 4). None has run against the real site yet.
2. **The sign-in marker isn't verified.** `_browser login` writes `.signed_in` when the window closes, whether or not the owner signed in. Indeed and Glassdoor then try up to 10 pages; a sign-in wall on page 2 waits 300 s, then ends the whole source as `blocked`, skipping the remaining searches in that run.
3. **User-agent mismatch risk.** The hard-coded user agent's Chrome version may disagree with the version Playwright's Chromium reports in its other headers, which could make detection more likely.
4. **Paging bugs:**
   - Glassdoor pages with a `p=` URL parameter (as careerindex does), but the docstring says it follows the "next" button.
   - When Glassdoor's first page is empty and is retried without the location, later pages still use the location.
   - `ycombinator` changes its page size near the result cap, which can skip or repeat results.
5. **Python version.** The review ran the tests on 3.13 because its container had no 3.12. They have since been run on 3.12 here (see above).
6. **Process.** The work skipped the usual PR and review. LinkedIn's scraping terms are the owner's call (decision 6).

## Open choices (owner)

- **Which review fixes to make**, if any: probe the five sources (`source-probe` skill), verify sign-in before writing the marker, the user-agent mismatch, the Glassdoor and YC paging bugs, the decision 9 wording, and adding `pypdf` to `requirements.txt`.
- **Other new sources** from the part-1 handoff, still unpicked: SmartRecruiters and Workable boards already in the registry, Getro network boards, a remote-boards trial probe.
- **EA and Shopify in the careers watcher**: configured in `config/careers_pages.toml` but never loaded, so the watcher fetched 0 posts on the first run.
- Carried over from the first run: level rules for the hard filter, and which top posts get tailored resumes.
