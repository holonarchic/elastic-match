# Auto-apply plan (MVP 4, ELM-55)

`Draft 2026-12-18` · Not yet approved. Owner direction (2026-12-18): **the workflow never stops to ask**. Decisions go to [decisions.md](decisions.md) once the owner approves the plan.

## 1. What the forms look like

Read-only check on 2026-12-18 of every scored post with fit ≥ 50 (42 posts: Greenhouse 18, Workday 15, Ashby 9).

- Greenhouse and Ashby return their form questions as JSON, without a browser. 25 of those 27 forms were readable; the other 2 returned no posting (probably closed).
- 16 of the 25 need no written answer: contact fields, the resume, and fixed questions (work authorization, sponsorship, province, "how did you hear", previously employed here).
- 9 of the 25 require at least one written answer ("Why Mercury?", "describe an AI feature you shipped").
- No form requires a cover letter, so ELM-35 doesn't block this work.
- 9 of the 25 are one employer (Affirm), so a per-employer limit matters.
- Both form pages load reCAPTCHA code. Whether it challenges a real submit is unknown until one is tried.
- Workday's forms weren't read. They normally need an account per employer and span several pages, so they come second.

## 2. Approach

**No interruptions.** A run works through the whole queue without waiting for anyone, with one exception: a bot check that is still there after the retry may ask for the owner. An application that can't finish is parked with a reason and the run moves on. Owner input happens in two places only, both outside the run:

1. **One setup**, before the first run: the standing answers (§6) and the channels switched on in settings.
2. **One digest** at the end of each run: submitted, parked and why. Parked items can be answered in one batch or ignored. An answer is saved to the bank, so the next run picks those applications up and never parks on that question again.

```
queued -> read form -> resolve answers -> ready -> fill -> submit -> submitted
                            |               |        |        |
                            +---------------+--------+--------+--> parked (reason), next application
```

| Situation | What the run does |
|---|---|
| Optional question, no known answer | Leaves it blank, never parks |
| Required written answer | The `answer-writer` subagent writes it from the brand inventory; submitted without review, lists it in the digest |
| Required fact, no direct answer | Tries everything first: brand, bank, an answer that follows from them, then a neutral option the form offers ("Prefer not to say", "Other", "N/A"). Parks only when none of these exists; facts are never guessed |
| Bot check | Waits for it to clear and retries once in a fresh tab. If it's still there, leaves that window open, notifies the owner and carries on with the next application. Parked if not cleared by the end of the run |
| Security code by email (Greenhouse) | Keeps the tab open and asks the session for the code through `elastic_match.codes`, carries on with the next application, and types the code in once given (decision 34). Stays `unconfirmed` if none comes by the end of the run |
| Channel not switched on | Never picked up; stays queued for the owner to submit by hand |
| No confirmation after the click | Marks it `unconfirmed`, never retries it |
| Posting gone | Marks it `closed` |

**Playwright, driven from Python, as in fetching.** Read the questions through the JSON endpoints, settle every answer before a browser opens, then fill the employer's normal hosted form.

| Option | Verdict |
|---|---|
| **Playwright in Python** (`sources/_browser.py`) | **Chosen.** Already installed and used for fetching, unattended, no tokens per form, testable offline |
| Playwright MCP / Claude in Chrome | A model works every click: slower, costs tokens, needs a live session. Keep as a possible fallback for one-off career sites |
| Direct HTTP submit | The official APIs need the employer's key; imitating the page's own request would break on its reCAPTCHA token |

Checked live 2026-12-18 without filling anything (Mercury, Affirm, Remarcable): each visible question's JSON ID is also the ID or name of its field on the page, so one filler per system works without per-employer selectors. The only IDs not on the page were Greenhouse's paste-in text alternatives to the file uploads and its hidden latitude/longitude (to check: whether picking a location sets them). Still untested: filling dropdowns, uploading, and whether reCAPTCHA objects at submit.

`Session` stays in `sources/_browser.py`, since six sources and their tests use it there; it gains a parameter for the applying browser setting. Reused: launch, navigation retries. New: filling, read-back, submit, the bot-check hand-off.

## 3. Components

