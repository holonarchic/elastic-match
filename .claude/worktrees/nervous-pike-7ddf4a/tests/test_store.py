"""db, status, dedupe, prune and fetch logging, against a temp SQLite file."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from elastic_match import db, dedupe, fetch, prune, status


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "LOGS", tmp_path / "logs")
    c = db.connect(tmp_path / "t.db")
    yield c
    c.close()


def add(conn, source, jid, stage="normalized", run_id="r1", **f):
    base = {"company": "Acme Inc.", "title": "Android Developer", "location_raw": "Vancouver, BC"}
    db.upsert_post(conn, source, jid, base | f, run_id=run_id, profile="p")
    pid = db.post_id(source, jid)
    conn.execute("UPDATE posts SET stage = ? WHERE id = ?", (stage, pid))
    return pid


def stage(conn, pid):
    return conn.execute("SELECT stage FROM posts WHERE id = ?", (pid,)).fetchone()[0]


def days_ago(n):
    return (datetime.now(timezone.utc) - timedelta(days=n)).isoformat(timespec="seconds")


# --- db -------------------------------------------------------------------------------------

def test_upsert_new_then_seen_keeps_stage_and_fills_blanks(conn):
    assert db.upsert_post(conn, "s", "1", {"title": "A", "comp_min": None}, run_id="r1", profile="p")
    pid = db.post_id("s", "1")
    conn.execute("UPDATE posts SET stage = 'tagged' WHERE id = ?", (pid,))
    assert not db.upsert_post(conn, "s", "1", {"title": "B", "comp_min": 100}, run_id="r2", profile="p")
    r = conn.execute("SELECT * FROM posts WHERE id = ?", (pid,)).fetchone()
    assert (r["stage"], r["title"], r["comp_min"], r["run_id"], r["last_run_id"]) == ("tagged", "A", 100, "r1", "r2")


def test_upsert_hashes_description_and_serializes_lists(conn):
    db.upsert_post(conn, "s", "1", {"description_text": "Build  apps", "intents": ["mobile"]}, run_id=None, profile="p")
    r = conn.execute("SELECT content_hash, intents FROM posts").fetchone()
    assert r["content_hash"] == db.content_hash("build apps") and json.loads(r["intents"]) == ["mobile"]


def test_save_raw_page_queues_extraction(conn):
    pid = add(conn, "s", "1", stage="fetched")
    db.save_raw_page(conn, pid, "http://x", "text")
    assert stage(conn, pid) == "needs_extraction"


def test_last_good_fetch_ignores_failures_and_other_profiles(conn):
    for at, st, prof in [("2026-11-01T00:00:00+00:00", "ok", "p"), ("2026-11-05T00:00:00+00:00", "error", "p"),
                         ("2026-11-09T00:00:00+00:00", "ok", "other")]:
        db.record_fetch_run(conn, {"source": "s", "profile": prof, "at": at, "status": st})
    assert db.last_good_fetch(conn, "s", "p") == "2026-11-01T00:00:00+00:00"
    assert db.last_good_fetch(conn, "nope", "p") is None


# --- status ---------------------------------------------------------------------------------

def test_status_run_report_and_backlog(conn):
    db.record_fetch_run(conn, {"source": "s", "profile": "p", "run_id": "r1", "at": db.now(), "status": "ok",
                               "fetched": 10, "kept": 3, "new": 2})
    db.record_fetch_run(conn, {"source": "t", "profile": "p", "run_id": "r1", "at": db.now(), "status": "error",
                               "notes": "boom", "log": "data/logs/r1-t.log"})
    add(conn, "s", "1", stage="tagged")
    add(conn, "s", "2", stage="queued", title="iOS Developer")
    rep = status.run_report(conn, "r1")
    assert rep["fetch"][0] == {"source": "s", "status": "ok", "fetched": 10, "kept": 3, "new": 2}
    assert rep["fetch"][1]["log"] == "data/logs/r1-t.log"
    assert rep["new_posts_by_stage"] == {"s": {"tagged": 1, "queued": 1}}
    view = status.resume_view(conn)
    assert view["backlog"] == {"s": {"tagged": 1}} and view["queued_for_owner"] == 1
    assert set(view["last_good_fetch"]) == {"s"}


def test_backlog_counts_only_posts_a_stage_can_move(conn, tmp_path, monkeypatch):
    from elastic_match import rank
    monkeypatch.setattr(rank, "BRAND", tmp_path / "inventory.md")   # no brand inventory yet
    add(conn, "s", "1", stage="fetched")
    add(conn, "s", "2", stage="tagged")                               # hard filter not run yet
    passed = add(conn, "s", "3", stage="tagged")
    failed = add(conn, "s", "4", stage="scored")
    conn.execute("UPDATE posts SET hard_pass = 1 WHERE id = ?", (passed,))
    conn.execute("UPDATE posts SET hard_pass = 0, hard_reason = 'location' WHERE id = ?", (failed,))
    view = status.resume_view(conn)
    assert view["backlog"] == {"s": {"fetched": 1, "tagged": 1}}
    assert view["waiting"] == {"llm_rank_needs_brand": {"s": 1}}
    (tmp_path / "inventory.md").write_text("brand", encoding="utf-8")
    view = status.resume_view(conn)
    assert view["backlog"] == {"s": {"fetched": 1, "tagged": 2}} and "waiting" not in view


# --- dedupe ---------------------------------------------------------------------------------

def test_dedupe_prefers_primary_source_and_merges_fields(conn, monkeypatch):
    monkeypatch.setattr(db, "settings", lambda: {"dedupe": {"source_priority": ["greenhouse"]}})
    agg = add(conn, "aggregator", "a1", comp_min=120000, currency="CAD")
    ats = add(conn, "greenhouse", "g1", company="ACME", title="Android  Developer", apply_url="https://ats/x")
    other = add(conn, "aggregator", "a2", title="Data Engineer")
    out = dedupe.dedupe(conn)
    assert out == {"stage": "dedupe", "run_id": None, "checked": 3, "duplicates": 1, "canonical": 2}
    assert (stage(conn, ats), stage(conn, agg), stage(conn, other)) == ("deduped", "duplicate", "deduped")
    r = conn.execute("SELECT comp_min, currency FROM posts WHERE id = ?", (ats,)).fetchone()
    assert (r["comp_min"], r["currency"]) == (120000, "CAD")
    link = conn.execute("SELECT canonical_id, reason FROM dup_links WHERE post_id = ?", (agg,)).fetchone()
    assert tuple(link) == (ats, "same_title_location")


def test_dedupe_repost_by_description_and_keeps_processed_canonical(conn, monkeypatch):
    monkeypatch.setattr(db, "settings", lambda: {})
    old = add(conn, "greenhouse", "1", stage="tagged", description_text="Same job text")
    repost = add(conn, "greenhouse", "2", run_id="r2", title="Mobile Developer", description_text="same job  TEXT")
    dedupe.dedupe(conn, run_id="r2")
    assert (stage(conn, old), stage(conn, repost)) == ("tagged", "duplicate")
    assert conn.execute("SELECT reason FROM dup_links").fetchone()[0] == "same_description"


def test_dedupe_different_location_or_company_not_merged(conn, monkeypatch):
    monkeypatch.setattr(db, "settings", lambda: {})
    a = add(conn, "s", "1")
    b = add(conn, "s", "2", location_raw="Toronto, ON")
    c = add(conn, "s", "3", company="Other Co")
    dedupe.dedupe(conn)
    assert {stage(conn, x) for x in (a, b, c)} == {"deduped"}


def test_norm_company():
    assert dedupe.norm_company("Acme Technologies, Inc.") == dedupe.norm_company("acme technologies")


# --- prune ----------------------------------------------------------------------------------

def test_prune_expires_relative_to_last_good_fetch(conn, monkeypatch, tmp_path):
    monkeypatch.setattr(db, "settings", lambda: {})
    gone = add(conn, "s", "1", stage="tagged")
    applied = add(conn, "s", "2", stage="queued", title="iOS Developer")
    fresh = add(conn, "s", "3", title="Data Engineer")
    unchecked = add(conn, "t", "4", title="QA Engineer")
    for pid in (gone, applied, unchecked):
        conn.execute("UPDATE posts SET last_seen_at = ? WHERE id = ?", (days_ago(40), pid))
    db.record_fetch_run(conn, {"source": "s", "profile": "p", "at": db.now(), "status": "ok"})
    db.record_fetch_run(conn, {"source": "t", "profile": "p", "at": days_ago(39), "status": "ok"})  # owner away
    conn.execute("INSERT INTO dup_links VALUES (?, ?, 'x', ?)", (fresh, gone, db.now()))
    db.save_raw_page(conn, gone, None, "t")
    out = prune.prune(conn, limits={"post_expiry_days": 30})
    left = {r[0] for r in conn.execute("SELECT id FROM posts")}
    assert out["expired_posts"] == 1 and left == {applied, fresh, unchecked}
    assert conn.execute("SELECT COUNT(*) FROM raw_pages").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM dup_links").fetchone()[0] == 0


def test_prune_raw_pages_and_logs(conn, monkeypatch):
    import os
    import time
    monkeypatch.setattr(db, "settings", lambda: {})
    a, b = add(conn, "s", "1", stage="fetched"), add(conn, "s", "2", stage="fetched", title="X Developer")
    db.save_raw_page(conn, a, None, "t")
    db.save_raw_page(conn, b, None, "t")
    conn.execute("UPDATE raw_pages SET extracted_at = ? WHERE post_id = ?", (db.now(), a))
    log = db.LOGS / "old.log"
    db.LOGS.mkdir(parents=True)
    log.write_text("x")
    os.utime(log, (time.time() - 40 * 86400,) * 2)
    dry = prune.prune(conn, dry_run=True)
    assert (dry["raw_pages"], dry["logs"]) == (1, 1) and log.exists()
    prune.prune(conn)
    assert [r[0] for r in conn.execute("SELECT post_id FROM raw_pages")] == [b] and not log.exists()


# --- fetch logging --------------------------------------------------------------------------

def test_fetch_error_goes_to_log_and_resume_uses_last_good(conn, monkeypatch, tmp_path):
    monkeypatch.setattr(fetch, "RUN_LOG", tmp_path / "runs.jsonl")
    monkeypatch.setattr(fetch.db, "connect", lambda *a: conn)
    monkeypatch.setattr(fetch, "registry", lambda: {"fake": {"status": "passed", "access": "code"}})
    monkeypatch.setattr(fetch, "has_fetcher", lambda s: True)

    class P:
        name = "p"
        def uses(self, s): return True

    monkeypatch.setattr(fetch, "load", lambda name: P())
    seen = {}

    class Mod:
        @staticmethod
        def fetch(p, since, *, conn, run_id):
            seen["since"] = since
            if run_id == "bad":
                raise ValueError("x" * 1000)
            return {"fetched": 1, "kept": 1, "new": 1}

    monkeypatch.setattr(fetch.importlib, "import_module", lambda name: Mod)
    ok = fetch.run("fake", None, None, "good")
    assert ok["status"] == "ok" and seen["since"] is None
    fetch.run("fake", None, None, "bad")
    assert seen["since"] == ok["at"]
    bad = json.loads((tmp_path / "runs.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert bad["status"] == "error" and "trace" not in bad and len(bad["notes"]) < 260
    assert "Traceback" in (db.LOGS / "bad-fake.log").read_text(encoding="utf-8")
    fetch.run("fake", None, "all", "full")
    assert seen["since"] is None


def test_fetch_list_follows_the_profile_source_set(tmp_path, monkeypatch):
    """ELM-56: --list reports what a run does with every source the profile names."""
    prof = tmp_path / "p.toml"
    prof.write_text("name = 'p'\n[intents.x]\ninclude = ['x']\n"
                    "[sources.greenhouse]\nmode = 'local'\n"
                    "[sources.workday]\nenabled = false\nmode = 'native'\n"
                    "[sources.wellfound]\nmode = 'native'\n"
                    "[sources.hiringcafe]\nmode = 'native'\n"
                    "[sources.tracker_repos]\nmode = 'discovery'\n", encoding="utf-8")
    monkeypatch.setattr(fetch, "has_fetcher", lambda s: s in ("greenhouse", "workday", "hiringcafe"))
    runs = {r["source"]: r["run"] for r in fetch.list_sources(str(prof))}
    assert runs == {"greenhouse": "ready", "workday": "off", "wellfound": "no_fetcher", "hiringcafe": "browser",
                    "tracker_repos": "registry"}
    monkeypatch.setattr(fetch, "has_fetcher", lambda s: s in ("greenhouse", "workday"))
    assert {r["source"]: r["run"] for r in fetch.list_sources(str(prof))}["hiringcafe"] == "no_fetcher"
    assert fetch.run("workday", str(prof), None, "r", str(tmp_path / "t.db"))["status"] == "skipped"
