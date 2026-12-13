"""elastic_match.normalize: the common post format, and its hand-off to dedupe (decision 20).

Inputs mirror the shapes seen in the source probes (spikes/results/*.json): Greenhouse/Lever/
Ashby location strings, Wellfound remote flags and pay text, Built In JSON-LD fields.
"""
import json
import sqlite3

import pytest

from elastic_match import db, dedupe
from elastic_match.normalize import (clean_text, clean_url, norm_currency, norm_period, norm_posted_at, norm_workplace,
                               normalize, normalize_post, parse_comp, parse_locations)


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "LOGS", tmp_path / "logs")
    c = db.connect(tmp_path / "t.db")
    yield c
    c.close()


def L(city=None, region=None, country=None):
    return {"city": city, "region": region, "country": country}


# --- locations ------------------------------------------------------------------------------

@pytest.mark.parametrize("raw, locations", [
    ("Vancouver, BC", [L("Vancouver", "BC", "CA")]),
    ("Vancouver, British Columbia, Canada", [L("Vancouver", "BC", "CA")]),
    ("Toronto, Ontario, Canada, Vancouver, British Columbia, Canada",
     [L("Toronto", "ON", "CA"), L("Vancouver", "BC", "CA")]),
    ("Vancouver, BC San Diego, CA San Francisco, CA remote",
     [L("Vancouver", "BC", "CA"), L("San Diego", "CA", "US"), L("San Francisco", "CA", "US")]),
    ("Vancouver, WA", [L("Vancouver", "WA", "US")]),
    ("New York, NY", [L("New York", "NY", "US")]),
    ("Washington, DC", [L("Washington", "DC", "US")]),
    ("Seattle, WA, USA", [L("Seattle", "WA", "US")]),
    ("Sydney, NSW, Australia", [L("Sydney", "NSW", "AU")]),
    ("Mexico City, Mexico", [L("Mexico City", None, "MX")]),
    ("British Columbia, Canada", [L(None, "BC", "CA")]),
    ("Bosnia and Herzegovina", [L(None, None, "BA")]),
    ("CAN - Vancouver  remote", [L("Vancouver", None, "CA")]),
    ("Hybrid - London, UK", [L("London", None, "GB")]),
    ("British Columbia, Ontario, Alberta", [L(None, "BC", "CA"), L(None, "ON", "CA"), L(None, "AB", "CA")]),
    ("Boston, MA; Vancouver, British Columbia, Canada; Vancouver, Washington, United States",
     [L("Boston", "MA", "US"), L("Vancouver", "BC", "CA"), L("Vancouver", "WA", "US")]),
    ("Remote", []),
    ("Multiple Locations", []),
])
def test_parse_locations(raw, locations):
    assert parse_locations([raw])["locations"] == locations


@pytest.mark.parametrize("raw, remote, countries, areas", [
    ("Remote - US", True, {"US"}, set()),
    ("Remote (Canada)", True, {"CA"}, set()),
    ("Remote in Canada only", True, {"CA"}, set()),
    ("Remote (US or Canada)", True, {"US", "CA"}, set()),
    ("Canada/US  remote", True, {"US", "CA"}, set()),
    ("Remote (United States | Canada)", True, {"US", "CA"}, set()),   # Ashby
    ("Remote; North America", True, set(), {"north_america"}),
    ("Remote - Anywhere", True, set(), {"global"}),
    ("New York, NY or Remote", True, set(), set()),   # the remote option names no place
    ("Berlin, Germany | Remote - EU", True, set(), {"europe"}),
    ("Vancouver, BC", False, set(), set()),
])
def test_parse_remote_scope(raw, remote, countries, areas):
    p = parse_locations([raw])
    assert (p["remote"], p["remote_countries"], p["areas"]) == (remote, countries, areas)


# --- pay, dates, workplace, text, urls ------------------------------------------------------

