# Temp handoff: worktree cleanup leftovers

Untracked; delete once these are handled.

## Done 2026-12-18 01:40 (Toronto)
- `claude/dazzling-noyce-d17b9f` pushed to holonarchic/elastic-match (tip `c151721`, 0 unpushed commits).
- `origin` now points to `https://github.com/holonarchic/elastic-match.git`.
- The dazzling-noyce worktree was removed. Its `AGENTS.md` was saved as `.claude/AGENTS.dazzling-noyce.md`. The branch is still there.
- `silo/indeed`, `silo/hn-whoishiring`, `silo/glassdoor` and `silo/ycombinator` pushed to GitHub (their commits were already inside the dazzling branch). Local branches now track them.

## Still open from the cleanup (not done on purpose)
- `.claude/worktrees/brave-wiles-d1d4ed` (an orphan, with no git metadata) holds work found nowhere else: `spikes/results/verify/` (`harness.py` plus `.db` and `.out` results for glassdoor, hnhiring, indeed, linkedin and ycombinator), `data/logs/verify-linkedin-linkedin.log`, and `data/browser/` (about 40 MB of Glassdoor and Indeed browser profiles, which may include sign-ins).
- `.claude/worktrees/affectionate-bartik-17b479` (an orphan) holds its own `data/autojob.db` and `data/fetch_runs.jsonl`.

- Main checkout: uncommitted change to `.claude/skills/source-probe/SKILL.md`; untracked `.agents/`.
- The 8 dated `scratch-*` workspaces were not found. They aren't in Documents, Documents/Projects, Codex, Temporary Repos or Desktop.
- Don't run `git worktree prune` from the Cowork VM. It sees the Windows paths as missing and would wrongly mark the dazzling worktree as prunable.
