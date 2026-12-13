"""elastic_match.extract: the posting-extractor hand-off (ELM-18)."""
import io
import json

import pytest

from elastic_match import db, extract, normalize

TEXT = """Acme Robotics
Software Developer, Platform
Vancouver, BC (hybrid, 2 days in office)
Salary range: $95,000 - $120k CAD per year.
You have 3+ years of Python experience.
Apply by January 31."""


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "t.db")
    yield c
    c.close()


def queue(conn, key, text=TEXT, run_id="r1", source="careers", **fields):
    db.upsert_post(conn, source, key, {"company": "Acme", "url": f"https://acme.example/jobs/{key}", **fields},
                   run_id=run_id, profile="tech-vancouver")
    pid = db.post_id(source, key)
    if text is not None:
        db.save_raw_page(conn, pid, f"https://acme.example/jobs/{key}", text)
    else:
        conn.execute("UPDATE posts SET stage = 'needs_extraction' WHERE id = ?", (pid,))
    conn.commit()
    return pid


GOOD = {"title": "Software Developer, Platform", "location_raw": "Vancouver, BC", "workplace": "hybrid",
        "comp_min": 95000, "comp_max": 120000, "currency": "CAD", "comp_period": "year", "years_min": 3,
        "closing_at": "January 31", "requirements": ["3+ years of Python"], "description_text": TEXT}


def test_pull_shards_are_disjoint_and_cover_the_queue(conn):
    ids = {queue(conn, str(k)) for k in range(12)}
    a = extract.pull(conn, shard="0/2", limit=50)["posts"]
    b = extract.pull(conn, shard="1/2", limit=50)["posts"]
    assert {p["post_id"] for p in a} | {p["post_id"] for p in b} == ids
    assert not {p["post_id"] for p in a} & {p["post_id"] for p in b}
    p = extract.pull(conn, limit=1)["posts"][0]
    assert p["text"] == TEXT and p["known"] == {"company": "Acme"} and p["url"].startswith("https://acme.example/jobs/")


def test_pull_flags_posts_with_no_stored_text(conn):
    queue(conn, "b1", text=None)
    p = extract.pull(conn)["posts"][0]
    assert p["text"] is None and p["needs_browser"]


def test_save_fills_fields_applies_include_rule_and_rejoins_normalize(conn):
    pid = queue(conn, "1")
    out = extract.save(conn, [{"post_id": pid, **GOOD}], source="careers", run_id="r1", model="sonnet")
    assert (out["saved"], out["kept"], out["failed"], out["rejected_fields"]) == (1, 1, 0, 0)
    row = conn.execute("SELECT * FROM posts WHERE id = ?", (pid,)).fetchone()
    assert row["stage"] == "fetched" and row["title"] == "Software Developer, Platform"
    assert (row["comp_min"], row["comp_max"], row["company"]) == (95000, 120000, "Acme")
    assert row["scope"] == "vancouver" and "software" in json.loads(row["intents"])
    extra = json.loads(row["extra"])
    assert extra["years_min"] == 3 and extra["extracted_by"] == "sonnet" and extra["requirements"]
    assert conn.execute("SELECT extracted_at FROM raw_pages WHERE post_id = ?", (pid,)).fetchone()[0]
    assert extract.pull(conn)["posts"] == []
    assert normalize.normalize(conn, source="careers")["normalized"] == 1
    assert conn.execute("SELECT stage FROM stage_runs WHERE stage = 'extract'").fetchone()


def test_numbers_not_in_the_text_are_rejected(conn):
    pid = queue(conn, "1")
    out = extract.save(conn, [{"post_id": pid, **GOOD, "comp_max": 150000, "years_min": 5}])
    assert out["kept"] == 1 and out["rejected_fields"] == 2
    row = conn.execute("SELECT comp_max, extra FROM posts WHERE id = ?", (pid,)).fetchone()
    assert row["comp_max"] is None and "years_min" not in json.loads(row["extra"])


def test_comp_unit_and_period_go_when_no_number_survives(conn):
    pid = queue(conn, "1")
    extract.save(conn, [{"post_id": pid, **GOOD, "comp_min": 77777, "comp_max": 88888}])
    row = conn.execute("SELECT currency, comp_period FROM posts WHERE id = ?", (pid,)).fetchone()
    assert (row["currency"], row["comp_period"]) == (None, None)


def test_title_must_be_in_the_text_and_two_failures_drop(conn):
    pid = queue(conn, "1")
    bad = {"post_id": pid, **GOOD, "title": "Senior Staff Engineer"}
    assert extract.save(conn, [bad])["failed"] == 1
    assert conn.execute("SELECT stage FROM posts WHERE id = ?", (pid,)).fetchone()[0] == "needs_extraction"
    assert extract.save(conn, [bad])["dropped"] == 1
    row = conn.execute("SELECT stage, extra FROM posts WHERE id = ?", (pid,)).fetchone()
    assert row["stage"] == "dropped" and json.loads(row["extra"])["extract_error"] == "title_not_in_text"


def test_include_rule_drops_a_role_the_profile_does_not_want(conn):
    pid = queue(conn, "1", text=TEXT.replace("Software Developer, Platform", "Office Manager"))
    out = extract.save(conn, [{"post_id": pid, **GOOD, "title": "Office Manager"}])
    assert (out["saved"], out["dropped"]) == (1, 1)
    row = conn.execute("SELECT stage, extra FROM posts WHERE id = ?", (pid,)).fetchone()
    assert row["stage"] == "dropped" and json.loads(row["extra"])["extract_error"] == "include:role"


def test_not_a_job_and_unknown_ids(conn):
    pid = queue(conn, "1")
    out = extract.save(conn, [{"post_id": pid, "not_a_job": True}, {"post_id": "nope"}, "junk"])
    assert (out["not_a_job"], out["failed"]) == (1, 2)
    assert conn.execute("SELECT stage FROM posts WHERE id = ?", (pid,)).fetchone()[0] == "dropped"


def test_fetched_values_win(conn):
    pid = queue(conn, "1", title="Software Developer, Platform", location_raw="Burnaby, BC")
    extract.save(conn, [{"post_id": pid, **GOOD, "company": "Other Co"}])
    row = conn.execute("SELECT company, location_raw FROM posts WHERE id = ?", (pid,)).fetchone()
    assert (row["company"], row["location_raw"]) == ("Acme", "Burnaby, BC")


@pytest.mark.parametrize("text,v,ok", [("$95,000", 95000, True), ("95 000 $", 95000, True), ("120k", 120000, True),
                                       ("120K/yr", 120000, True), ("$45.50/hour", 45.5, True), ("1200000", 120000, False),
                                       ("3+ years", 3, True), ("13 years", 3, False)])
def test_number_in_text(text, v, ok):
    assert extract.number_in_text(text, v) is ok


def test_cli_round_trip(tmp_path, capsys, monkeypatch):
    path = str(tmp_path / "c.db")
    c = db.connect(path)
    pid = queue(c, "1")
    c.close()
    assert extract.main(["pull", "--db", path]) == 0
    assert json.loads(capsys.readouterr().out)["posts"][0]["post_id"] == pid
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps([{"post_id": pid, **GOOD}])))
    assert extract.main(["save", "--model", "sonnet", "--db", path]) == 0
    assert json.loads(capsys.readouterr().out)["kept"] == 1