@pytest.mark.parametrize("text, expected", [
    ("$75k – $150k CAD • 0.0% – 0.1%", (75000, 150000, "CAD", None)),
    ("$120k – $160k • 0.5% – 2.0%", (120000, 160000, None, None)),   # "$" alone names no currency
    ("No equity", (None, None, None, None)),
    ("CA$90,000 - CA$110,000 per year", (90000, 110000, "CAD", "year")),
    ("€50k", (50000, 50000, "EUR", None)),
    ("$45 - $60 /hr", (45, 60, None, "hour")),
    ("$50 an hour", (50, 50, None, "hour")),
    ("Up to $150,000 USD annually", (None, 150000, "USD", "year")),
    ("$75 - 150k", (75000, 150000, None, None)),
    ("₹3L – ₹4.2L • 0.5% – 1.0%", (300000, 420000, "INR", None)),   # lakh
])
def test_parse_comp(text, expected):
    c = parse_comp(text)
    assert (c["comp_min"], c["comp_max"], c["currency"], c["comp_period"]) == expected


def test_norm_scalars():
    assert [norm_workplace(x) for x in ("ONSITE", "on-site", "ONSITE_OR_REMOTE", "TELECOMMUTE", "Hybrid", "unknown")] \
        == ["onsite", "onsite", "remote", "remote", "hybrid", None]
    assert [norm_period(x) for x in ("YEAR", "annual", "HOUR", "per month", "bogus")] == ["year", "year", "hour", "month", None]
    assert [norm_currency(x) for x in ("cad", "C$", "$", "XYZ", None)] == ["CAD", "CAD", None, None, None]


def test_norm_posted_at():
    assert norm_posted_at(1700000000000) == "2023-11-14T22:13:20+00:00"          # Lever createdAt (ms)
    assert norm_posted_at("2026-11-20") == "2026-11-20"                         # date only stays a date
    assert norm_posted_at("2026-11-20T02:13:39Z") == "2026-11-20T02:13:39+00:00"
    assert norm_posted_at("2026-11-20T10:00:00-08:00") == "2026-11-20T18:00:00+00:00"
    assert norm_posted_at("3 days ago", "2026-11-21T00:00:00+00:00") == "2026-11-18"
    assert norm_posted_at(4.2) is None and norm_posted_at("sometime") is None


def test_clean_text_and_url():
    escaped = "&lt;p&gt;Build&amp;nbsp;apps&lt;/p&gt;&lt;ul&gt;&lt;li&gt;Kotlin&lt;/li&gt;&lt;li&gt;Java&lt;/li&gt;&lt;/ul&gt;"
    assert clean_text(escaped) == "Build apps\n\n- Kotlin\n- Java"   # Greenhouse sends HTML escaped once
    assert clean_text("<script>x()</script><p>A &amp; B</p>") == "A & B"
    assert clean_text("  plain   text  ") == "plain text"
    assert clean_url("https://Boards.greenhouse.io/x/jobs/1?gh_src=a&utm_source=li&id=3#apply") == \
        "https://boards.greenhouse.io/x/jobs/1?id=3"
    assert clean_url("//jobs.lever.co/x/1") == "https://jobs.lever.co/x/1"
    assert clean_url("mailto:jobs@x.com") is None and clean_url("not a url") is None


# --- the stage ------------------------------------------------------------------------------

def add(conn, source, jid, stage="fetched", **f):
    base = {"company": "Acme&nbsp;Inc.", "title": " Android  Developer ", "location_raw": "Vancouver, BC",
            "url": "https://boards.greenhouse.io/acme/jobs/1?gh_src=x"}
    db.upsert_post(conn, source, jid, base | f, run_id="r1", profile="p")
    pid = db.post_id(source, jid)
    conn.execute("UPDATE posts SET stage = ? WHERE id = ?", (stage, pid))
    return pid


def row(conn, pid):
    return conn.execute("SELECT * FROM posts WHERE id = ?", (pid,)).fetchone()


