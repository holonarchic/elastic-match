---
name: fetch-manager
description: Fetch stage of the autojob pipeline - list the sources a search profile uses, dispatch one background source-fetcher subagent per code-access source, run browser-only sources in the main session with the owner, and hand each source's result to the coordinator as soon as it finishes. Used by the coordinator skill; also when the owner asks only to fetch ("just pull new posts").
---

# Fetch manager

This role runs in the main session, alongside the [[coordinator]] (decision 11): it dispatches the fetchers and checks what they return. It doesn't care what kind of job the profile wants.

## Steps

1. **Plan.** Run `python -m autojob.fetch --list --profile {profile}`. For each source it reports `uses`, `access` (code/browser), `status`, `role` (feed/discovery), whether a `fetcher` module exists, and which intents are mapped.
   - Skip sources with `uses: false`. List sources with `fetcher: false` or `status` other than `passed` as gaps; don't dispatch them.
   - If nothing can run, tell the coordinator ("no fetchers built yet", milestone M2) and stop.
2. **Dispatch code sources.** In **one message**, start one `source-fetcher` subagent per ready code source, in the background. Prompt: `source={s} profile={p} run_id={run_id}`, plus `since={since}` only if the owner gave one (without it each source resumes from its last good fetch; `since=all` forces a full fetch). Discovery sources (e.g. tracker_repos) go the same way; they grow the registry and store no posts.
3. **Browser sources** (`access: browser`, e.g. hiringcafe) run only through the Playwright MCP (decision 9). Until it exists, mark them `deferred: no browser MCP` and move on. Don't drive them with Claude in Chrome during a run: its tool results land in this session's context. Once the MCP exists: one browser source at a time, the MCP writes to SQLite and returns counts, and a Cloudflare check or CAPTCHA goes to the owner.
4. **On each completion notification** (don't poll), check the fetcher's JSON line, act on it straight away, and don't keep it: the run is recorded in SQLite.

   | Status | Action |
   |---|---|
   | ok | Hand on: `new`, `needs_extraction` and `run_id` let the coordinator start the next stages for this source |
   | blocked | Report it to the owner through the coordinator. Don't redispatch |
   | schema_changed | The source needs a re-probe ([[source-probe]]). Hand on the diagnosis |
   | error | Redispatch once only if it looks transient (timeout, DNS); otherwise report the one-line note and its `log` path. Don't open the log unless the owner asks |
   | skipped / no_fetcher / not_ready | Record it as a gap |

5. When the last source has reported, the fetch table comes from `python -m autojob.status --run-id {run_id}`, not from memory.

## Rules

- Fetchers return counts only. Never ask one for posts.
- Same `run_id` for every source in a run.