| # | Component | What it does |
|---|---|---|
| A | `elastic_match/forms/` (`greenhouse.py`, `ashby.py`, `lever.py`) | Reads a post's form into one shape: question ID, label, type, options, required. A missing posting marks the application closed |
| B | `brand/answers.yaml` (git-ignored) | The owner's standing answers, each with an ID and the question wordings it covers. Owner-approved, like the brand |
| C | `elastic_match/answers.py` | Fills each question from the brand or the answer bank by rule. Leftovers go to a small `form-matcher` subagent that may only pick an existing answer ID or a listed option, never write one (same idea as decision 31) |
| D | Written answers | The `answer-writer` subagent writes them from the brand inventory (Python never calls a model, decision 11). Code saves them per application, and reuses them when the same employer asks the same thing. |
| E | `elastic_match/submit.py` | Playwright fills the form, attaches the PDF, reads the fields back and compares, takes a screenshot. `fill` stops there; `submit` clicks and waits for the confirmation page |
| F | Channel switch (ELM-62) | `[autoapply] channels` in settings. The owner listing a channel is its standing permission; `submit` refuses any other. Each submission records the channel |
| G | `python -m elastic_match.submit run` + digest | Works through the queue unattended, one application at a time, and prints counts and parked reasons |

### The shared queue

One queue, the `applications` table, with two ways in:

| How it got in | `origin` | Place in line |
|---|---|---|
| The owner picked it | `manual` | Front, oldest pick first |
| Auto-queued by match score | `match` | After every manual pick, highest score first |

- The next application is chosen at the moment the previous one ends, so a manual pick made during a run goes next.
- Auto-queueing (`python -m elastic_match.apply autoqueue`) takes posts that passed the hard filter, have an LLM score for the current brand at or above `min_score`, and have no application yet. Rule-only scores never qualify.
- Auto-queueing only fills what's left of the daily limit, so the queue doesn't fill up with stale posts. Manual picks count toward the daily limit but aren't held back by the employer limit.
- Picking a post that was already auto-queued moves it to the front.
- Each queued post gets its tailored resume before it's filled, whichever way it came in.

```toml
[autoapply]
enabled = false          # fill and submit queued applications in the channels below
channels = []            # e.g. ["greenhouse", "ashby"]; listing one is the owner's standing permission
autoqueue = false        # also queue posts by match score; off = manual picks only
min_score = 70           # LLM fit score needed to auto-queue
daily_limit = 10
per_employer = 2         # open auto-queued applications per employer
```

**Never applies twice:** the row is marked `submitting` before the click. If no confirmation appears, it becomes `unconfirmed` and is never retried automatically.

## 4. Data changes

- `applications.status` gains `ready`, `parked` (with `parked_reason`), `submitting`, `unconfirmed`, `closed`; `apply.state` and the funnel report follow.
- New `application_answers`: application, question, answer, where it came from (brand, bank, matcher, written, neutral, owner, blank, missing). This also feeds MVP 5.
- `applications` gains `origin` (`manual` / `match`) and `match_score`, the score it was queued on.

## 5. Build order

| Step | Delivers | Checked by | Jira |
|---|---|---|---|
| 0 | Matching: scores are refreshed when the brand changes (§7) | Tests; only posts with an out-of-date score are re-read | new task |
| 1 | A + B + C for Greenhouse and Ashby | Saved copies of the 25 real forms: how many resolve with no owner input | ELM-60 |
| 2 | D, written answers | Generated for the 9 forms that need them; length and option limits checked in code | new task |
| 3 | E in `fill` mode | Local copies of form pages, then one live form per system, filled and not submitted | ELM-60 |
| 4 | F + G, shared queue and auto-queueing, bot-check handling | Queue-order tests; local fake form: confirmation, timeout, crash after click, challenge; one bad form never stops the run | ELM-62, ELM-63 |
| 5 | First real run, once the owner switches on Greenhouse and Ashby | Confirmation page or email | ELM-55 |
| 6 | Lever | Saved forms (only 5 scored posts, none ≥ 50) | ELM-60 |
| 7 | Workday | Its own probe first: accounts, pages, sign-in | ELM-61 |

Steps 0 to 4 submit nothing.

## 6. Settled defaults and the one-time setup

Defaults, all in `config/settings.toml`, so the owner can change them without a discussion:

- Bot checks: wait, retry once, then notify the owner without holding up the rest (ELM-63).
- Browser: plain Chromium for applying, as ELM-55 and ELM-61 specify. Fetching keeps its own `delegate_user_browser_authority` setting; applying gets a separate one, off by default.
- Auto-apply and auto-queueing are both off until the owner turns them on.
- Demographic questions: decline to answer.

