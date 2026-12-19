---
name: presence
description: Keep the owner's public presence (GitHub profile README, LinkedIn, portfolio, resume) consistent with the brand source of truth. Generate review artifacts with `python -m elastic_match.presence`, check drift with `python -m elastic_match.drift`, show the owner the diff, and record approval and hand-application in the `brand_changes` audit table. Use when the owner asks to update or check their GitHub README, LinkedIn, portfolio or "public profile", after the brand changes, or before an application batch (the drift gate).
---

# Presence: brand sync and drift (spec 5.4, M7)

Public profiles are generated from or checked against `brand/brand.yaml`. **Every public change needs the owner's explicit approval, and the owner applies it by hand** (AGENTS.md non-negotiable). Code and this skill never push to the portfolio, edit a GitHub profile, post to LinkedIn or call any write API. Approval for one change isn't approval for the next.

## Before anything

- Run `python -m elastic_match.brand check`. Generators and drift read the **approved** `brand/brand.yaml`. If it's missing, say so and offer the `brand-builder` skill. `--file brand/brand.draft.yaml` works for a preview, but the result is a draft. Label it that way to the owner. Changes generated from a draft are recorded but can't be approved.
- Never show or repeat contact details (email, phone, address) in chat, even public ones. The tools print counts, IDs and short descriptions only.

## Review flow (one change at a time)

1. **Generate.** `python -m elastic_match.presence github-readme` or `python -m elastic_match.presence linkedin` (add `--all-skills` to list skills without evidence). It writes an artifact under `data/presence/<target>/` and records a `brand_changes` row with status `proposed`. `unchanged` means nothing new. `refused` means a private field reached the artifact: fix the brand, don't work around it. Warnings (for example a role with no end date) are brand gaps. Raise them with the owner.
2. **Show the owner the diff.** Read the `diff` column of the new row (`sqlite3`, or open the artifact and the previous one). Show the diff, or the full text for a first version. Point out anything you'd question.
3. **The owner approves.** Only after the owner says so in this session: `python -m elastic_match.presence approve --id N --by owner`. If they want changes, fix the brand (`brand-builder`) and regenerate. Don't hand-edit the artifact. To drop a change: `python -m elastic_match.presence reject --id N`.
4. **The owner applies it by hand.** Give them the artifact path. They paste the README into their `<user>/<user>` repo or the block into LinkedIn themselves.
5. **Mark it applied** once the owner confirms it's live: `python -m elastic_match.presence applied --id N`.

`python -m elastic_match.presence list [--status proposed] [--target github_readme]` shows the trail.

## Drift check (gate before an application batch)

`python -m elastic_match.drift [--file F] [--portfolio PATH|URL] [--github USER] [--resume PDF] [--offline]`

- It compares the brand with developerFolio's `src/portfolio.js` (local by default), the GitHub profile, repos and profile README (public REST API; the user comes from the brand's public `github` link), and optionally a resume PDF.
- Item kinds: `missing`, `stale`, `contradictory`, `foreign` (in the target, not in the brand: possible untrue claims, like template-author content) and `exposed` (shows a field the brand marks private). Hidden portfolio sections go to `info` and don't gate.
- Exit codes: 0 means clean. 1 means drift: summarise it to the owner and hold the batch until they decide. 2 means a target couldn't be checked (for example the GitHub rate limit). Tell the owner and let them decide.
- Fixing drift is a public change too. The brand side goes through `brand-builder`; the public side goes through the review flow above, or a portfolio patch the owner reviews and pushes.
- Reports are saved under `data/presence/drift/`.
