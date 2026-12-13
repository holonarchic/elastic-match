# autojob: full mandate

autojob is an **automated resume pipeline plus a personal brand engine**. It finds jobs, applies to the ones that fit best, measures what gets callbacks, and keeps the owner's public presence current and consistent with what the applications say.

## Mission

Turn job hunting from manual, unmeasured effort into a system that:

1. **Sources** job posts automatically from reliable sources.
2. **Matches and applies** to each post using the best-fitting materials from the personal brand.
3. **Experiments**: runs A/B tests on hypotheses about what improves callbacks, and tracks the results.
4. **Maintains the brand**: keeps the portfolio, GitHub and other public accounts current, coherent and in line with what applications claim.

## Pillars

### 1. Job sourcing (ingest)
- Pull posts from **reliable, legitimate sources**: official ATS feeds and APIs (Greenhouse, Lever, Ashby, Workday boards), company career pages, and job APIs that allow automated access.
- Normalize every post into one shared schema (company, title, location/remote, comp, requirements, source, URL, date posted, unique ID).
- Deduplicate across sources. Filter out stale posts, reposts, scams and ghost jobs.

### 2. Fit scoring and application (act)
- Score each post against the brand inventory (skills, projects, experience, preferences) and explain the score.
- Choose or assemble the **best-fit resume variant and cover letter** from approved brand material.
- Submit through channels that allow automation. Otherwise, queue the application for one-click human submission.
- Record every application: which variant, which experiment arm, and a timestamp. Without that record the experiment data is worthless.

### 3. Callback optimization (learn)
- Every change to resumes or cover letters is framed as a **hypothesis** with a control arm and a variant arm.
- Track outcomes through the funnel: applied → viewed (if known) → callback/screen → interview → offer, plus rejections and silence.
- Callback rates are low and samples are small. Report confidence intervals and minimum sample sizes. Don't declare a winner from noise.
- Keep a hypothesis log: the thesis, the arms, start and end dates, the result and the decision.

### 4. Personal brand management (present)
- **Portfolio**: [portfolio/developerFolio](../portfolio/developerFolio) is a React site (remote: `Builderbot2000/developerFolio`), and its content lives in `src/portfolio.js`. [portfolio/fullio](../portfolio/fullio) is reserved and currently empty.
- **GitHub**: profile README, pinned repos, repo descriptions and activity hygiene.
- **Other public accounts** (LinkedIn, etc.): keep them in line with the canonical brand data.
- One **source of truth** for brand data. Resumes, portfolio and profiles are all generated from it or checked against it, so they never contradict each other.

## Non-negotiables

- **Truthfulness.** Generated material may reframe, select and emphasize real experience. It must never invent experience, credentials, employers or dates.
- **Human approval for public actions.** Posting to public accounts, pushing to the live portfolio and submitting applications in new or untrusted channels all need explicit approval until the owner grants standing permission for a specific channel.
- **Secrets stay local.** Credentials live in `.env` files that are never committed (note: `portfolio/developerFolio/.env` exists). PII such as the resume, contact details and application history stays out of public repos and logs.
- **Everything is logged.** Every application, every brand change and every experiment assignment is recorded and auditable.

## Success metrics

- Callback rate per application, overall and per experiment arm. This is the north-star metric.
- Applications per week at or above the fit threshold, with low manual effort per application.
- Brand consistency: no drift between the resume, portfolio and profiles.
- Pipeline health: source uptime, duplicate rate, failed submissions.


Decisions: [decisions.md](decisions.md). Spec and milestones: [spec.md](spec.md).
