# Sourcing handoff, part 4: the four remaining probes (2026-12-13)

Continues [sourcing-2026-12-13c.md](sourcing-2026-12-13c.md). The four unprobed sources were probed in parallel, one git worktree and one agent per source ("silo"), with the browser probes run from the main session.

## Where the work is

- Integration branch `claude/dazzling-noyce-d17b9f` (worktree `.claude/worktrees/dazzling-noyce-d17b9f`), not pushed since part 3, **no PR yet**.
- All five silo branches are merged: `silo/ycombinator`, `silo/indeed`, `silo/hnhiring`, `silo/hn-whoishiring`, `silo/glassdoor` (Glassdoor's code is in, its status stays `unprobed`). Tests: 615 passed, 1 skipped.
- The silo worktrees (`.claude/worktrees/agent-*`) can be removed once nobody needs their `spikes/results/` probe data.
- Probe data (git-ignored) is in each silo worktree's `spikes/results/`.

## Status

| Source | Status | Notes |
|---|---|---|
| **Indeed** | **Passed** | Full shape: 32 navigations, 101/101 descriptions from the side panel, no blocks. Canadian places route to `ca.indeed.com`; hidden decoy cards are skipped. `spikes/sources.md` §7. |
| **hn_whoishiring** | **Passed** (fetcher built, ELM-17) | HN Algolia API, 3 calls a run, same 10 kept posts as hnhiring.com. Enabled in the profile. §8. |
| **hnhiring** | **Retired** (owner) | Plain HTTP gets a Bunny Shield 403; a browser works and passed, but hn_whoishiring reads the same posts without one. Code kept as a fallback. |
| **YC jobs** | **Passed** | Decision 7 both (owner): ATS-hosted posts go to the board registry, the rest are used directly. ~4 stories a week, 0 fits (validation test). §9. |
| **Glassdoor** | **Incomplete, `unprobed`** | Code merged; the pipeline won't run it. See below. |

## Glassdoor

- URL search is ignored: `locKeyword` and `p=` redirect to the all-of-Canada page. The fetcher now drives the UI: types the place in `#searchBar-location`, picks the suggestion by keyboard, the "Date posted" chip, and "Show more jobs" for paging. The "Zzzzzzzz… didn't load properly" error state gets one "Try again", then one fresh tab, then `blocked`.
- Last small run (commit `6af2166`): search clean, Vancouver location verified, date filter applied, 9/10 descriptions, then a **429 rate limit** on the 10th job page ("Help Us Protect Glassdoor"), after about 7 Glassdoor sessions that day. Block handling worked.
- Descriptions now come from the results page's side panel (as Indeed does), so a run needs no job pages (commit `2c7500d`). The panel selectors are guesses; the probe records `panel_dumps` for the first 3 cards to pin them.
- **Last run (21:02 UTC, after 10 hours' rest):** an **interactive Cloudflare "Humans only — Verify you are human"** check on the very first page load. It doesn't clear by itself; the fresh-tab retry met it too, and the run stopped `blocked` with 0 posts (decision 29 working). The check page showed a different IP address from the morning's 429 page, so the session was probably on another network or a VPN, which Cloudflare often challenges at once.
- **The owner's choice, still open:**
  1. Retry from the usual network (no VPN), same code.
  2. Sign in once: `python -m elastic_match.sources._browser login glassdoor` (persistent profile; the owner passes any check on the login page by hand). Runs then read up to 10 pages per search. Whether it avoids the check later is untested.
  3. Leave it `unprobed` and re-probe later.
- **When it runs:** small probe first (`PYTHONIOENCODING=utf-8 PYTHONUNBUFFERED=1 python spikes/glassdoor_probe.py`, from the integration worktree). Check `panel_dumps`, that the notes read "N from the side panel, 0 from job pages", that descriptions match their own title and company and aren't cut off, and no 429. Then `--full`, spaced apart. Then set `status = "passed"` and finish the write-up (`spikes/sources.md` §10, the `source-browser-boards` Glassdoor bullet, README row).

## Decisions made this session

- **Decision 29** (owner): browser sources wait out a bot check, retry once in a fresh tab, then stop `blocked`; the owner doesn't clear checks. A sign-in wall still waits for the owner.
- The owner removed the source-probe rule "bot checks are a hard stop".
- YC decision 7: both. hnhiring retired for hn_whoishiring.
- The profile stays as it is (the probes are validation, not a real search); the "Senior/Staff Engineer" role-rule gap was left open.

## Open

- Glassdoor: the owner's choice above, then the probe.
- `data/elastic-match.db` doesn't exist in the main checkout; probes read the registry from `data/autojob.db`.
- Open a PR for the branch when the owner wants it reviewed. LinkedIn's condition (a clean first daily run) still stands.
