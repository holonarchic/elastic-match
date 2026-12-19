# Development handoff (sourcing, 2026-11-21)

> **What's done and what's left is tracked in [spec.md §1](spec.md#1-status-tracker)**, not here. This file holds session notes only.

Read this first when you resume **development** work (not for daily pipeline runs). It's written for the next Claude Code session. Background is in [decisions.md](decisions.md), [spec.md](spec.md) and [spikes/sources.md](../spikes/sources.md).

## Goal of the current work

We're probing the owner's **adopted job-site list** to find the **access method (the happy path)** that the future fetchers will use for each site. The point is the method, not collecting jobs. Report each probe as: endpoint or page, data shape, pagination, rate and blockers, then what to build.

## Owner decisions this session

| Decision | Where recorded |
|---|---|
| Adopted list: **HiringCafe, Wellfound, HNHiring, Built In, JobFairr** (replaces my tiered research) | `spikes/sources.md` → "Adopted list" |
| **Decision 7 amended:** whether an aggregator is discovery-only or also used directly is decided case by case, per source | `docs/decisions.md` |
| **Skip the terms-of-service checks** for these probes ("forget about the terms") | memory: `platform-terms-owner-waived` |
| Bot checks are still off-limits: never get past Cloudflare challenges or CAPTCHAs; hand them to the owner | memory: same |

## Probe status

| # | Site | Status | Access method found |
|---|---|---|---|
| 1 | HiringCafe | **Browser probe done (2026-11-21): browser session works, details in spikes/sources.md** | `hiringcafe.com` (hiring.cafe redirects there) is a Next.js app with results in `__NEXT_DATA__.props.pageProps.ssrHits`. The data is excellent: source ATS and board token, the employer `apply_url`, seniority, years, workplace type and comp. **Cloudflare returns 403 after about 15 requests** from `requests`/curl. Next: the browser probe below |
| 2 | Wellfound | **Done; happy path found** | Plain GET on `/role/l/{slug}/{city}`, `/role/r/{slug}` and `/location/{city}`, no login → parse the `__NEXT_DATA__` Apollo state → paginate with `?page=N` until a page is short or repeats. 1 request every 4 seconds, no blocks. Route posts with `atsSource` set to their ATS board; store native posts as Wellfound-primary. Script: `spikes/wellfound_probe.py` |
| 3 | HNHiring | **Done (2026-11-21)** | HN Algolia API verified (`spikes/hn_probe.py`) |
| 4 | Built In | **Done (2026-11-21)** | Server-rendered list pages + JobPosting JSON-LD, no blocks (`spikes/builtin_probe.py`) |
| 5 | JobFairr | **Done (2026-11-21)** | Found at jobfairr.com: sitemap → company pages → employer ATS links (`spikes/jobfairr_probe.py`) |

## Next steps

0. **Done 2026-11-21:** Chrome connected and the HiringCafe browser probe finished (steps 1–2). Still open from it: the owner confirms the decision 7 verdict and decides whether to try plain code on the data route; session lifetime is unmeasured.
1. ~~**Chrome extension:**~~ the Claude in Chrome MCP is loaded, but `list_connected_browsers` returned `[]` three times. The owner is restarting the session and checking the extension (installed, enabled, signed in to claude.ai with the same account, Chrome restarted). Check this first with `list_connected_browsers`.
2. **HiringCafe browser probe** (once Chrome connects):
   - Call `tabs_context_mcp`, then open a new tab at hiringcafe.com. If Cloudflare shows a check, the owner completes it.
   - Run a Vancouver software search, then use `read_network_requests` to find the search endpoint and record its request/response shape and pagination.
   - Find out whether a browser-driven session can be the access method, and how long a session stays valid.
3. ~~Built In probe~~ done.
4. ~~HNHiring~~ verified.
5. ~~JobFairr~~ found and probed.
5b. **All five adopted sites are probed.** Next: the owner confirms the decision 7 verdicts, then build fetchers. A Workday probe is still open (README next steps); JobFairr's sample shows Workday and custom career sites are common.
6. After the probes, write the per-source verdicts (decision 7, case by case) into `spikes/sources.md` and the table in `spikes/README.md`.

## Search profiles and fetch orchestration (added 2026-11-21, later session)

- **Search profiles** (decision 12): `config/profiles/tech-vancouver.toml` holds intents, the role + location include rule and per-source vocabulary. It's applied by `elastic_match/search_map.py` (tests: `python -m pytest tests`). Code is domain-agnostic; new job types get a new profile. Measured on 25 live ATS boards, it keeps 86 of 895 posts, and every hand-verified fit survives (`spikes/search_map_eval.py`).
- **Orchestration** (decisions 11 and 13, no API key): the main session plays the `coordinator` skill (whole pipeline) and the `fetch-manager` skill. Background `source-fetcher` subagents run `python -m elastic_match.fetch {source} --profile P`, and each finished source moves straight on to the next stages through a `stage` column in SQLite. Batched `posting-extractor` subagents are the fallback for postings code can't parse (`python -m elastic_match.extract`, not built yet). Source facts live in `config/sources.toml`. **No fetcher modules exist yet** (`elastic_match/sources/{source}.py`), so every source reports `no_fetcher`. Building them is M2.
- Owner to confirm the profile choices: QA on; devops/security off; bare "Remote" kept as unscoped; Toronto on-site dropped; manager titles only when they contain a role word.

## Operating vs development context, SQLite core (added 2026-11-21, later session)

- Decisions 14–19 (`docs/decisions.md`): CLAUDE.md slimmed to operating rules (full mandate in `docs/mandate.md`, history in `docs/decisions.md`); SPEC and this file moved into `docs/`; `source-*` skills are `disable-model-invocation: true`.
- Built: `elastic_match/db.py` (schema: posts, raw_pages, dup_links, fetch_runs, stage_runs; `upsert_post`, `save_raw_page`, `last_good_fetch`, `write_log`), `elastic_match/status.py`, `elastic_match/dedupe.py`, `elastic_match/prune.py`. `elastic_match.fetch` now resumes from the last good fetch, records runs in SQLite and writes tracebacks to `data/logs/`. Fetcher contract is `fetch(profile, since, *, conn, run_id)`. Tests: `tests/test_store.py` (88 total pass).
- Daily use: one fresh session per day, `/coordinator`; prune + status run first, backlog before fetch, report from `status --run-id`.
- Browser sources wait for the Playwright MCP; no interim receiver.
- Next: `elastic_match/sources/ats_boards.py` (first real fetcher, M2), then normalize, `elastic_match.extract`, the Playwright MCP.

## Source skills

The standard process for probing a new source is the `source-probe` skill (`.claude/skills/source-probe`). Each probed access method is a project skill in `.claude/skills/source-*` (ats-boards, wellfound, hiringcafe, hn-whoishiring, builtin, jobfairr, tracker-repos). When a probe changes what we know, update its skill. Add a skill when a new source passes its probe.

## Files touched this session

- `docs/decisions.md` (then CLAUDE.md): decision 7 amended.
- `spikes/sources.md`: new. Adopted list, probe results, background research, forum opinion, rejected sites.
- `spikes/README.md`: link to sources.md and the adopted list.
- `spikes/wellfound_probe.py`: new. Output in `spikes/results/wellfound_probe.json` (git-ignored).

## Environment notes

- Run project scripts with `python spikes/x.py`, **not** `python -I`: `requests` lives in user site-packages, which `-I` hides.
- The Windows console uses GBK; scripts that print non-ASCII text need `sys.stdout.reconfigure(encoding="utf-8")`.
- My web search can't reach reddit.com. Use HN or Blind for forum opinion.
- The repo is still **not under git** (M0 housekeeping pending).

## Normalize and the acquisition/matching boundary (added 2026-11-21, later session)

- **Decision 20:** `deduped` is the hand-off from acquisition to matching. Matching runs a code hard filter first, gives an LLM read only to posts that pass, and ranks without dropping (prune clears the rest). Decision 17 amended: a late copy from a preferred source reroutes the processed canonical post (`apply_url`, `ats`, `board_key`). Decision 13: `expired` removed from the stage list.
- **Built:** `elastic_match/normalize.py` (`python -m elastic_match.normalize [--run-id] [--source] [--retry-dropped]`) defines the common format in its docstring: parsed `locations` (ISO alpha-2 countries; region codes for US/CA/AU), `workplace`, generic `remote_scope`, pay parsing (ISO currency, period only when stated), ISO dates, HTML to text, URL cleanup, validation. New `posts` columns `city`, `region`, `country`, `locations`, added in place to existing DBs by `db._migrate`. Dedupe matches on the parsed places. Tests: `tests/test_normalize.py` (140 total pass), with inputs taken from the probe outputs.
- **Dependency:** `pycountry` (country/subdivision/currency data); `requirements.txt` added.
- **Fetcher contract** (`elastic_match/sources/__init__.py`): store raw site values at `fetched`; hints in `extra` (`locations`, `remote_countries`, `comp_text`); convert relative ages to dates.
- **Known parser limits:** a name that is both a US state and a country after a city resolves to the state ("Tbilisi, Georgia" → US-GA); bare city names without a country (common on Wellfound) keep `country` null.
- Next: `elastic_match/sources/ats_boards.py`, then the hard filter + ranking stage, `elastic_match.extract`.

## Board registry and the ats_boards fetcher (added 2026-11-22)

- **Decision 21:** the registry is the SQLite `boards` table (`elastic_match/registry.py`: `refresh`, `add URL`, `stats`). The profile's location rule, applied to each board's sampled posted locations, picks which boards are polled.
- **Built:** `elastic_match/sources/ats_boards.py` (Greenhouse, Lever, Ashby; one thread per host; Greenhouse details only for kept posts; board health per poll; Blocked/SchemaChanged). Tests: `tests/test_ats_boards.py` (offline fake session), 156 total pass.
- **Live check 2026-11-22 (scratch DB, not data/elastic-match.db):** 49 boards in 58 s, 8,853 seen → 231 kept → 231 normalized → 162 canonical after dedupe (most duplicates were one company posting the same job once per city). Found and fixed `Remote (United States | Canada)` parsing.
- Coordinator now runs `registry refresh` at start; source-fetcher uses a 600 s Bash timeout.
- Next: the hard filter + ranking stage (decision 20), `elastic_match.extract`, then the next fetchers (wellfound, builtin, hn_whoishiring, jobfairr).

## Matching: tags, hard filter, ranking (added 2026-11-22, later)

- **Built:** `elastic_match/tag.py` (`deduped` → `tagged`; rule tags in `post_tags`) and `elastic_match/rank.py` (`filter`: profile `[hard]` rules + `[rank]` rule score; fails → `scored` with `hard_reason`, passes wait at `tagged`; `pull --shard i/n` / `save` for the new `post-ranker` subagent (`.claude/agents/post-ranker.md`); `top` = shortlist). New `posts` columns `hard_pass`, `hard_reason`, `rule_score`, `rank_score`; tables `post_tags`, `fit_scores`. Tests: `tests/test_matching.py` (187 total pass).
- **Profile:** `config/profiles/tech-vancouver.toml` has `[hard]` (include rule on; `exclude_seniority` empty) and `[rank]` weights. Owner to confirm the weights.
- **Blocked on M1:** LLM ranking needs `brand/inventory.md`; until then `rank pull` answers `no_brand` and the shortlist is rule-ordered. Building the brand source of truth from `references/` is an owner-reviewed task (decision 15).
- **Live check (scratch DB):** 162 canonical posts → tagged (senior 55, staff 45, unknown 28, mid 13, junior 9, …) → 161 pass the hard filter; top of the rule shortlist is junior/intermediate Vancouver and Canada-remote roles. Fixed: remote scope from listed countries when the remote entry names no place ("Remote - Multiple Locations"); "& 13 other countries" no longer parsed as a city.
- Next: brand inventory (M1, with the owner), `elastic_match.extract`, the application queue, more fetchers.

## ats_boards split into three sources (added 2026-11-22, later)

- **Decision 22:** `greenhouse`, `lever`, `ashby` are separate sources (`config/sources.toml`, profile `[sources.*]`, `settings.toml` dedupe priority), thin modules over `elastic_match/sources/_board_api.py`. `ats_boards.py` is gone; tests moved to `tests/test_board_sources.py`.
- SQLite now opens with WAL and a 30 s busy timeout, since source fetchers run in parallel processes.
- `python -m elastic_match.fetch ... --db PATH` runs against a scratch DB (its run log goes next to that DB, not to `data/fetch_runs.jsonl`).
- **Greenhouse is the proof source** for the fetching phase. Remaining before the phase is done (done 2026-11-24: status backlog fix, so finished posts aren't backlog and hard-filter passes show under `waiting` until the brand inventory exists; `status --churn [--days N]`, with board fetchers counting `gone` per run in `fetch_runs.gone`, only on boards that answered, and a source's first full fetch reported as `baseline`): first real `/coordinator` run, about a week of daily runs. Closed-post detection dropped by the owner (2026-11-24): posts that vanish just expire through `elastic_match.prune` (`post_expiry_days`).

## M3 and M7 built by parallel agents (added 2026-12-09)

- Four agents, each owning separate files: Workday (decision 24), careers watcher (decision 25), presence + drift (decision 26), portfolio site (decision 27). The suite is at 317 passing. Nothing committed, pushed or deployed.
- Live checks ran on scratch DBs only (`data/elastic-match.db` has no boards yet; run `registry refresh` there first).
- Workday probe data: `spikes/results/workday_probe.json`; careers probe data: `spikes/results/careers_probe.json`. `spikes/sources.md` and `spikes/README.md` still need the Workday and careers verdicts.
- First real drift run (against the unapproved draft) found: Cyberium still "Present" on the portfolio and resume v10; MS field "Big Data" vs "Computer Science"; SFU role missing from the portfolio; 4 portfolio bullets with no brand fact (Sikh Research Institute ~75% data-entry reduction, Gatekeeper Scrum Master); phone and email shown on the portfolio while the draft marks them private; GitHub company still Cyberium, no profile README.

## Brand draft brought up to date (added 2026-12-12)

- **State:** `brand/brand.draft.yaml` on the owner's laptop is updated with the owner's answers and validates (`brand check`: 5 roles, 2 projects, 53 skills, 2 degrees, 22 bullets). **Not yet approved**: `brand/brand.yaml` and `brand/inventory.md` don't exist, so ELM-8 stays open and M1 stays blocked on the owner. Brand content stays out of git; this note holds no facts from it.
- **Resolved with the owner:** spec Q1 (current role's employer, title, city and start month; previous role's end date; MS dates and field, which is Computer Science for ATS), Q3 (public contact = what resume v10 shows, with the current city), the two portfolio claims with no source (kept), the Cyberium product's public name, and the side project in `position.md` (left out as personal).
- **Rule change (commit 7932fb7):** the truthfulness non-negotiable now covers experience, credentials, employers and dates; skills were dropped. Skills with no evidence stay in the brand on purpose as ATS keywords.
- **Open:** the current role's first bullet. The owner wants an app-store rating increase attributed to a feature release. A review analysis (about 500 App Store CA and 600 Google Play reviews, scripts were scratch only) showed written-review averages fell after the release, so no increase was written. Offered instead: published user reach (already in), share of pre-release reviews requesting the feature, or a figure from the owner's own work. Owner to pick, then approve.
- **Environment:** `itunes.apple.com` and `play.google.com` were added to the Default cloud environment's allowlist for that analysis; remove them if not needed again.
- **Next:** owner approves → `python -m elastic_match.brand approve` on the laptop → close ELM-8, update ELM-6 → rebuild the Briefing so the "Career profile" component turns green. Then ELM-9 (resume v11) and the first LLM rank run (`rank pull` stops answering `no_brand`).

## 2026-12-13: Jira replanned around MVP 1–5

- **Done:** Jira ELM now plans by five MVP capabilities (spec §7.1): epics ELM-65, 66, 67, 55, 68 with start and due dates, matching releases *MVP 1 Sourcing* to *MVP 5 Telemetry*, and ELM-69 *Beyond MVP* for the rest. M0–M7 epics closed as replaced; M8 (ELM-50) dated Sep 2027 – Apr 2028. ELM-8 closed (brand approved 2026-12-12). New tasks ELM-56 to 64 cover the gaps found in the first pipeline run and the auto-apply work.
- **Next:** ELM-57 (SQLite lock with parallel fetchers) and ELM-56 (choose sources at the prompt) to finish MVP 1; ELM-28 (LLM read on live posts) now that the brand is approved.


## 2026-12-13: MVP 1 sourcing items, and the rename to Elastic Match

- **Done:**
  - ELM-56: the profile's `[sources]` tables are the source set, and `enabled = false` turns one off (PR 7).
  - ELM-57: SQLite lock retries, and the careers watcher commits before each request (PR 7).
  - ELM-18: `elastic_match.extract` pull/save for posting-extractor, using shards (PR 9).
  - ELM-25: Workday hosts are polled 6 at a time, and case-only duplicate boards are merged (PR 10).
  - The bot-check non-negotiable was removed at the owner's request (ELM-70).
- **Rename:** the Python package is now `elastic_match` (`python -m elastic_match.fetch`, and so on). The database file is `data/elastic-match.db`, and `db.connect` renames an existing `data/autojob.db` (with its -wal and -shm files) the first time it runs. User agents read `elastic-match/0.1`, and the careers robots.txt token is `elastic-match`.
- **Next:** ELM-17 fetchers, then ELM-70 (browser runner plus LinkedIn, Indeed and Glassdoor). Confirm the Workday run time on the next live run.

## 2026-12-13: sourcing handoff

- Sourcing handoff, part 2 (the five new job sources, their review findings and the open choices): [handoffs/sourcing-2026-12-13b.md](handoffs/sourcing-2026-12-13b.md).
- Part 3 (probing the five sources: LinkedIn passed, the fetcher fixes, the status and next steps for Indeed, Glassdoor, HN Hiring and YC): [handoffs/sourcing-2026-12-13c.md](handoffs/sourcing-2026-12-13c.md).
- **Latest, part 4** (the four remaining probes in parallel: Indeed, YC and hn_whoishiring passed, hnhiring retired, Glassdoor merged but unprobed after an interactive Cloudflare check, decision 29): [handoffs/sourcing-2026-12-13d.md](handoffs/sourcing-2026-12-13d.md).

## 2026-12-18: auto-apply handoff

- **Latest:** auto-apply is built and off by default; the first real submission stopped at Greenhouse's emailed code. Passing that code on from the jobs mailbox is built but not yet tried on the live page: [handoffs/autoapply-2026-12-18.md](handoffs/autoapply-2026-12-18.md).
