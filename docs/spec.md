# Elastic Match: Spec sheet

`Draft v0.3 · 2026-12-01` · Turns the mandate in [AGENTS.md](../AGENTS.md) into components, data and milestones. Open questions are marked **Q#** and collected at the end.

---

## 1. Status tracker

`Updated 2026-12-09` · **This section is the one place that says what's done and what's left.** Update it in the same change that builds or decides something. Session notes go in [handoff.md](handoff.md), rationale in [decisions.md](decisions.md). Status words: **Done** · **Partial** · **Not started** · **Blocked** (waiting on the owner or on something else).

### 1.1 Milestones (definitions in §7)

Jira tracks the MVP 1–5 epics in §7.1, not M0–M8; the table below stays as the build history by area.

| # | Milestone | Status | What's left |
|---|---|---|---|
| M0 | Housekeeping | **Partial** | ✅ git repo with remote. ⬜ Q1–Q3 answered. ⬜ template achievements hidden on the old portfolio (§2.4). ⬜ public resume PDF decision (§2.5) |
| M1 | Brand SoT v1 | **Partial** | ✅ format, validator, approve flow, inventory generator, `brand-builder` skill. ✅ `brand.yaml` approved and `inventory.md` generated (2026-12-12, ELM-8). ⬜ resume v11 generated from it |
| M2 | Ingest core | **Partial** | ✅ SQLite, Greenhouse/Lever/Ashby fetchers, registry, location parser, normalize, dedupe, prune, status, churn report. ⬜ fetchers for the 4 tested sources (§1.3). ✅ `elastic_match.extract` (§1.4, ELM-18). ⬜ weekly churn measured through December. MCP tools replaced by CLI commands (§1.4) |
| M3 | Workday + careers watcher | **Partial** | ✅ Workday probe passed and fetcher built (decision 24; live check: 28 boards → 41 kept). ✅ careers-page watcher (decision 25). ⬜ large Vancouver employers covered: only EA and Shopify career pages work in code; 5 are bot-blocked and 5 client-rendered (need browser fetching or their hidden ATS). ⬜ Workday run time (~30 min). ✅ needs-extraction posts go through `elastic_match.extract` |
| M4 | Tagging + fit scoring | **Partial** | ✅ rule tags, hard filter (incl. ban/keyword rules), rule score, `post-ranker` subagent + `rank pull/save`. ⬜ LLM read on live posts (needs M1). ⬜ LLM tag fallback. ⬜ owner spot-check of 30 posts |
| M5 | Apply queue + tracking | **Partial** | ✅ resume variants (`elastic_match.resume`, `resume-tailor`), queue, submit, outcomes, silence (`elastic_match.apply`), funnel report. ⬜ first real variant (needs M1). ⬜ cover letters (Q8). ⬜ outcome capture from email (Q6). ⬜ queue review page |
| M6 | Experiments v1 | **Partial** | ✅ `hypotheses` table, arm column, Beta-Binomial arm stats in `status --funnel`. ⬜ create a hypothesis + stratified random assignment at queue time. ⬜ hypothesis log report. ⬜ pick H1 (Q8) |
| M7 | New portfolio + brand sync | **Partial** | ✅ static portfolio generator `elastic_match.site` (decision 27). ✅ GitHub README + LinkedIn generators, `brand_changes` audit (decision 26). ✅ drift checker `elastic_match.drift`. ⬜ approved brand.yaml (M1) to generate from. ⬜ host and redirect (Q9), public contact fields (Q3). ⬜ first reviewed deploy. ⬜ pinned-repo check (needs a GitHub token) |
| M8 | Main search | **Not started** | Fall 2027 |

### 1.2 Components by pillar

