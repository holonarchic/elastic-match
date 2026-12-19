---
name: resume-import
description: Import a hand-written resume (PDF, DOCX, Markdown or text) into the owner's brand - fill in a new brand/brand.yaml, or add what's missing to an existing one - keeping every bullet verbatim, then have the owner review the diff and approve. Use when the owner says "import my resume", hands over a resume file, drops a new resume into references/, or wants a brand built from a resume. Works with any agent that can run shell commands and read and write files.
---

# Resume import (decision 31)

Resumes are assembled verbatim from `brand/brand.yaml` (decision 31), so the brand must hold the owner's own wording. This skill turns a resume the owner wrote by hand into brand entries **without rewriting anything**. Code does the deterministic parts: text extraction, validation, the ID diff and promotion. You do the mapping. Nothing reaches `brand.yaml` until the owner approves.

**Model-agnostic:** every step is a shell command or a file read or write. You don't need subagents, vision, PDF reading or any vendor-specific tool. Read the extracted text even if your model can open PDFs, so that every model works from the same input. Run commands from the repo root with `python` (not `python -I`).

## Steps

1. **Place the file.** A resume is raw PII (decision 3). If it isn't already in `references/`, copy it there and keep its name. Never put it anywhere committed or public.

2. **Check the starting point.** `python -m elastic_match.brand check`
   - `status: ok`: an existing brand, so this is a **fill-in import** (step 5 rules).
   - Missing file: a **new brand**.
   - If `brand/brand.draft.yaml` already exists, someone's review is in progress. Build on that draft instead of starting from brand.yaml, and say so in the review.

3. **Extract the text.** `python -m elastic_match.brand extract "references/<file>"`
   It returns `{"status", "text": "brand/import/<name>.txt", "chars"}`. Read that text file.
   - `little_text`: the file has no text layer (a scan or an image). Ask the owner for a text, DOCX or Markdown export. Don't transcribe from guesses.
   - `unsupported`: ask for PDF, DOCX, Markdown or text.

