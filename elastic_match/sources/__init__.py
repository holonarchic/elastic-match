"""Fetchers, one module per source: elastic_match/sources/{source}.py.

Contract (called by elastic_match.fetch):

    ACCESS = "code"                      # or "browser"
    def fetch(profile, since: str | None, *, conn, run_id: str | None) -> dict:
        # narrow with profile.plan(source), run profile.include(title, location) on every post,
        # and write each kept post as soon as it's parsed (streaming, decision 16):
        #     new = elastic-match.db.upsert_post(conn, SOURCE, job_id, fields, run_id=run_id, profile=profile.name)
        # `since` is the last good fetch (None = full fetch); use it where the site can filter by date.
        # Commit as you go, and always before a network call: other processes write to the same
        # database, and an open write transaction blocks them for as long as the request takes.
        # Return ONLY counts:
        return {"fetched": n, "kept": k, "new": m, "needs_extraction": x,
                "dropped": {"role": a, "location": b}, "notes": "..."}

Per-posting work (decision 13): parse the list response if it already holds full postings;
otherwise loop over detail pages in code. When a detail page can't be parsed, call
elastic-match.db.save_raw_page (stores the trimmed text and sets stage needs_extraction) and count
it in needs_extraction; the coordinator sends those to posting-extractor subagents.
Every post is stored at stage `fetched` with the fields as the site gives them (pay text,
epoch dates, ONSITE/TELECOMMUTE, HTML descriptions are fine); `python -m elastic_match.normalize`
turns them into the common format (decision 20). Put structured hints that have no column in
`extra`: `locations` (list of location strings), `remote_countries` (where remote is allowed,
e.g. Wellfound remote_ok, JSON-LD applicantLocationRequirements), `comp_text` (free-text pay).
Convert relative ages ("4 days ago", age_days) to a date before storing posted_at.

Raise Blocked on 403/429/challenge pages (never retry harder) and SchemaChanged when the
site's data shape no longer matches the skill (that source needs a re-probe).
Fetchers must not know what kind of job is being searched for: every role word, place and
site parameter comes from the profile.
"""


class Blocked(Exception):
    """The site answered with 403/429 or a bot check. Stop; the owner decides what happens next."""


class SchemaChanged(Exception):
    """The response no longer has the shape the source skill describes. Re-probe the source."""