| Pillar | Component | Status | Where |
|---|---|---|---|
| Sourcing | Board registry | **Done** | `elastic_match/registry.py`, `boards` table (decision 21) |
| Sourcing | Fetch orchestration | **Done** | `coordinator` + `fetch-manager` skills, `source-fetcher` subagent, `elastic_match/fetch.py` |
| Sourcing | Normalize, dedupe, prune, status | **Done** | `elastic_match/normalize.py`, `dedupe.py`, `prune.py`, `status.py` |
| Sourcing | Search profiles | **Done** | `config/profiles/*.toml`, `elastic_match/search_map.py` (decision 12) |
| Sourcing | Fallback extraction | **Built** | `python -m elastic_match.extract pull/save` hands batches to `posting-extractor` subagents by shard; `save` checks titles and numbers against the page text and runs the include rule (ELM-18) |
| Sourcing | Browser fetching | **Not started** | Needed for HiringCafe |
| Sourcing | Scheduled fetching | **Blocked** (Q5) | |
| Matching | Rule tags, hard filter, rule score, LLM rank hand-off | **Done** | `elastic_match/tag.py`, `elastic_match/rank.py`, `post-ranker` |
| Matching | LLM tag fallback | **Not started** | spec 5.1 |
| Brand | brand.yaml tooling | **Done** | `elastic_match/brand.py`, `brand-builder` skill |
| Brand | brand.yaml content | **Blocked** (Q1) | `brand/` (git-ignored) |
| Apply | Resume engine | **Done** (rebuilt 2026-12-18 as an ID-only generator, decision 31) | `elastic_match/resume.py`, `templates/resume/sheets/`, `resume-tailor` |
| Apply | Application tracking | **Done** | `elastic_match/apply.py` |
| Apply | Form readers + answer bank | **Built** (Greenhouse, Ashby) | `elastic_match/forms/`, `elastic_match/answers.py`, `config/answers.template.yaml`, `form-matcher`, `answer-writer` |
| Apply | Auto-apply run | **Built, off by default** (decision 33) | `elastic_match/autoapply.py`, `elastic_match/submit.py`, `[autoapply]` in `config/settings.toml` |
| Apply | Cover letters | **Not started** (Q8) | |
| Apply | Outcome capture from email | **Partly built**: confirmations settled in code, replies read by the session (decision 35) | |
| Apply | Queue review page | **Not started** | terminal tables for now |
| Experiments | Stats + funnel report | **Done** | `python -m elastic_match.status --funnel` |
| Experiments | Assignment + hypothesis log | **Not started** | |
| Presence | Portfolio generator | **Done** (not deployed) | `elastic_match/site.py`, `templates/site/`, `portfolio/fullio/` |
| Presence | GitHub README, LinkedIn block, `brand_changes` | **Done** | `elastic_match/presence.py`, `templates/presence/`, `presence` skill |
| Presence | Drift checker | **Done** | `elastic_match/drift.py` |

### 1.3 Job sources

Facts per source live in `config/sources.toml` and the `source-*` skills; probe notes are in [spikes/sources.md](../spikes/sources.md).

| Source | Probe | Decision 7 verdict | Fetcher | Next |
|---|---|---|---|---|
| Greenhouse | Passed | Feed | **Done** | — |
| Lever | Passed | Feed | **Done** | — |
| Ashby | Passed | Feed | **Done** | — |
| Tracker repos | Passed | Discovery (registry) | **Done** (`registry refresh`) | Add more repos |
| Wellfound | Passed | Native posts direct; ATS posts routed to their board | Not built | Owner confirms verdict → build |
| Built In | Passed | Direct (Vancouver, Canada-remote) | Not built | Owner confirms verdict → build |
| HN Who is hiring | Passed | Direct | Not built | Owner confirms verdict → build |
| JobFairr | Passed | Registry feed; direct only for custom ATS | Not built | Owner confirms verdict → build |
| HiringCafe | Passed (browser only) | Direct through browser sessions (owner to confirm) | Not built | Needs browser fetching |
| Workday | Passed | Feed | **Done** | Shorten run time; merge case-only duplicate boards |
| Careers pages | Passed (2 of 14 pages) | Feed; embedded ATS routed to the registry | **Done** | Find hidden ATS for blocked/client-rendered employers |
| Y Combinator jobs | Not probed | — | Not built | Probe (candidate from careerindex, decision 23) |

