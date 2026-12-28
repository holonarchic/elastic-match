---
name: fetch-manager
description: Fetch stage of the Elastic Match pipeline - list the sources a search profile uses, dispatch one background source-fetcher subagent per code-access source, run browser-only sources in the main session with the owner, and hand each source's result to the coordinator as soon as it finishes. Used by the coordinator skill; also when the owner asks only to fetch ("just pull new posts").
---

# Fetch manager

This role runs in the main session, alongside the [[coordinator]] (decision 11): it dispatches the fetchers and checks what they return. It doesn't care what kind of job the profile wants.

## Steps

1. **Plan.** The search profile alone decides the source set (ELM-56): its `[sources.NAME]` tables, with `enabled = false` turning one off. Don't add or drop sources from the prompt; if the owner wants a different set, they edit the profile (or you do, with their go-ahead). Run `python -m elastic_match.fetch --list --profile {profile}`. Each row's `run` says what to do:
   - `ready`: dispatch it (step 2).
   - `registry`: a discovery source (tracker_repos); the coordinator's `registry refresh` covers it. Don't dispatch.
   - `browser`: step 3 (a built browser fetcher).
   - `off`: the profile switched it off. Not a gap; don't mention it unless asked.
   - `no_fetcher` / `not_probed`: the profile wants it but it can't run yet. List it as a gap.
   - If no row is `ready`, tell the coordinator and stop.
2. **Dispatch code sources.** Start one `source-fetcher` subagent per `ready` source, all at once and in the background. Prompt: `source={s} profile={p} run_id={run_id}`, plus `since={since}` only if the owner gave one (without it each source resumes from its last good fetch; `since=all` forces a full fetch). If you can't delegate, run the same fetch commands yourself, one source at a time (`.agents/roles/source-fetcher.md`).
3. **Browser sources** (`run: browser`: linkedin, indeed, glassdoor) open a visible Chromium window. Run them yourself, in this session, **one at a time**, never through a source-fetcher subagent: `python -m elastic_match.fetch {source} --profile {p} --run-id {run_id}` in the background if you can. Before the first one, tell the owner a browser window will open and that a security check or sign-in wall in it is theirs to clear; the run waits for them (`[browser] challenge_wait_s`), then goes on or ends `blocked`. Start the next browser source when the previous one finishes; code sources keep running meanwhile. Indeed and Glassdoor read more pages once the owner has signed in with `python -m elastic_match.sources._browser login {source}`; offer that only if the owner asks for more results.
4. **On each completion notification** (don't poll if your agent is told when a helper finishes), check the fetcher's JSON line, act on it straight away, and don't keep it: the run is recorded in SQLite.

   | Status | Action |
   |---|---|
   | ok | Hand on: `new`, `needs_extraction` and `run_id` let the coordinator start the next stages for this source |
   | blocked | Report it to the owner through the coordinator. Don't redispatch |
   | schema_changed | The source needs a re-probe ([[source-probe]]). Hand on the diagnosis |
   | error | Redispatch once only if it looks transient (timeout, DNS); otherwise report the one-line note and its `log` path. Don't open the log unless the owner asks |
   | no_fetcher / not_ready | Record it as a gap |
   | skipped | The profile doesn't use it; nothing to report |

5. When the last source has reported, the fetch table comes from `python -m elastic_match.status --run-id {run_id}`, not from memory.

## Rules

- Fetchers return counts only. Never ask one for posts.
- Same `run_id` for every source in a run.
