---
name: source-browser-boards
description: Fetch LinkedIn, Indeed and Glassdoor job searches with the Playwright fetchers ported from careerindex (a visible Chromium, started from the main session). Use when an Elastic Match run reaches a linkedin, indeed or glassdoor source, when the owner wants to sign in to Indeed or Glassdoor for more results, or when one of these sources breaks or needs a probe.
disable-model-invocation: true
---

# Source: LinkedIn / Indeed / Glassdoor (browser)

**Status:** ported from careerindex 2026-12-13 (decision 23). **LinkedIn: probe passed 2026-12-13** (`spikes/linkedin_probe.py --full`; condition: the first daily run must also finish clean). **Indeed, Glassdoor: unprobed** (decision 4). Run a [[source-probe]] before setting `status = "passed"` in `config/sources.toml`. Code: `elastic_match/sources/linkedin.py`, `indeed.py`, `glassdoor.py`; shared runtime `_browser.py`; shared parsers `_careerindex.py`.

## Setup (once)
`python -m pip install -r requirements.txt`, then `python -m playwright install chromium`.

## Running
The [[fetch-manager]] starts one at a time from the main session: `python -m elastic_match.fetch {source} --profile {p} --run-id {id}`. A Chromium window opens. On a security check or sign-in wall the run prints a line to stderr and waits up to `[browser] challenge_wait_s` for the owner to clear it in the window; if it is still there, the source ends `blocked`, and posts already parsed stay saved.

Sign-in (Indeed, Glassdoor): `python -m elastic_match.sources._browser login {source}` opens the login page in the source's persistent profile (`data/browser/{source}/`, gitignored). After the owner signs in and closes the window, runs read up to 10 pages per search instead of 1 (Indeed) or 3 (Glassdoor). `logout {source}` deletes the profile.

`[browser] delegate_user_browser_authority` (default true) keeps careerindex's launch settings: AutomationControlled off, `navigator.webdriver` false. No user-agent override: Chromium sends its own (the hard-coded Chrome 131/124 strings went stale and disagreed with the browser's client hints). This is the owner's call (decision 6).

## Search vocabulary
From the profile's `[sources.{source}]`: `params_from = "queries"` (the intent phrases), `searches` (one entry per site search: `location`, `work_types`), optional `recency` (day/week/month; otherwise derived from the last good fetch) and `max_results`. Leave `seniorities` unset (decision 8). A search with `work_types = ["remote"]` only adds "remote" to each card's location for the include rule.

## Per site
- **LinkedIn:** logged-out `linkedin.com/jobs/search/` (`keywords`, `location`, `f_WT`, `f_TPR`, `f_E`, `start`). 25 cards a page, 3 pages max, stops on a short page or after 5 unparseable cards. Detail page per kept card, 3 s apart: description, applicant count (`extra.applicant_count`); a job seen earlier in the run is not fetched again. **429 handling (probe 2026-12-13):** LinkedIn often serves the full page with HTTP 429 and a "Sign in to view more jobs" modal, so the content is read whatever the status. A page with no content (it redirects to the homepage) gets one retry in a fresh tab after `RETRY_WAIT` (10 s; owner's call); if that is walled too, the run stops `blocked` and keeps the cards already read. Full shape (32 searches × 10): about 35 min, about 40 429s, none fatal. No employer apply link: match companies to the registry by name.
- **Indeed:** a country location uses that country's host (Canada → `ca.indeed.com`). Cards are read in one pass, then each kept card is clicked for the inline description, 3 s apart. URL: `www.indeed.com/viewjob?jk=`.
- **Glassdoor:** about 30 cards a page; it follows "next". The first page is retried without the location if it comes back empty. The job page gives the description, pay and rating (`extra.company_rating`); closed jobs are skipped. Glassdoor's own "Est." pay goes to `extra.comp_estimate`, never the pay columns.

Selectors live in each module's `SELECTORS`. When a site changes its DOM, update them there, plus the HTML in `tests/test_careerindex_sources.py`.