### 1.4 Known gaps and drift

- Decision 1 and §5 describe MCP tools, but everything runs as CLI commands (`python -m elastic_match.*`). Update decision 1 or build the server.
- Spec Q1–Q9 (§8) are all still open.

### 1.5 Brand material and portfolio

| Area | State | Notes |
|---|---|---|
| Brand material | **Thin, resume out of date** (see §2) | `references/resume v10.pdf` (no bank role), `references/position.md` (current) |
| Portfolio | **Live, out of date, due for deprecation** | `portfolio/developerFolio` → `builderbot2000.github.io/developerFolio`, last commit 2025-12-31. CRA + React 16, deployed by GitHub Actions to `gh-pages`. Its content is input to the brand SoT only |
| `portfolio/fullio` | Empty, reserved | |

## 2. Findings from the inventory (fix before building on the brand)

1. **The resume and portfolio are out of date** (confirmed 2026-11-20). `position.md` is current: *Android developer at a big bank* in Ontario, after ~1 year of consulting. `resume v10.pdf` and the portfolio still show **Cyberium Group, April 2025 – Present** (Richmond, BC) with no bank role and a Surrey, BC address. The brand SoT must be built from current facts, with the bank role's dates, title and bullets supplied by the owner. → **Q1**
2. **`position.md` was copied from another project ("Prospekt").** It links to `MANDATE.md` and `initiatives/…`, which don't exist here, and most of it (savings, TFSA, debt, risk limits) is irrelevant and sensitive. Elastic Match needs a trimmed career profile, not this file. → **Q2**
3. **The MS dates look wrong on the resume.** "September 2024 – April 2026" sits on the hackathon line, and the MS line has no dates. Check this before it is generated into anything.
4. **The portfolio still has template content.** The achievements (Google Code-In finalist, Google Assistant Action, PWA certificate from SMIT) and the hidden blogs, talks and podcast sections belong to the template author. `deploy.yml` still has `MEDIUM_USERNAME: "saadpasta"`. Displaying achievements that aren't yours breaks the truthfulness rule. Even though the site is being deprecated, **hide those achievements now**, a one-line change, until the replacement is live.
5. **A resume PDF is published in the public portfolio repo.** `src/containers/greeting/resume.pdf` is a different file from v10 and is committed (likely with phone number and email). Decide what the public resume shows: perhaps no phone and a contact email only. → **Q3**
6. `portfolio/developerFolio/.env` is git-ignored, which is correct.

## 3. Architecture

```
            discovery lists (tracker repos, HN, directories)
                              │  (decision 7: discovery only)
                              ▼
 ┌──────────┐   ┌──────────────────┐   ┌──────────────┐   ┌──────────────────┐
 │ registry │──▶│ fetchers (ATS    │──▶│ normalize +  │──▶│ SQLite: posts    │
 │ company→ │   │ JSON, Workday,   │   │ dedupe + tag │   │                  │
 │ board    │   │ careers HTML)    │   └──────────────┘   └────────┬─────────┘
 └──────────┘   └──────────────────┘                               │
                                                                   ▼
 ┌────────────────┐    ┌──────────────┐    ┌───────────────┐    ┌───────────────┐
 │ brand SoT      │───▶│ fit scoring  │───▶│ distribution  │───▶│ application   │
 │ (brand.yaml)   │    │ (LLM, trimmed│    │ (threshold +  │    │ queue → human │
 └──────┬─────────┘    │  text)       │    │  experiment   │    │ 1-click submit│
        │              └──────────────┘    │  arm)         │    └──────┬────────┘
        │                                  └───────────────┘           ▼
        │                                                     ┌───────────────┐
        ▼                                                     │ outcomes +    │
 ┌────────────────────────────┐                               │ experiment    │
 │ generators: resume, cover  │                               │ reports       │
 │ letter, portfolio.js, GH   │                               └───────────────┘
 │ README + drift checker     │
 └────────────────────────────┘
```

