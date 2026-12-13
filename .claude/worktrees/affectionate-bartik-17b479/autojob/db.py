"""SQLite store (decisions 2, 13, 16). Everything the pipeline knows between runs lives here.

Stages: fetched -> (needs_extraction ->) normalized -> deduped -> tagged -> scored -> queued,
terminal: dropped, duplicate. Stage workers write as they go (streaming), so a report or a
resume is always a query, never something a session has to remember.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import tomllib
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
DB_PATH = DATA / "autojob.db"
LOGS = DATA / "logs"

STAGES = ("fetched", "needs_extraction", "normalized", "deduped", "tagged", "scored", "queued")
TERMINAL = ("dropped", "duplicate")
KEEP_STAGES = ("queued",)  # experiment records: never pruned

SCHEMA = """
CREATE TABLE IF NOT EXISTS posts (
    id TEXT PRIMARY KEY,               -- sha1(source:source_job_id)[:16]
    source TEXT NOT NULL,
    source_job_id TEXT NOT NULL,
    profile TEXT,
    run_id TEXT,                       -- run that first saw it
    last_run_id TEXT,                  -- run that last saw it
    stage TEXT NOT NULL DEFAULT 'fetched',
    company TEXT, title TEXT, location_raw TEXT, scope TEXT, intents TEXT,
    workplace TEXT, remote_scope TEXT,   -- remote_scope: json list (autojob.normalize)
    city TEXT, region TEXT, country TEXT, locations TEXT,   -- locations: json list of {city, region, country}
    hard_pass INTEGER, hard_reason TEXT,   -- matching's code hard filter (decision 20): 1/0, why it failed
    rule_score REAL, rank_score REAL,      -- rule score from the profile; rank = LLM score when there is one, else rule
    url TEXT, apply_url TEXT, ats TEXT, board_key TEXT,
    comp_min REAL, comp_max REAL, currency TEXT, comp_period TEXT,
    posted_at TEXT, description_text TEXT, content_hash TEXT,
    extra TEXT,                        -- json: source-specific fields
    first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS posts_stage ON posts(stage, source);
CREATE INDEX IF NOT EXISTS posts_run ON posts(run_id);

CREATE TABLE IF NOT EXISTS raw_pages (
    post_id TEXT PRIMARY KEY REFERENCES posts(id) ON DELETE CASCADE,
    url TEXT, fetched_at TEXT NOT NULL, trimmed_text TEXT, extracted_at TEXT
);

CREATE TABLE IF NOT EXISTS dup_links (
    post_id TEXT PRIMARY KEY REFERENCES posts(id) ON DELETE CASCADE,
    canonical_id TEXT NOT NULL, reason TEXT NOT NULL, linked_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS fetch_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT, source TEXT NOT NULL, profile TEXT, at TEXT NOT NULL, status TEXT NOT NULL,
    since TEXT, fetched INTEGER, kept INTEGER, new INTEGER, gone INTEGER, needs_extraction INTEGER,
    dropped_role INTEGER, dropped_location INTEGER, duration_s REAL, notes TEXT, log TEXT
);
CREATE INDEX IF NOT EXISTS fetch_runs_src ON fetch_runs(source, profile, status, at);

CREATE TABLE IF NOT EXISTS boards (       -- the company -> ATS board registry (autojob.registry, decision 21)
    id TEXT PRIMARY KEY,                   -- "{ats}:{board_key}"
    ats TEXT NOT NULL, board_key TEXT NOT NULL, company TEXT,
    locations TEXT,                        -- json: location strings this company has posted (discovery sample)
    discovered_from TEXT,                  -- json list of discovery sources ("manual" for hand-added)
    pinned INTEGER NOT NULL DEFAULT 0,     -- 1 = always polled
    status TEXT NOT NULL DEFAULT 'active', -- active | empty | missing
    hits TEXT,                             -- json {profile: posts kept on the last poll}
    fail_count INTEGER NOT NULL DEFAULT 0, last_total INTEGER,
    added_at TEXT NOT NULL, last_checked_at TEXT, last_ok_at TEXT
);

CREATE TABLE IF NOT EXISTS post_tags (    -- decision 8: tags, never filters at fetch
    post_id TEXT NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
    kind TEXT NOT NULL, value TEXT NOT NULL, method TEXT NOT NULL, confidence REAL,
    PRIMARY KEY (post_id, kind, value)
);

CREATE TABLE IF NOT EXISTS fit_scores (   -- LLM ranking reads (autojob.rank save), versioned against the brand
    post_id TEXT NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
    profile TEXT NOT NULL, brand_version TEXT NOT NULL, score REAL NOT NULL,
    must_haves_met TEXT, must_haves_missing TEXT, seniority_gap TEXT, explanation TEXT,
    model TEXT, scored_at TEXT NOT NULL,
    PRIMARY KEY (post_id, profile, brand_version)
);

CREATE TABLE IF NOT EXISTS stage_runs (   -- one row per stage batch: the streaming run record
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT, source TEXT, stage TEXT NOT NULL, at TEXT NOT NULL,
    n_in INTEGER, n_out INTEGER, n_failed INTEGER, notes TEXT
);

-- Apply side (decision 23). Append-only audit records: nothing here is pruned.
CREATE TABLE IF NOT EXISTS variants (     -- every generated document, rebuildable from `data` (autojob.resume)
    id TEXT PRIMARY KEY,                   -- sha1(kind + data)[:16]
    kind TEXT NOT NULL,                    -- resume | cover
    post_id TEXT,                          -- the post it was tailored for; NULL = base variant
    brand_version TEXT NOT NULL, template TEXT, schema_version INTEGER NOT NULL,
    data TEXT NOT NULL,                    -- json snapshot: the validated, brand-resolved content
    file_path TEXT, pdf_path TEXT, model TEXT, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS hypotheses (   -- the hypothesis log (experiments, M6)
    id TEXT PRIMARY KEY, thesis TEXT NOT NULL, metric TEXT, arms TEXT, start TEXT, "end" TEXT,
    status TEXT NOT NULL DEFAULT 'draft', result TEXT, decision TEXT
);
CREATE TABLE IF NOT EXISTS applications ( -- the core experiment record (autojob.apply)
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id TEXT NOT NULL REFERENCES posts(id),
    resume_variant_id TEXT REFERENCES variants(id), cover_variant_id TEXT REFERENCES variants(id),
    hypothesis_id TEXT REFERENCES hypotheses(id), arm TEXT,
    channel TEXT,                          -- where it is submitted: the ATS or site, e.g. greenhouse
    status TEXT NOT NULL DEFAULT 'queued', -- queued | submitted | failed | withdrawn
    queued_at TEXT NOT NULL, submitted_at TEXT, first_response_at TEXT, note TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS applications_post ON applications(post_id);
CREATE TABLE IF NOT EXISTS outcomes (     -- funnel events after submission
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id INTEGER NOT NULL REFERENCES applications(id),
    stage TEXT NOT NULL,                   -- viewed | rejected | callback | screen | interview | offer | silence
    at TEXT NOT NULL, source TEXT NOT NULL DEFAULT 'manual', note TEXT
);
CREATE INDEX IF NOT EXISTS outcomes_app ON outcomes(application_id, at);

-- Presence side (M7). Append-only audit of every public brand change: proposed -> approved -> applied.
CREATE TABLE IF NOT EXISTS brand_changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    target TEXT NOT NULL,                  -- portfolio | github_readme | linkedin | resume
    brand_version TEXT,                    -- the brand.yaml version the change was generated from
    diff TEXT NOT NULL,                    -- unified diff (or full text for a first version)
    artifact_path TEXT,                    -- the generated file under data/presence/
    status TEXT NOT NULL DEFAULT 'proposed', -- proposed | approved | applied | rejected
    proposed_at TEXT NOT NULL, approved_by TEXT, approved_at TEXT, applied_at TEXT, note TEXT
);

-- Careers-page watcher (autojob/sources/careers.py, M3). BEGIN careers block.
-- One row per `boards` row with ats = 'careers' (board_key = normalized URL); the registry keeps
-- pinning and health, this side table keeps what the watcher needs between polls.
CREATE TABLE IF NOT EXISTS careers_pages (
    board_id TEXT PRIMARY KEY REFERENCES boards(id) ON DELETE CASCADE,
    url TEXT NOT NULL,                     -- the full URL to fetch (scheme, path, query as added)
    page_hash TEXT,                        -- hash of the page's job signals (JSON-LD, ATS boards, job links)
    links TEXT,                            -- json: job keys (canonical job URLs) seen on the last poll
    method TEXT,                           -- jsonld | embed | links | none: how the last changed poll found jobs
    embeds TEXT,                           -- json: ATS boards ("ats:key") found on the page, routed to the registry
    etag TEXT, last_modified TEXT,         -- conditional-GET validators from the last full response
    checked_at TEXT, changed_at TEXT,
    blocked_at TEXT, blocked_reason TEXT   -- set on 403/429/challenge; skipped until the owner re-adds the page
);
-- END careers block.
-- DeepSeek content infills (autojob/infill.py, decision 28). One row per call; text lives in data/infill/.
CREATE TABLE IF NOT EXISTS infills (
    id TEXT PRIMARY KEY,
    at TEXT NOT NULL,
    model TEXT,
    status TEXT NOT NULL,                  -- ok | error
    prompt_path TEXT, context_path TEXT, out_path TEXT,
    prompt_chars INTEGER, context_chars INTEGER, out_chars INTEGER,
    tokens_in INTEGER, tokens_out INTEGER,
    error TEXT
);
"""

POST_FIELDS = ("company", "title", "location_raw", "scope", "intents", "workplace", "remote_scope", "city", "region",
               "country", "locations", "url",
               "apply_url", "ats", "board_key", "comp_min", "comp_max", "currency", "comp_period", "posted_at",
               "description_text", "content_hash", "extra")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def settings() -> dict:
    with open(ROOT / "config" / "settings.toml", "rb") as f:
        return tomllib.load(f)


def connect(path: Path | str | None = None) -> sqlite3.Connection:
    path = Path(path) if path else DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)   # several source fetchers write at once
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


# Columns added after the first schema: added in place so an existing data/autojob.db keeps working.
_ADDED = {"posts": ("city TEXT", "region TEXT", "country TEXT", "locations TEXT", "hard_pass INTEGER", "hard_reason TEXT",
                   "rule_score REAL", "rank_score REAL"),
          "fetch_runs": ("gone INTEGER",)}


def _migrate(conn) -> None:
    for table, cols in _ADDED.items():
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        for col in cols:
            if col.split()[0] not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col}")


def post_id(source: str, source_job_id: str) -> str:
    return hashlib.sha1(f"{source}:{source_job_id}".encode()).hexdigest()[:16]


def content_hash(text: str | None) -> str | None:
    if not text:
        return None
    return hashlib.sha1(" ".join(text.lower().split()).encode()).hexdigest()[:16]


def _val(k, v):
    return json.dumps(v, ensure_ascii=False) if k in ("intents", "extra", "locations", "remote_scope") and not isinstance(v, (str, type(None))) else v


def upsert_post(conn, source: str, source_job_id: str, fields: dict, *, run_id: str | None, profile: str | None,
                stage: str = "fetched") -> bool:
    """Store a kept post as soon as it's seen. Returns True if it's new.

    A post seen again only gets last_seen_at/last_run_id refreshed (and empty fields filled);
    its stage is never reset, so work done on it is kept.
    """
    pid, t = post_id(source, str(source_job_id)), now()
    fields = {k: _val(k, v) for k, v in fields.items() if k in POST_FIELDS}
    if "content_hash" not in fields and fields.get("description_text"):
        fields["content_hash"] = content_hash(fields["description_text"])
    if conn.execute("SELECT 1 FROM posts WHERE id = ?", (pid,)).fetchone():
        sets = ", ".join(f"{k} = COALESCE({k}, ?)" for k in fields)
        conn.execute(f"UPDATE posts SET last_seen_at = ?, last_run_id = ?, updated_at = ?{', ' + sets if sets else ''} "
                     "WHERE id = ?", (t, run_id, t, *fields.values(), pid))
        return False
    cols = {"id": pid, "source": source, "source_job_id": str(source_job_id), "profile": profile, "run_id": run_id,
            "last_run_id": run_id, "stage": stage, "first_seen_at": t, "last_seen_at": t, "updated_at": t, **fields}
    conn.execute(f"INSERT INTO posts ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", tuple(cols.values()))
    return True


def save_raw_page(conn, pid: str, url: str | None, trimmed_text: str) -> None:
    """Keep detail text code couldn't parse, and queue the post for posting-extractor."""
    conn.execute("INSERT OR REPLACE INTO raw_pages (post_id, url, fetched_at, trimmed_text) VALUES (?, ?, ?, ?)",
                 (pid, url, now(), trimmed_text))
    conn.execute("UPDATE posts SET stage = 'needs_extraction', updated_at = ? WHERE id = ?", (now(), pid))


def record_fetch_run(conn, out: dict) -> None:
    dropped = out.get("dropped") or {}
    conn.execute(
        "INSERT INTO fetch_runs (run_id, source, profile, at, status, since, fetched, kept, new, gone, needs_extraction,"
        " dropped_role, dropped_location, duration_s, notes, log) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (out.get("run_id"), out["source"], out.get("profile"), out["at"], out["status"], out.get("since"),
         out.get("fetched"), out.get("kept"), out.get("new"), out.get("gone"), out.get("needs_extraction"), dropped.get("role"),
         dropped.get("location"), out.get("duration_s"), out.get("notes"), out.get("log")))


def record_stage(conn, *, run_id, source, stage, n_in, n_out, n_failed=0, notes=None) -> None:
    conn.execute("INSERT INTO stage_runs (run_id, source, stage, at, n_in, n_out, n_failed, notes) "
                 "VALUES (?,?,?,?,?,?,?,?)", (run_id, source, stage, now(), n_in, n_out, n_failed, notes))


def last_good_fetch(conn, source: str, profile: str | None) -> str | None:
    """When this source last fetched successfully for this profile: the default `since` (decision 16)."""
    row = conn.execute("SELECT MAX(at) FROM fetch_runs WHERE source = ? AND status = 'ok' AND profile IS ?",
                       (source, profile)).fetchone()
    return row[0] if row else None


def write_log(run_id: str | None, source: str, text: str) -> str:
    """Write a traceback or long error to data/logs and return its path (decision 19)."""
    LOGS.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    path = LOGS / f"{run_id or stamp}-{source}.log"
    with open(path, "a", encoding="utf-8") as f:
        f.write(f"--- {now()}\n{text}\n")
    try:
        return path.relative_to(ROOT).as_posix()
    except ValueError:
        return path.as_posix()
