# Sourcing spike: candidate sources

Status: **in progress**, first probe run 2026-11-15. Decision 4 in [docs/decisions.md](../docs/decisions.md) requires a candidate to pass this spike before the pipeline builds on it.

## Target profile (derived from [references/](../references/))

| Dimension | Target |
|---|---|
| Roles | Software developer / engineer (intermediate or junior-to-intermediate), Android/mobile, data pipeline / data engineer, applied-AI / LLM application engineer, full stack (Python, TS/React, C#) |
| Experience to match | About 2 years of professional development (consulting with AI/RAG and data pipelines, then Android at a big bank), plus a BSc and MS in CS |
| Location | **Vancouver hybrid, at most 2 office days a week.** Canada-remote is acceptable. Toronto is less relevant. US-remote and relocation are not pursued |
| Pay | $80k–100k CAD |
| Timeline | Test the market spring 2027. Main search fall 2027 to spring 2028 |
| Bonus fit | Game studios (game design interest) |

**Filtering policy:** focus the funnel through search terms and exclude at distribution. Sourcing excludes no roles. Seniority, role type and fit are recorded as **tags** on each post. The decision to apply, and which experiment arm a post goes to, is made when applications are distributed. That keeps "apply above level" testable as a hypothesis instead of filtering it out up front.

## Probe: public ATS board APIs

[ats_probe.py](ats_probe.py) tries slug guesses from [companies.txt](companies.txt) on the Greenhouse, Lever and Ashby public APIs. Raw output is in `results/ats_probe.json`.

### Run 1 (40 companies)

**Found on a public ATS: 25 of 40** (Greenhouse 11, Ashby 10, Lever 4). Four of those boards were empty (Thinkific, Unbounce, Mojio, Wealthsimple on Lever), probably because those companies have moved to a different ATS.

**Not found: 15.** Clio, Copperleaf, Absolute, Bench, Dapper Labs, D-Wave, Fortinet, Rivian, Grammarly, Shopify, Ada, Relic, Phoenix Labs, East Side Games, Hothead. They are on Workday, SmartRecruiters, a custom career site, or a slug the probe didn't guess.

**Real fits after reading the matches by hand: about 5–8 across all boards.** Examples are Hootsuite *Junior Software Developer* (Vancouver), Trulioo *Intermediate Software Engineer (Agentic AI)* (Vancouver), Trulioo *QA Engineer*, Wave *Senior Software Engineer* (Canada remote), and Jane / Procurify (Canada remote).

### Findings

1. **The data is good and costs no tokens.** Clean JSON with title, location and a URL. One run takes about 40 seconds and needs no LLM calls.
2. **Location filtering must be precise.** Matching on "remote" let in US-only and Argentina-remote roles (Samsara, Amperity). Each location needs parsing into city/region/country plus remote scope (`Remote - US` ≠ `Remote - Canada`).
3. **Most engineering posts are tagged senior or above.** Seniority becomes a tag, inferred from the title and the years the description asks for, and distribution uses it. It is not a sourcing filter.
4. **Coverage gap: the largest Vancouver employers aren't on these three ATS.** Amazon, Microsoft, EA, SAP, the banks, Clio and Shopify mostly use Workday or their own career sites. Greenhouse, Lever and Ashby cover the mid-size SaaS segment well, but on their own they aren't enough.
5. **The role regex is too loose.** "Engineer" matched biotech and IT roles (AbCellera, 1Password IAM). Role classification should look at the description, which is where an LLM step pays for its tokens.

### Run 2: seniority scan (2026-11-15)

[seniority_scan.py](seniority_scan.py) re-fetches the 25 boards with full descriptions. It keeps tech titles located in Canada and extracts the smallest "N years" figure that appears near experience wording.

**144 tech-titled posts in Canada:** 3 at 0–1 years, 20 at 2–4, 39 at 5–7, 21 at 8+, and 61 with no years stated (47 of those have senior titles).

After reading the 2–4 band by hand (Vancouver + Canada-remote), it shrinks to **about 8 real individual-contributor dev roles**:
- Trulioo Intermediate SWE (Agentic AI)
- 1Password Developer (Device Trust)
- 1Password .NET Developer
- 1Password Security Engineer
- Samsara Data Engineer
- Samsara SWE (Data Platform)
- Wave ML Engineer
- Benevity "Senior" AI Systems Engineer (asks for 3+ years)

The rest of the band is noise: manager roles asking for "2+ years managing", one staff role, and one marketing role. Another **~8 plausible posts state no years**, mostly non-senior Cohere SWE / Forward Deployed Engineer roles and Cohere Web Developer (Vancouver).

**Reading:** the 2–4 year band is about **5–10% of tech posts**, roughly 8–16 live posts across 25 boards at any one time. Extracting the minimum figure with a regex is noisy (it picks up figures like "2+ yrs Python" inside a 5+ year post), so year tagging should be an LLM step on trimmed descriptions. How many new posts appear each week is still unmeasured.

### Gap: small employers ("mom and pop" shops)

Small shops like Cyberium almost never pay for Greenhouse, Lever or Ashby, so the boards above can't see them. They hire through co-op programmes, free or cheap boards, and referrals. Candidate channels:

| Channel | Why it reaches small shops | Access | Status |
|---|---|---|---|
| **HN "Who is hiring?"** (monthly) | Founders post directly, often small or early-stage shops | Official Algolia HN API, free, no auth. Posts are free text, so: regex prefilter, then LLM parse | **Probed:** ~245 posts/month, but only 0–1 Vancouver and ~20 Canada mentions. A further ~38 are remote roles open to Canada, North America or worldwide (remote scope needs checking per post). Useful for Canada-remote, almost nothing for Vancouver |
| **GitHub job-tracker repos** | Curated lists that include small companies | Raw JSON in the repo, free | **Distill only.** Used as company discovery, never as a post feed (see below) |
| **Adzuna API** | Aggregates many Canadian boards, Indeed-style listings included | Official API with a free tier. Depth of Canadian coverage unknown | **Probe** |
| **Indeed / LinkedIn** | Where most small shops actually post | Terms are the owner's call (decision 6) | Owner decides |
| **Wellfound** | Early-stage startups | Login required | Later |
| **Career-page watcher** | Once a small shop is known, check its careers page for changes | Cheap code (fetch + diff) | Build after discovery |

**Discovery vs. acquisition.** For small shops the hard part is *finding the company*, not fetching the post. HN posts, GitHub lists and directories such as the BC Tech member list feed a company list.

**Rejected:** Job Bank Canada (dominated by LMIA-scam listings, useless for tech roles). Co-op portals (enrolment required). The career-page watcher then picks up their openings. Some of this segment hires only through referrals and never posts. Only the brand and outreach side of the project reaches those.

### Run 3: distilling tracker repos into a board registry (2026-11-15)

The tracker repos are simple curated lists. Their value is the **company → apply URL** pairs, not freshness. [distill_repo.py](distill_repo.py) reads a repo's listings JSON, parses the ATS and exact board identifier out of each apply URL, and writes `results/registry.json`. We then poll those primary boards ourselves, which means we see posts before the repo does.

From one source (SimplifyJobs/New-Grad-Positions, 18.7k listings):

| Scope | Companies | Board parsed | Top ATS |
|---|---|---|---|
| All | 3,971 | 3,208 | Workday 1,341 · Greenhouse 600 · Ashby 478 · iCIMS 261 · Lever 224 |
| Canada | 330 | 259 | Workday 169 · Greenhouse 29 · Ashby 31 · iCIMS 23 · Lever 17 |
| Vancouver | 66 | 48 | Workday 25 · Greenhouse 9 · Ashby 9 · iCIMS 7 |

Findings:
- **The slugs are exact**, parsed from real URLs. That fixes the guessing misses from run 1 (D-Wave, Fortinet, Diligent and others appear here).
- **Workday is the largest board type by far**, about half of the Canadian companies. That confirms the Workday fetcher as the next priority.
- The repo is US- and new-grad-centred, so Canadian coverage is a side effect. More repos (and other list types) should be added to `SOURCES`.

### Verdict so far

| Candidate | Verdict |
|---|---|
| Greenhouse / Lever / Ashby public APIs | **Pass (reliable, cheap), but partial coverage.** Keep them as the core source and maintain a curated, growing company list |
| Workday boards (`*.myworkdayjobs.com` JSON endpoint) | **Next to probe.** Needed for the large employers |
| Aggregator APIs (for example, Adzuna Canada) | **To probe.** Wider net for discovering companies; quality unknown |
| LinkedIn | **Pass, browser session (logged out)** (2026-12-13; the clean-first-run condition was dropped 2026-12-17 under decision 30). 32 searches → 206 posts, all with descriptions; 429s with content are read, really walled pages get one fresh-tab retry. Discovery + direct; no employer apply link |
| Indeed | **Pass, browser session (logged out)** (2026-12-13). Full shape: 32 searches → 101 posts, 101/101 descriptions from the side panel, 32 navigations, no blocks. Canadian places route to `ca.indeed.com`; hidden decoy cards are skipped. Discovery + direct; no employer apply link |
| Glassdoor | **Pass, browser session (logged out)** (decision 30; 2026-12-13). URL search ignores the location, so the fetcher drives the search UI (Vancouver verified, date filter). Small run: 10/10 descriptions, 9 from the side panel. Full run: 99 posts in 17 searches, then a 429 on the 10th job page, stopped cleanly. Discovery + direct (owner-confirmed) |
| HiringCafe | **Pass, browser session only** (Cloudflare blocks plain code). Use directly + registry feed |
| Wellfound | **Pass, plain code.** Native posts used directly; ATS-imported posts routed to their board |
| HN "Who is hiring?" (Algolia API) | **Pass, plain code.** Use directly; Canada-remote and small shops Fetcher `hn_whoishiring` built 2026-12-13: 3 API calls, the same 10 kept posts as hnhiring.com |
| hnhiring.com | **Retired** (2026-12-13). Plain HTTP gets a Bunny Shield 403; a browser works and passed, but `hn_whoishiring` reads the same posts without one |
| YC job stories (HN Algolia) | **Pass, plain code** (2026-12-13). ~4 stories a week, 0 Vancouver/Canada-remote fits. Both: ATS links go to the board registry, the rest are used directly |
| Built In Vancouver | **Pass, plain code.** Use directly; no employer apply link, so match by company name |
| JobFairr | **Pass, plain code.** Registry feed (~500 Canadian companies with exact boards); direct use for custom-ATS companies |

Per-source access methods are packaged as skills in `.claude/skills/source-*`.

Candidate job sites: [sources.md](sources.md). **Adopted list (2026-11-21):** HiringCafe, Wellfound, HNHiring, Built In, JobFairr. The rest of that file is background research.

## Next steps

- [ ] Fix slug misses and expand companies.txt (Vancouver tech employer lists).
- [ ] Probe Workday for the big employers.
- [ ] Probe one or two aggregators for coverage of Vancouver roles.
- [ ] Re-run weekly through December to measure freshness and churn (how many posts appear and disappear).