def test_normalize_moves_clean_posts_on(conn):
    pid = add(conn, "greenhouse", "1", workplace="ONSITE", posted_at=1700000000000,
              description_text="<p>Build apps</p>")
    out = normalize(conn, run_id="r1")
    assert out == {"stage": "normalize", "run_id": "r1", "source": None, "checked": 1, "normalized": 1,
                   "to_extraction": 0, "dropped": 0, "reasons": {}}
    r = row(conn, pid)
    assert (r["stage"], r["company"], r["title"], r["url"]) == (
        "normalized", "Acme Inc.", "Android Developer", "https://boards.greenhouse.io/acme/jobs/1")
    assert (r["city"], r["region"], r["country"], r["workplace"], r["remote_scope"]) == ("Vancouver", "BC", "CA", "onsite", None)
    assert json.loads(r["locations"]) == [L("Vancouver", "BC", "CA")]
    assert (r["posted_at"], r["description_text"], r["content_hash"]) == (
        "2023-11-14T22:13:20+00:00", "Build apps", db.content_hash("Build apps"))
    sr = conn.execute("SELECT stage, n_in, n_out, n_failed FROM stage_runs").fetchone()
    assert tuple(sr) == ("normalize", 1, 1, 0)


def test_normalize_unstated_fields_stay_null(conn):
    pid = add(conn, "s", "1")
    normalize(conn)
    r = row(conn, pid)
    assert all(r[k] is None for k in ("workplace", "remote_scope", "comp_min", "comp_max", "currency", "comp_period",
                                      "posted_at", "description_text"))


def test_normalize_wellfound_shape(conn):
    """Remote flag plus a remote-allowed country list and pay text, as the Wellfound probe returns them."""
    pid = add(conn, "wellfound", "2286632", location_raw="Seattle; Vancouver", workplace="ONSITE_OR_REMOTE",
              extra={"remote_countries": ["Canada", "United States"], "comp_text": "$192k – $240k CAD • No equity"})
    normalize(conn)
    r = row(conn, pid)
    assert (r["workplace"], r["remote_scope"]) == ("remote", '["CA", "US"]')
    assert (r["comp_min"], r["comp_max"], r["currency"], r["comp_period"]) == (192000, 240000, "CAD", None)
    assert json.loads(r["locations"]) == [L("Seattle"), L("Vancouver")]


def test_normalize_remote_scope_from_location_when_flag_only(conn):
    """Lever/Built In: a structured remote flag plus a country in the location field."""
    pid = add(conn, "builtin", "1", location_raw="Canada", workplace="TELECOMMUTE")
    normalize(conn)
    assert (row(conn, pid)["workplace"], row(conn, pid)["remote_scope"]) == ("remote", '["CA"]')


def test_normalize_remote_scope_from_listed_countries(conn):
    """Ashby: a remote segment naming no place, then the countries it's open to."""
    pid = add(conn, "greenhouse", "1", location_raw="x", workplace="Remote",
              extra={"locations": ["Remote - Multiple Locations", "United States", "Canada", "& 13 other countries"]})
    normalize(conn)
    r = row(conn, pid)
    assert (r["remote_scope"], json.loads(r["locations"])) == ('["CA", "US"]', [L(None, None, "US"), L(None, None, "CA")])


def test_normalize_remote_from_text_and_numeric_comp(conn):
    pid = add(conn, "s", "1", location_raw="Remote - Canada", comp_min="150,000", comp_max=120000,
              currency="cad", comp_period="YEAR")
    normalize(conn)
    r = row(conn, pid)
    assert (r["workplace"], r["remote_scope"], r["country"]) == ("remote", '["CA"]', "CA")
    assert (r["comp_min"], r["comp_max"], r["currency"], r["comp_period"]) == (120000, 150000, "CAD", "year")


def test_normalize_failures_drop_or_go_to_extraction(conn):
    no_company = add(conn, "s", "1", company=None)
    no_place = add(conn, "s", "2", location_raw="Multiple Locations")
    with_page = add(conn, "s", "3", title=None, url=None)
    conn.execute("INSERT INTO raw_pages (post_id, url, fetched_at, trimmed_text) VALUES (?, 'u', ?, 't')",
                 (with_page, db.now()))
    out = normalize(conn)
    assert (out["normalized"], out["to_extraction"], out["dropped"]) == (0, 1, 2)
    assert out["reasons"] == {"no_company": 1, "no_location": 1, "no_title": 1, "no_url": 1}
    assert (row(conn, no_company)["stage"], row(conn, no_place)["stage"], row(conn, with_page)["stage"]) == (
        "dropped", "dropped", "needs_extraction")
    assert json.loads(row(conn, no_company)["extra"])["normalize_error"] == ["no_company"]


