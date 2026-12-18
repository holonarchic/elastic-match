---
name: brand-builder
description: Draft or update the owner's brand source of truth (brand/brand.yaml) from the raw material in references/ and facts the owner states in the session, then have the owner review it and promote it with `python -m elastic_match.brand approve`. Use when the owner adds or changes career facts (a new role, project, skill, date fix), drops a new resume or notes into references/, or asks to build, refresh or check the brand, the inventory or "my profile".
---

# Brand builder (spec 5.4, decision 23)

`brand/brand.yaml` is the one source of truth for career facts. Resumes, cover letters, the portfolio and fit scoring all come from it (through `brand/inventory.md`, decision 15). This skill replaces careerindex's resume PDF importer. The difference: the main session reads the material, and **nothing reaches brand.yaml until the owner approves it**.

## Steps

> **A resume file to bring in?** Use the `resume-import` skill: it extracts the text, maps it verbatim (decision 31) and adds to the brand without overwriting it. This skill covers everything else.

1. **Read the inputs.** Run `python -m elastic_match.brand check` to see whether a brand already exists. If one does, read `brand/brand.yaml`. Then read what's in `references/` (resume PDFs, notes, `README.md`) and anything the owner says in the session. `references/` is raw PII: read it here only, never copy it anywhere public, and never pass it to a subagent.
2. **Write the draft** to `brand/brand.draft.yaml`, starting from the current brand.yaml if there is one. The format is the `Brand` model in [elastic_match/brand.py](../../../elastic_match/brand.py); [tests/fixtures/brand_sample.yaml](../../../tests/fixtures/brand_sample.yaml) shows a fictional example.
   - Give every role, project, skill, education entry, achievement and bullet a short stable ID (`role-bank`, `role-bank.b1`). Never renumber existing IDs: applications cite them.
   - Bullets are real things the owner did, in their own words where possible. Numbers only when the source states them. When the owner asks you to fill an ambiguous bullet with a metric (decision 28), add the number and list it under the bullet's `unconfirmed: ["60%"]`; `approve` refuses the draft until the owner confirms them with `python -m elastic_match.brand confirm`. Never remove an `unconfirmed` entry yourself.
   - `skills[].evidence` points at the roles and projects where the skill was used. A skill with no evidence is allowed but weak; ask the owner.
   - Contact details go under `identity.private` unless the owner has said they may be public (spec Q3).
   - **Truthfulness:** when the material conflicts (e.g. the resume and the owner disagree on dates) or a fact is missing (a role's end date, the MS dates), leave it out or null and list it as a question. Never guess a date, title, employer or metric.
3. **Validate:** `python -m elastic_match.brand check --file brand/brand.draft.yaml`. Fix every error it reports.
4. **Owner review.** Show the owner a short summary: what was added, changed and removed (by ID), plus the open questions. Don't paste the whole file unless asked. The owner may edit the draft directly.
5. **Promote only on explicit approval** ("approved", "looks good, promote it"): `python -m elastic_match.brand approve`. This keeps the old brand.yaml in `brand/history/` and regenerates `brand/inventory.md`. Fit scores and resume variants are versioned against the brand, so later work picks up the change automatically.

## Hard rules

- Never edit `brand/brand.yaml` directly; always go through the draft and `approve`.
- Never invent experience, credentials, employers or dates (CLAUDE.md non-negotiable).
- `brand/` YAML and the inventory are git-ignored PII. Never commit or publish them.
