# Sourcing handoff, part 4: the four remaining probes (2026-12-13)

Continues [sourcing-2026-12-13c.md](sourcing-2026-12-13c.md). The four unprobed sources were probed in parallel, one git worktree and one agent per source ("silo"), with the browser probes run from the main session.

## Where the work is

- Integration branch `claude/dazzling-noyce-d17b9f` (worktree `.claude/worktrees/dazzling-noyce-d17b9f`), not pushed since part 3, **no PR yet**.
- Merged: `silo/ycombinator`, `silo/indeed`, `silo/hnhiring`, `silo/hn-whoishiring`, then the write-ups (`a479924`). Tests: 560 passed, 1 skipped.
- **Not merged yet:** `silo/glassdoor` (worktree `.claude/worktrees/agent-a79233d1a3f049202`). When merging, change `("24h", None)` to `("24h", TODAY)` in `tests/test_careerindex_sources.py::test_glassdoor_parse_posted_at`.
- Probe data (git-ignored) is in each silo worktree's `spikes/results/`.

## Status

| Source | Status | Notes |
|---|---|---|
| **Indeed** | **Passed** | Full shape: 32 navigations, 101/101 descriptions from the side panel, no blocks. Canadian places route to `ca.indeed.com`; hidden decoy cards are skipped. `spikes/sources.md` §7. |
| **hn_whoishiring** | **Passed** (fetcher built, ELM-17) | HN Algolia API, 3 calls a run, same 10 kept posts as hnhiring.com. Enabled in the profile. §8. |
| **hnhiring** | **Retired** (owner) | Plain HTTP gets a Bunny Shield 403; a browser works and passed, but hn_whoishiring reads the same posts without one. Code kept as a fallback. |
| **YC jobs** | **Passed** | Decision 7 both (owner): ATS-hosted posts go to the board registry, the rest are used directly. ~4 stories a week, 0 fits (validation test). §9. |
| **Glassdoor** | **In progress** | See below. |

## Glassdoor

- URL search is ignored: `locKeyword` and `p=` redirect to the all-of-Canada page. The fetcher now drives the UI: types the place in `#searchBar-location`, picks the suggestion by keyboard, the "Date posted" chip, and "Show more jobs" for paging. The "Zzzzzzzz… didn't load properly" error state gets one "Try again", then one fresh tab, then `blocked`.
- Last small run (commit `6af2166`): search clean, Vancouver location verified, date filter applied, 9/10 descriptions, then a **429 rate limit** on the 10th job page ("Help Us Protect Glassdoor"), after about 7 Glassdoor sessions that day. Block handling worked.
- **Next:** the agent is switching descriptions to the results page's side panel (as Indeed does), so a run needs no job pages. Then a small run, then `--full`, spaced apart; give Glassdoor at least an hour after its last session.

## Decisions made this session

- **Decision 29** (owner): browser sources wait out a bot check, retry once in a fresh tab, then stop `blocked`; the owner doesn't clear checks. A sign-in wall still waits for the owner.
- The owner removed the source-probe rule "bot checks are a hard stop".
- YC decision 7: both. hnhiring retired for hn_whoishiring.
- The profile stays as it is (the probes are validation, not a real search); the "Senior/Staff Engineer" role-rule gap was left open.

## Open

- Glassdoor probe (above), then merge `silo/glassdoor` and write it up (`spikes/sources.md`, README row, `source-browser-boards` Glassdoor bullet, `config/sources.toml`).
- `data/elastic-match.db` doesn't exist in the main checkout; probes read the registry from `data/autojob.db`.
- Open a PR for the branch when the owner wants it reviewed. LinkedIn's condition (a clean first daily run) still stands.