Everything runs locally. The MCP server (decision 1) exposes the bulk operations, so the agent drives the pipeline and only ever sees summaries and trimmed posts.

### Proposed layout

```
elastic_match/
  elastic_match/            Python package
    sources/          greenhouse.py, lever.py, ashby.py, workday.py, careers_html.py, hn.py
    registry.py       company → board registry in SQLite (built)
    normalize.py      common post format: location/pay/date/url parsing, validation (built)
    tag.py            rule tags: seniority / years_min / role / scope (built; LLM fallback later)
    rank.py           hard filter, rule score, LLM ranking hand-off, shortlist (built)
    brand/            schema, loaders, generators, drift check
    apply.py          queue, variant choice, application records
    experiments.py    hypotheses, assignment, stats
    db.py             SQLite schema, upsert, run records (built)
    status.py         run report + resume backlog from SQLite (built)
    dedupe.py         merge identical postings after normalize (built)
    prune.py          retention: expired posts, raw pages, logs (built)
  mcp_server.py       MCP tool surface
  data/               elastic-match.db, generated outputs (git-ignored)
  references/         raw PII input (git-ignored)
  spikes/             unchanged; proofs before building
  tests/
```

## 4. Data model (SQLite)

| Table | Key columns | Purpose |
|---|---|---|
| `companies` | id, name, aliases, hq, size_hint, tags (game studio, etc.) | Canonical company |
| `boards` | id (`ats:board_key`), ats, board_key, company, locations (json sample), discovered_from, pinned, status (active/empty/missing), hits (json per profile), fail_count, last_total, added_at, last_checked_at, last_ok_at | The registry. Health is tracked per board |
| `fetch_runs` | id, run_id, source, profile, at, status, since, fetched, kept, new, gone, needs_extraction, dropped_role, dropped_location, duration_s, notes, log | Uptime and churn metrics; the last `ok` row per source is the next run's `since` (decision 16). Mirrors `data/fetch_runs.jsonl`. Never pruned |
| `stage_runs` | id, run_id, source, stage, at, n_in, n_out, n_failed, notes | One row per stage batch, written as it happens. `python -m elastic_match.status` builds run reports from this and `posts` (decision 16) |
| `raw_pages` | post_id, url, fetched_at, trimmed_text | Detail text a code parser couldn't handle, kept for `posting-extractor` (decision 13). Pruned once extracted or after `raw_page_days` (decision 18) |
| `posts` | id (sha of ats+board+job_id), company_id, board_id, source, run_id, **stage** (`fetched`/`needs_extraction`/`normalized`/`deduped`/`tagged`/`scored`/`queued`; terminal `dropped`/`duplicate`), title, location_raw, city, region, country, locations (json list), workplace (`onsite`/`hybrid`/`remote`), remote_scope (json list of alpha-2 countries and/or areas such as `global`, `north_america`), comp_min, comp_max, currency (ISO 4217), comp_period, url, apply_url, posted_at, first_seen_at, last_seen_at, closed_at, description_text, content_hash | One row per post, written as soon as the fetcher parses it (`elastic_match/db.py`). The common format is defined and enforced by `elastic_match/normalize.py` (decision 20). Deleted by `elastic_match.prune` once not seen for `post_expiry_days` after its source's last good fetch, unless queued (decision 18) |
| `post_tags` | post_id, kind (seniority/role/years_min/scope; stack later), value, method (rule/llm), confidence | Decision 8: tags, not filters |
| `dup_links` | post_id, canonical_id, reason (`same_title_location`/`same_description`/`transitive`), linked_at | Written by `elastic_match.dedupe` after normalization (decision 17) |
| `fit_scores` | post_id, profile, brand_version, score 0–100, must_haves_met, must_haves_missing, seniority_gap, explanation, model, scored_at | Explainable fit, versioned against the brand |
| `variants` | id, kind (resume/cover), brand_version, params, file_path, hash | Every generated document, reproducible |
| `hypotheses` | id, thesis, metric, arms (json), start, end, status, result, decision | The hypothesis log |
| `applications` | id, post_id, resume_variant_id, cover_variant_id, hypothesis_id, arm, channel, status (queued/submitted/failed/withdrawn), queued_at, submitted_at | **The core experiment record** |
| `outcomes` | id, application_id, stage (viewed/rejected/callback/screen/interview/offer/silence), at, source (email/manual), note | Funnel events. "Silence" is set automatically after N days (**Q7**) |
| `brand_changes` | id, target (resume/portfolio/github/linkedin), diff, approved_by, applied_at | Audit log for public changes |