def test_retry_dropped_and_rerun_is_stable(conn):
    pid = add(conn, "s", "1", company=None)
    normalize(conn)
    conn.execute("UPDATE posts SET company = 'Acme' WHERE id = ?", (pid,))   # e.g. a fixed fetcher refilled it
    assert normalize(conn)["checked"] == 0                                    # dropped posts aren't retried by default
    assert normalize(conn, retry_dropped=True)["normalized"] == 1
    assert "normalize_error" not in (row(conn, pid)["extra"] or "")
    first = dict(row(conn, pid))
    conn.execute("UPDATE posts SET stage = 'fetched' WHERE id = ?", (pid,))
    normalize(conn)
    again = dict(row(conn, pid))
    assert {k: v for k, v in again.items() if k != "updated_at"} == {k: v for k, v in first.items() if k != "updated_at"}


def test_normalize_post_is_pure():
    r = {"company": "A", "title": "B", "url": "https://x/1", "apply_url": None, "description_text": None,
         "content_hash": None, "location_raw": "Remote", "workplace": None, "remote_scope": None, "comp_min": None,
         "comp_max": None, "currency": None, "comp_period": None, "posted_at": "garbage", "first_seen_at": None,
         "extra": None}
    f, problems = normalize_post(r)
    assert problems == [] and f["workplace"] == "remote" and f["remote_scope"] is None
    assert json.loads(f["extra"]) == {"posted_raw": "garbage"}


# --- hand-off to dedupe ---------------------------------------------------------------------

def test_sources_with_different_location_strings_merge_after_normalize(conn, monkeypatch):
    monkeypatch.setattr(db, "settings", lambda: {"dedupe": {"source_priority": ["greenhouse"]}})
    ats = add(conn, "greenhouse", "1", location_raw="Vancouver, British Columbia, Canada")
    agg = add(conn, "builtin", "9", company="ACME", location_raw="Vancouver, BC", url="https://builtin/x")
    elsewhere = add(conn, "builtin", "10", location_raw="Vancouver, WA", url="https://builtin/y")
    normalize(conn)
    dedupe.dedupe(conn)
    assert (row(conn, ats)["stage"], row(conn, agg)["stage"], row(conn, elsewhere)["stage"]) == (
        "deduped", "duplicate", "deduped")


def test_late_primary_copy_reroutes_processed_canonical(conn, monkeypatch):
    monkeypatch.setattr(db, "settings", lambda: {"dedupe": {"source_priority": ["greenhouse"]}})
    agg = add(conn, "builtin", "9", apply_url="https://builtin/apply", url="https://builtin/x")
    normalize(conn)
    dedupe.dedupe(conn)
    conn.execute("UPDATE posts SET stage = 'scored' WHERE id = ?", (agg,))   # already ranked
    ats = add(conn, "greenhouse", "1", apply_url="https://boards.greenhouse.io/acme/jobs/1", ats="greenhouse",
              board_key="acme")
    normalize(conn)
    dedupe.dedupe(conn)
    r = row(conn, agg)
    assert (r["stage"], row(conn, ats)["stage"]) == ("scored", "duplicate")   # LLM work kept
    assert (r["apply_url"], r["ats"], r["board_key"]) == ("https://boards.greenhouse.io/acme/jobs/1", "greenhouse", "acme")


# --- schema migration -----------------------------------------------------------------------

def test_connect_adds_new_columns_to_an_old_db(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE posts (id TEXT PRIMARY KEY, source TEXT NOT NULL, source_job_id TEXT NOT NULL, "
                "stage TEXT NOT NULL DEFAULT 'fetched', first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL, "
                "updated_at TEXT NOT NULL, run_id TEXT)")
    old.commit()
    old.close()
    c = db.connect(path)
    cols = {r[1] for r in c.execute("PRAGMA table_info(posts)")}
    assert {"city", "region", "country", "locations"} <= cols
    c.close()
