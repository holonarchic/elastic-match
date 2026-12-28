---
name: source-browser-boards
description: Fetch LinkedIn, Indeed and Glassdoor job searches with the Playwright fetchers ported from careerindex (a visible Chromium, started from the main session). Use when an Elastic Match run reaches a linkedin, indeed or glassdoor source, when the owner wants to sign in to Indeed or Glassdoor for more results, or when one of these sources breaks or needs a probe. Don't load it unless a pipeline step or the owner names this source.
disable-model-invocation: true
---

# Source: LinkedIn / Indeed / Glassdoor (browser)

**Status:** ported from careerindex 2026-12-13 (decision 23). **LinkedIn: probe passed 2026-12-13** (`spikes/linkedin_probe.py --full`). **Indeed: probe passed 2026-12-13** (`spikes/indeed_probe.py --full`). **Glassdoor: probe passed** (decision 30; 10/10 posts 2026-12-13; the full run kept 99, then hit a 429; `spikes/sources.md` §10). Run a [[source-probe]] before setting `status = "passed"` in `config/sources.toml`. Code: `elastic_match/sources/linkedin.py`, `indeed.py`, `glassdoor.py`; shared runtime `_browser.py`; shared parsers `_careerindex.py`.

## Setup (once)
`python -m pip install -r requirements.txt`, then `python -m playwright install chromium`.

## Running
The [[fetch-manager]] starts one at a time from the main session: `python -m elastic_match.fetch {source} --profile {p} --run-id {id}`. A Chromium window opens. On a bot check (Cloudflare "Just a moment...") the run waits up to `[browser] challenge_wait_s` for it to clear on its own, then retries once in a fresh tab after `RETRY_WAIT` (10 s), then ends `blocked`, keeping posts already parsed. The owner doesn't clear checks (decision 29). A sign-in wall still waits for the owner to sign in.

Sign-in (Indeed, Glassdoor): `python -m elastic_match.sources._browser login {source}` opens the login page in the source's persistent profile (`data/browser/{source}/`, gitignored). After the owner signs in and closes the window, runs read up to 10 pages per search instead of 1 (Indeed) or 3 (Glassdoor). `logout {source}` deletes the profile.

`[browser] delegate_user_browser_authority` (default true) keeps careerindex's launch settings: AutomationControlled off, `navigator.webdriver` false. No user-agent override: Chromium sends its own (the hard-coded Chrome 131/124 strings went stale and disagreed with the browser's client hints). This is the owner's call (decision 6).

## Search vocabulary
From the profile's `[sources.{source}]`: `params_from = "queries"` (the intent phrases), `searches` (one entry per site search: `location`, `work_types`), optional `recency` (day/week/month; otherwise derived from the last good fetch) and `max_results`. Leave `seniorities` unset (decision 8). A search with `work_types = ["remote"]` only adds "remote" to each card's location for the include rule.

## Per site
- **LinkedIn:** logged-out `linkedin.com/jobs/search/` (`keywords`, `location`, `f_WT`, `f_TPR`, `f_E`, `start`). 25 cards a page, 3 pages max, stops on a short page or after 5 unparseable cards. Detail page per kept card, 3 s apart: description, applicant count (`extra.applicant_count`); a job seen earlier in the run is not fetched again. **429 handling (probe 2026-12-13):** LinkedIn often serves the full page with HTTP 429 and a "Sign in to view more jobs" modal, so the content is read whatever the status. A page with no content (it redirects to the homepage) gets one retry in a fresh tab after `RETRY_WAIT` (10 s; owner's call); if that is walled too, the run stops `blocked` and keeps the cards already read. Full shape (32 searches × 10): about 35 min, about 40 429s, none fatal. No employer apply link: match companies to the registry by name.
- **Indeed** (probe 2026-12-13, logged out, `--full`): 32 searches × max 10 kept, 32 navigations in 7.5 min, 101 posts, 101/101 descriptions from the side panel, no blocks.
  - **Host routing:** a bare country uses that country's host with no `l` (Canada → `ca.indeed.com`). A place ending in a Canadian province or territory ("Vancouver, BC", "Toronto, Ontario") goes to `ca.indeed.com`, a US state to `www`, with the place as `l`. Anything else goes to `www`. (The US host searching "Vancouver, BC" returned only US jobs.)
  - **Results:** signed out, one page (about 15 cards) per search. Cards are read in one pass: title, company, location, pay text (`extra.comp_text`). No posting age on the cards since the 2026-12 layout, so `posted_at` stays empty and the search's `fromage` bounds it.
  - **Decoy cards:** results carry hidden cards with made-up job keys (e.g. `abcdef0123456789`). Their click times out, their job page 404s, and opening one drew a Cloudflare 403. Visibility is read from the live page (`VISIBILITY_JS`); hidden cards are never counted, stored, clicked or opened (32 skipped in the full run).
  - **Description:** per kept card, 3 s apart, the card is clicked and the side panel's description is read once the panel's text has changed (Indeed preselects a job). An empty or stale panel falls back to `{host}/viewjob?jk=` in a second tab; after 3 empty panels with none read, the run goes straight to the job page.
  - **Layout** (React Native Web, 2026-12): the description is `.simple-job-description-html`, with `#jobDescriptionText` (old layout) tried second. Never select on the generated `css-*`/`r-*` classes; stable anchors are `data-testid` values (`vj-job-description-heading`, `viewjob-main-content`).
  - **Blocks:** content behind a 403/429 is read; a walled page gets one fresh-tab retry after 10 s, then `blocked`; a bot check as above.
  - **Stored URL:** `www.indeed.com/viewjob?jk=`. No employer apply link: match companies to the registry by name.
- **Glassdoor** (UI-driven; probe passed, decision 30): the keyword URL redirects to glassdoor.ca's all-of-Canada search, dropping `locKeyword`, `fromAge` and `p=`.
  - **Search:** type the place into `#searchBar-location`, pick the matching suggestion by keyboard, submit, and check the page names the place (unverified: noted; the include rule filters by card location). The "Date posted" / "Remote only" chips are tried when the URL dropped those filters; cards count as remote only if the remote filter is verified.
  - **Paging:** "Show more jobs" (`[data-test="load-more"]`), about 30 cards a click, 3 pages signed out (10 signed in); stop on no new job IDs, no button, the page limit or `max_results`. Overlays covering a button get Escape, close, one more click.
  - **Error state** ("This page didn't load properly"): `RETRY_WAIT` (10 s), one "Try again", one fresh-tab reload, then `blocked`, keeping cards already saved.
  - **Descriptions:** from the results page's side panel (click the card, wait until the panel shows that job, "Show more" `[data-test="show-more-cta"]`); the job page, on the results host (card links point to fr.glassdoor.ca), is the fallback; a failed card click is retried once first. The description is `[class*="JobDetails_jobDescription"]` (no data-test or id; confirmed 2026-12-13). Pay and rating (`extra.company_rating`) from the panel; Glassdoor's "Est." pay goes to `extra.comp_estimate`, never the pay columns. Closed jobs are skipped; hidden cards are skipped.
  - **Card ages:** "5d", "24h"; "30d+" stays empty.
  - **Rate:** two 429s, each on the 10th job page of a run (one after 17 searches of the full shape); side-panel reads have not drawn one; about 7 sessions a day drew Cloudflare checks. The last run met an interactive "Verify you are human" check on the first page, which never clears by itself.

Selectors live in each module's `SELECTORS`. When a site changes its DOM, update them there, plus the HTML in `tests/test_careerindex_sources.py` and the source's own `tests/test_{source}.py`.