## 5. Pillar specs

### 5.1 Sourcing

- **Sources in order:** Greenhouse, Lever, Ashby (passed) → Workday (`/wday/cxs/{tenant}/{site}/jobs` JSON, must pass a spike) → careers-page HTML watcher (fetch + diff) → HN "Who is hiring" (Canada-remote) → aggregator API such as Adzuna (spike).
- **Registry growth:** `distill_repo.py` across several tracker repos, plus hand-curated Vancouver lists (BC Tech and others). Boards that fail N times in a row get flagged, not deleted.
- **Schedule:** daily bulk fetch (**Q5**: local Task Scheduler vs. on demand only). Polite rate limiting, a generic User-Agent, and no login-walled scraping.
- **Location parser** (`elastic_match/normalize.py`, built) produces `locations`, `city/region/country`, `workplace` and `remote_scope`. This is the gate the spike found was too loose. `remote_scope` is generic (countries and areas), not tied to any profile's location.
- **Search profiles** (decision 12): `config/profiles/{name}.toml` holds intents, the role + location include rule and per-source vocabulary; `elastic_match/search_map.py` applies it. Runs are orchestrated in the main session (decision 11): the `coordinator` skill runs the pipeline, the `fetch-manager` skill dispatches one background `source-fetcher` subagent per source (`python -m elastic_match.fetch`), and each finished source moves on to the next stage straight away.
- **Per-posting work** (decision 13): parse in code where possible (list response, then code detail loop, then browser detail loop with a site parser). Batched `posting-extractor` subagents (about 20 posts each) are the fallback; they read `raw_pages` and write fields back through `python -m elastic_match.extract`.
- **Tagging:** rules first (title keywords, years regex), with an LLM pass (a subagent) on trimmed descriptions only where the rules are unsure. Tags: seniority, role family, years_min, stack, remote scope, comp if stated.
- **Freshness/ghost signals:** `posted_at` age, `last_seen_at`, reposts (same company + title + near-identical `content_hash`), and posts open longer than 60 days get flagged.
- **MCP tools:** `fetch_all(sources?, since?)`, `fetch_board(id)`, `registry_add(company, url)`, `search_posts(query, tags, location, limit)` returns IDs and one-line summaries, `get_post(id, trimmed=True)`, `source_health()`. All return counts and IDs, never raw dumps.

### 5.2 Fit scoring and application

- **Input:** trimmed post text plus the compact brand inventory generated from `brand.yaml` (never PDFs or raw `references/`, decision 15). **Output:** a score from 0 to 100, plus must-haves met/missing, nice-to-haves, location fit, seniority gap, and a two-line rationale. Cached per (post, brand_version).
- **Hard gates at distribution** (not sourcing): location/remote scope, and seniority more than one step above the arm being tested.
- **Variant assembly (decision 31):** the `resume-tailor` agent selects brand IDs and their order (roles, bullets, education notes, skills, layout); code copies all text verbatim from `brand.yaml` into the fixed, modular SheetsResume template (`templates/resume/sheets/`, one partial per section, no summary) → Typst → one-page PDF. The agent writes no resume text. The cover letter is a constrained LLM draft that only uses brand facts and gets a **truthfulness check**: every claim must trace back to a brand item ID.
- **Submission:** all channels start as **queued for one-click human submission**: the queue shows the post URL, the files and pre-filled answers. Auto-submit only happens per channel once the owner grants standing permission. Every submission writes an `applications` row *before* it goes out.
- **Scoring** is done by `elastic_match.score`, which asks one of the owner's subscriptions through acpx (decision 40), or by scoring subagents (decision 10) that read trimmed posts and write scores back through the CLI.
- **MCP tools:** `score_posts(ids|query)` (returns the batch to score, stores results), `queue_application(post_id, hypothesis_id?)`, `list_queue()`, `mark_submitted(app_id)`, `record_outcome(app_id, stage, note)`.