4. **Map the text to the brand schema.** The schema is the `Brand` model in [elastic_match/brand.py](../../../elastic_match/brand.py); [tests/fixtures/brand_sample.yaml](../../../tests/fixtures/brand_sample.yaml) is a fictional example. Write the result to `brand/brand.draft.yaml`. For an existing brand, start the draft as a copy of `brand/brand.yaml`.

   | Resume part | Brand field | Rules |
   |---|---|---|
   | Name | `identity.name` | As written. |
   | Phone, email, city, links | `identity.private` (new brand) | New contact details go under `private`. They move to `public` only when the owner says so (spec Q3). For an existing brand, leave `identity` alone and list any difference as a question. |
   | Each job | `roles[]`: `employer`, `title`, `location`, `start`, `end`, `current` | Dates as `YYYY-MM` (or `YYYY` when the month isn't given). "Present" means `current: true` and no `end`. A promotion is two roles at one employer. Order newest first. |
   | Job bullets | `roles[].bullets[].text` | **Verbatim** (see the hard rules). |
   | A job's "Stack", "Topics" or "Tech" line | bullet `skills` and `skills[].evidence` | Not a bullet. It tags skills (below). |
   | Projects | `projects[]`: `name`, `url`, `start`, `end`, `public`, `bullets` | Same rules as roles. `public: false` for employer-internal work. |
   | Skills section | `skills[]`: `name`, `category` | Categories: `language`, `framework`, `tool`, `platform`, `domain`, `practice`. Keep the name as written ("Pytorch" stays "Pytorch"). |
   | Education | `education[]`: `institution`, `degree`, `field`, `location`, `start`, `end` | Honours, GPA and awards listed under a degree go in that entry's `notes` (verbatim bullets). |
   | Certifications | `certifications[]`: `name`, `issuer`, `date` | |
   | Awards and hackathons not tied to a degree | `achievements[]`: `text`, `date` | Verbatim. |
   | Interests | `interests[]`: `name` | |
   | Summary or objective | not imported | Resumes have no summary section (decision 31). For a new brand with no `identity.headline`, you may set it to the resume's own headline line, if it has one. |

   **IDs:** short and stable, never renumbered. Use `role-<employer-slug>` (add `-2` and so on for a second role at the same employer), `<role-id>.b1`, `.b2` and so on, `proj-<slug>`, `edu-<degree-slug>` (`edu-bsc`), `<edu-id>.n1`, a skill's name as a slug (`kotlin`, `nodejs`), `cert-<slug>`, `ach-<slug>` and `int-<slug>`. New bullets on an existing role continue after its highest number.

   **Skill tags:** a bullet's `skills` lists only the skills its own text names ("using Next.js and Strapi" gives `[nextjs, strapi]`). These tags drive each resume's "Topics:" line, so never tag a bullet from inference. **Bold:** when the source resume bolds phrases inside a bullet, copy them verbatim into the bullet's `bold` list (each must appear in its `text`); resumes print them bold. A job's stack, topics or tech line feeds `skills[].evidence` (the roles or projects that show each skill), not bullet tags. Every skill a bullet tags must exist in `skills[]`.

5. **Fill-in rules for an existing brand.** A resume is a subset of the brand, so an import only adds.
   - **Never remove or rename** anything already in the brand, and never renumber an ID. Stored resume variants cite them.
   - **Match before adding.** A role matches when the employer and title are the same, ignoring case and punctuation. A skill matches when its name is the same, ignoring case. An education entry matches when the institution and degree are the same. A match keeps its existing ID.
   - **Bullets:** if a resume bullet states the same facts as an existing bullet, even in other words, skip it and list it as "already in the brand as <id>". If it adds something (a new number, tool, scope or outcome), add it as a new bullet, verbatim. Don't edit an existing bullet's text.
   - **Conflicts** (different dates, title, location or contact details): keep the brand's value and list the conflict as a question showing both values. The owner decides.
   - Add a new skill's role IDs to its `evidence`, and add newly evidenced roles to an existing skill's `evidence`.

6. **Validate.** `python -m elastic_match.brand check --file brand/brand.draft.yaml`. Fix every error it reports, then run it again.

7. **Diff.** `python -m elastic_match.brand diff`
   It returns `added`, `changed` (ID → changed fields), `removed`, `removed_in_use` and `unconfirmed`.
   - For a fill-in import, `removed` must be empty and `changed` should hold only `evidence` or `skills` tag updates. Anything else means you broke a rule in step 5: fix the draft.
   - `unconfirmed` must be empty. An import never generates numbers (that's decision 28's infill flow, not this one).

8. **Owner review.** Report briefly, without pasting the file:
   - counts, then the added IDs grouped by kind (roles, bullets, skills, education, other);
   - questions: conflicts (both values), lines you couldn't place (quote them), dates you left null, and any skill whose category you weren't sure of;
   - skipped duplicates ("already in the brand as <id>"), so the owner can check them.
   The owner may edit `brand/brand.draft.yaml` directly. Run `check` and `diff` again after any edit.

9. **Promote only on explicit approval** ("approved", "promote it"): `python -m elastic_match.brand approve`. It archives the old brand to `brand/history/`, moves the draft into place and regenerates `brand/inventory.md`. Resume variants and fit scores pick up the new brand version automatically.

## Hard rules

- **Verbatim text.** Bullet, note and achievement text is the owner's wording exactly as written. The only fixes allowed are extraction artifacts: drop bullet glyphs (▪, •, –), rejoin a line or word broken by the layout ("develop-\nment" becomes "development"), and collapse runs of spaces. Never reword, shorten, merge, split, fix grammar, add or round a number, or expand an abbreviation. If a bullet is too long or awkward, it goes in as it is, and you can mention it in the review.
- **Never invent.** Leave a missing date, location or field null and ask. Never guess an employer, title, date, credential or metric.
- **Never edit `brand/brand.yaml` directly.** Always go through the draft, then `approve`.
- **PII stays local.** `references/`, `brand/` and `brand/import/` are git-ignored. Never commit them, paste them into public places, or send them to another service or agent.
