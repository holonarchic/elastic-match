# Elastic Match

An **automated resume pipeline plus a personal brand engine**: it sources job posts, applies to the best fits with truthful materials, A/B tests what gets callbacks, and keeps the owner's public presence consistent with what applications say. The north-star metric is callback rate per application, overall and per experiment arm.

This file is loaded into every session, so it holds only operating rules. Background lives in [docs/](docs/): the full mandate ([mandate.md](docs/mandate.md)), the decision log with rationale ([decisions.md](docs/decisions.md)), the spec and milestones ([spec.md](docs/spec.md)) and the development handoff ([handoff.md](docs/handoff.md)). Read them only for development work, not for pipeline runs.

## Non-negotiables

- **Human approval for public actions.** Posting to public accounts, pushing to the live portfolio and submitting applications in new or untrusted channels need explicit approval until the owner grants standing permission for a specific channel.
- **Secrets stay local.** Credentials live in `.env` files that are never committed (`portfolio/developerFolio/.env` exists). PII such as the resume, contact details and application history stays out of public repos and logs. `references/` is raw PII and is never published.

## Decisions (one line each; rationale in [docs/decisions.md](docs/decisions.md))

1. Acquisition is code first, browser last; tools write to SQLite and return counts and IDs, never post dumps.
2. Storage is SQLite (`data/elastic-match.db`).
3. Raw brand material lives in `references/` (PII, never published).
4. A source is used only after it passes a probe (`source-probe` skill).
5. Python 3.12. Run with `python`, not `python -I`.
6. Platform terms are the owner's call, case by case.
7. Aggregators are discovery or direct feeds, decided per source.
8. Filter at fetch with site parameters + the profile's include rule; seniority, years and fit are tags, never filters.
9. Removed 2026-12-12 by the owner.
10. Context-free work (extraction, tagging, scoring) runs in subagents on small models, given only what the task needs.
11. Session-driven, no API key: the main session plays `coordinator` and `fetch-manager`; Python is deterministic and calls an LLM only as decision 40 allows.
12. Search is profile-driven (`config/profiles/*.toml`); code and skills never hard-code a job type or place.
13. Stages hand off through the SQLite `stage` column; parse in code, `posting-extractor` only as a fallback.
14. Operating context stays lean: development history goes in `docs/`, not here.
15. Brand material reaches the pipeline only as compact generated artifacts (`brand/brand.yaml`, `brand/inventory.md`), never PDFs or raw `references/`.
16. One session per day; resume from SQLite (`since` = last good fetch, backlog = posts mid-stage); reports come from `python -m elastic_match.status`.
17. Identical postings are merged after normalization (`python -m elastic_match.dedupe`).
18. Expired posts and working data are pruned automatically (`python -m elastic_match.prune`, limits in `config/settings.toml`).
19. Tracebacks go to `data/logs/`, never into returned results.
20. `deduped` is the hand-off from acquisition to matching (`python -m elastic_match.normalize`, then dedupe); matching hard-filters in code, gives an LLM read only to posts that pass, and ranks without dropping.
21. The board registry is the SQLite `boards` table (`python -m elastic_match.registry`); the profile's location rule picks which boards get polled.
22. One source per place posts come from (Greenhouse, Lever and Ashby are three sources sharing `elastic_match/sources/_board_api.py`).
23. Removed 2026-12-13 by the owner.
24. Workday is fetched through its public CXS JSON API, boards from the registry, searched with profile phrases; hosts are polled in parallel (about 7 minutes, ELM-25), still in the background.
25. Custom career pages are watched by the `careers` source (JSON-LD, then ATS routing, then link diff to `posting-extractor`); a blocked page is parked for the owner.
26. Presence is review-only: `elastic_match.presence` drafts, `brand_changes` audits, the owner applies by hand; `elastic_match.drift` gates application batches.
27. The portfolio is a static site generated from brand.yaml (`python -m elastic_match.site`), public fields only; deploys are owner-approved copies.
29. Browser sources wait out a bot check, retry once in a fresh tab, then stop `blocked`; the owner doesn't clear checks (a sign-in wall still waits for the owner).
30. A source passes its probe when one probe run stores 10 posts with descriptions; full-shape runs and blocks are measured, not gates.
31. Resumes are assembled, never written: the `resume-tailor` agent only selects brand IDs and their order; code fills fixed modular templates verbatim from `brand.yaml`. No summary section; layout follows the SheetsResume template.
32. Resume styling is template data: `elastic_match/resume.py` passes plain facts; words, order and markup live in `templates/resume/{name}/` (`template.toml` + `.j2`).
33. Auto-apply is unattended (`python -m elastic_match.autoapply`): one queue with the owner's picks first, answers settled before the browser opens, parked instead of asking, never submitted twice; `[autoapply] channels` is the owner's standing permission.
34. An emailed security code is passed from the jobs mailbox to the waiting tab (`python -m elastic_match.codes`); only then is submit clicked a second time. Reopening an unsent application (`apply reopen --not-sent`) is the owner's call.
35. Mail is matched to applications by code from sender, subject and date (`python -m elastic_match.mail sort`); only a clear "received your application" changes a status by itself, the rest is read and recorded as an outcome.
36. `python -m elastic_match.ui` is a local page where an autopilot presses the same buttons the user can; valves limit it, and the user can take over at any step.
37. Agent files have one source: rules in `AGENTS.md`, skills in `.agents/skills/`, helper roles in `.agents/roles/`. The `.claude/`, `.codex/` and `.agents/agents/` copies are generated by `python scripts/sync_agents.py`; never edit them.
38. `[agent] runner` picks the agent the control room starts: Codex and Antigravity run Score only, Claude Code the rest. `elastic_match/stepguard.py` limits what an unattended step may run, for every agent; change a step's commands there.
40. Python asks the owner's AI subscriptions through acpx (`elastic_match.ask`), with no tools and no API key; `python -m elastic_match.score` reads and scores posts that way and checks every answer.

Record a new decision in `docs/decisions.md` first, then add its line here.