### 5.3 Experiments

- **The honest maths:** typical cold-application callback rates are about 2–10%. Detecting 5% → 10% at α=0.05 with 80% power needs about **430 applications per arm**. The spike suggests about **8–16 fitting posts live at once** across the current boards. So classic A/B tests will be **underpowered for months**.
- **Consequences for the design:**
  - Test **few, large-effect** hypotheses at a time (e.g. "apply one level above" or a "tailored vs. generic resume"), not wording tweaks.
  - Report **Beta-Binomial posteriors and 95% intervals** per arm, plus P(variant > control). Set a minimum n before any verdict (default 30 per arm; a winner needs P > 0.95 and n met).
  - **Randomize per application** (stratified by role family and seniority gap), with the assignment recorded at queue time.
  - Treat earlier funnel stages (any response, including rejections within 7 days) as secondary metrics, because they produce more events.
- **Hypothesis log** lives in the `hypotheses` table and is rendered to a markdown report.
- **Starting candidates** (**Q8**): H1 tailored vs. base resume; H2 cover letter vs. none; H3 apply at the 2–4 year band vs. 5+ year "senior" posts; H4 leading with AI/data vs. leading with mobile/Android.

### 5.4 Brand

- **Source of truth:** `brand/brand.yaml` (private, git-ignored or in a private repo, **Q4**). It holds identity (public vs. private contact fields), roles with **dated, ID'd bullets**, projects, skills (with evidence links to roles and projects), education, achievements, preferences and targets. Every fact gets an ID, so generated text can cite it.
- **Built by:** an extraction pass over `references/` → draft YAML → **owner review**. Nothing enters the SoT unapproved.
- **Generators:** resume (base + tailored) → PDF. The **new portfolio** (replacing developerFolio, **Q9**) is generated from or checked against the SoT; the output is a **patch for review**, never a push. GitHub profile README. A LinkedIn text block for manual paste.
- **Drift checker:** compares the SoT with the live portfolio, GitHub pinned repos and descriptions (via the API), and the newest resume PDF. Reports missing, stale or contradictory facts. Runs before any application batch.
- **Publishing:** every public change produces a diff, gets owner approval, is applied, and is logged in `brand_changes`.

## 6. Non-functional requirements

- Python 3.12 with `requests`, `pydantic`, `sqlite3` (stdlib), `mcp` SDK, `pytest`. **No LLM API and no API key** (decision 11): every LLM step (tagging fallback, scoring, writing) runs in the agent session or its subagents, and Python only does deterministic work.
- **Token budget:** the LLM sees only trimmed posts (no boilerplate, EEO text or benefits) and summaries. Fetching never costs tokens, and that includes browser-only sites. Fetchers filter with site parameters and a keyword include rule (decision 8). Scoring runs in batched subagents on smaller models (decision 10), with token usage logged per call.
- **PII:** the DB, references, brand.yaml and generated resumes are all git-ignored. The logs hold IDs, not contact details.
- **Auditability:** applications, brand changes and experiment assignments are append-only, with timestamps.
- **Health metrics:** `source_health()` reports board uptime, new and closed posts per week, duplicate rate and failed submissions.

## 7. Milestones

Current status of each milestone: §1.1.