One-time setup from the owner:

1. **Standing answers:** legal name, mailing address, work authorization and sponsorship (Canada, US), pronouns, "how did you hear", notice period, pay expectation, relocation and travel. Step 1 generates this as one fill-in file from the real forms.
2. **Switches:** `enabled`, `channels` and `autoqueue` in `[autoapply]`, set once before step 5.

Turning `autoqueue` on replaces the rule "queue only the posts the owner picks" in the coordinator skill; that and the channel switch get a decision entry when built.

## 7. Is matching ready to feed it?

It works: tags, the hard filter, the rule score and the LLM read have scored all 193 unique posts, and `rank top` gives the ordered shortlist. Gaps before it may queue on its own:

1. **No re-scoring.** `rank pull` only returns posts that have never been read, so a brand change leaves old scores in place. Step 0 fixes this.
2. **No auto-queueing.** Built in step 4.
3. **Needs a Claude session.** The LLM read runs in `post-ranker` subagents, so posts fetched headless wait for the next session.
4. **Accuracy unmeasured.** The owner's 30-post check (spec M4) hasn't been done. It sets `min_score`, and doesn't hold up building.

## 8. Silos

One branch and one git worktree per silo, as in the 2026-12-13 source work. Each silo edits only the files it owns, so merges don't collide. The base comes first and the join comes last, both in the main session.

```
base --+-- A matching --------+
       +-- B queue -----------+-- join -- fill check on live forms
       +-- C forms + answers -+
       +-- D filler ----------+
```

| Silo | Builds | Owns | Done when |
|---|---|---|---|
| **Base** (main session) | Everything two silos would both need to touch: new columns and tables, the shared types below, the `[autoapply]` settings, the `Session` parameter, saved copies of the 25 real forms | `db.py`, `config/settings.toml`, `sources/_browser.py`, `forms/__init__.py`, `tests/fixtures/forms/` | Existing tests pass |
| **A. Matching** (`silo/rescore`) | Re-reads posts whose score is from an older brand; keeps the old score until the new one lands | `rank.py`, `post-ranker.md`, `test_matching.py` | Changing the brand makes exactly the out-of-date posts pullable |
| **B. Queue** (`silo/queue`) | New statuses, manual picks first, `autoqueue`, limits, funnel report | `apply.py`, `status.py`, `test_apply.py`, `test_funnel.py` | Order, limit and mid-run pick tests pass; both switches off means no change from today |
| **C. Forms and answers** (`silo/answers`) | Greenhouse and Ashby form readers, answer bank, matching rules, `form-matcher` and `answer-writer` agents, the fill-in file for the owner | `forms/greenhouse.py`, `forms/ashby.py`, `answers.py`, `.claude/agents/form-matcher.md`, `.claude/agents/answer-writer.md`, their tests | All 25 saved forms resolve or list exactly what's missing |
| **D. Filler** (`silo/filler`) | Fills one application in the browser, reads it back, submits, recognizes confirmation and bot checks | `submit.py`, `test_submit.py`, local test pages | Local pages cover filled, confirmed, unconfirmed, crash after click and bot check |
| **Join** (main session) | The unattended run and its digest, resume tailoring for queued posts, coordinator skill, decisions and spec | `autoapply.py`, `coordinator/SKILL.md`, `docs/` | One live form per system filled and **not** submitted |

**What crosses between silos** (fixed in the base, not changed by a silo):

| Shared piece | Written by | Read by |
|---|---|---|
| `Form(status, questions)`, `Question(id, label, type, options, required)` | C | D |
| `application_answers` rows: application, question ID, value, where it came from | C | D |
| `fit_scores.brand_version` = the current inventory version | A | B |
| `apply.next_application(conn)` and the status changes | B | Join |
| `submit.fill(...)` and `submit.submit(...)`, returning `filled`, `submitted`, `unconfirmed`, `bot_check`, `needs_code` or `failed` | D | Join |

- C is the largest and sets the pace. A is the smallest.
- No silo waits for another: D tests against hand-written answers, and B against made-up scores.
- No silo submits a real application, or uses the real database except to read it.
- A silo that needs a change outside its files reports it; the main session makes it.
- Lever and Workday stay out of this round (steps 6 and 7).