| # | Milestone | Done when | Fits timeline |
|---|---|---|---|
| M0 | **Housekeeping** | `git init` (private remote), current job history captured (Q1), Q2–Q3 answered, template achievements hidden on the old portfolio | Now |
| M1 | **Brand SoT v1** | `brand.yaml` approved with the bank role; resume v11 generated from it | Dec 2026 |
| M2 | **Ingest core** | SQLite + GH/Lever/Ashby fetchers + registry + location parser + MCP `fetch_all`/`search_posts`; weekly churn measured through December | Dec 2026 |
| M3 | **Workday + careers watcher** | Workday spike passed and fetcher built; Vancouver large employers covered | Jan 2027 |
| M4 | **Tagging + fit scoring** | Tags and explained scores on all live posts; owner spot-checks 30 and agrees with ≥80% | Feb 2027 |
| M5 | **Apply queue + tracking** | Variant generation, human-submit queue, application + outcome logging | Feb–Mar 2027 |
| M6 | **Experiments v1** | H1 running with stratified assignment and posterior reports | Spring 2027 market test |
| M7 | **New portfolio + brand sync** | Replacement portfolio live and fed by the SoT; developerFolio retired (redirect to the new site); GitHub README, LinkedIn block, pre-batch drift gate | Before spring 2027 market test |
| M8 | **Main search** | Pipeline at full volume, more hypotheses | Fall 2027 – spring 2028 |

### 7.1 MVP milestones (Jira)

Since 2026-12-13 the Jira project ELM plans by five MVP capabilities. Each is an epic (the Jira Timeline row) and a release of the same name (the Releases page). The M0–M7 epics were closed as replaced and their tasks moved; M8 (ELM-50) stays as the post-MVP epic. Target dates are proposals.

| MVP | Capability | Epic | Target |
|---|---|---|---|
| 1 | **Sourcing**: grab a curated list of postings from a source set named at the prompt | ELM-65 | 31 Dec 2026 |
| 2 | **Matching**: match postings to the brand and narrow them to the best fits | ELM-66 | 31 Jan 2027 |
| 3 | **Tracking**: pick, choose and track job prospects | ELM-67 | 28 Feb 2027 |
| 4 | **Auto-apply**: fill in and submit applications with no manual action in channels the owner has granted standing permission; a new channel needs one approval first, and CAPTCHAs or bot checks pause for the owner | ELM-55 | 31 Mar 2027 |
| 5 | **Telemetry**: track responses and A/B test applications to model the job market | ELM-68 | 30 Apr 2027 |

Work outside the five capabilities (housekeeping, resume v11, churn, blocked employer pages, portfolio and brand sync) sits in ELM-69, *Beyond MVP*.

## 8. Open questions

- **Q1.** ~~Which is current?~~ Resolved: resume and portfolio are out of date. **Still needed:** the bank role's title, start date, team and 3–5 real bullets, plus Cyberium's end date and the MS dates.
- **Q2.** Can I replace `references/position.md` with a trimmed `career-profile.md` (career facts and targets only, without finances)?
- **Q3.** What contact info is allowed on the public resume and portfolio (phone, personal email, city)?
- **Q4.** Should brand.yaml and the DB live only on this machine, or in a **private** GitHub repo for backup?
- **Q5.** Should fetching be scheduled locally (Windows Task Scheduler) or only on demand through an agent? (Since decision 11, code fetchers need no LLM, so Task Scheduler can run them headless; tagging and scoring still need a session.)
- **Q6.** How will outcomes be captured? Manual `record_outcome`, or parsing of a dedicated application inbox? (Gmail would need connecting; a dedicated alias makes this much easier.)
- **Q7.** After how many days without a response does an application count as "silence": 21 or 30?
- **Q8.** Which hypothesis runs first? Also, is an LLM-written cover letter acceptable at all, given the truthfulness check?
- **Q9.** developerFolio is being deprecated. Is `portfolio/fullio` its replacement? What stack and host (e.g. a static site generated from `brand.yaml` on GitHub Pages)? Should the old URL redirect?
