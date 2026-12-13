"""elastic_match.apply: the application record and its funnel state (decision 23)."""
import pytest

from elastic_match import apply, db


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "LOGS", tmp_path / "logs")
    c = db.connect(tmp_path / "t.db")
    for j in ("1", "2"):
        db.upsert_post(c, "greenhouse", j, {"company": "Acme", "title": f"Dev {j}", "url": f"https://x/{j}",
                                            "ats": "greenhouse"}, run_id="r", profile="p")
    yield c
    c.close()


P1, P2 = db.post_id("greenhouse", "1"), db.post_id("greenhouse", "2")


def _variant(conn, vid, post_id):
    conn.execute("INSERT INTO variants (id, kind, post_id, brand_version, template, schema_version, data, created_at) "
                 "VALUES (?, 'resume', ?, 'b1', 'classic', 1, '{}', ?)", (vid, post_id, db.now()))


def test_queue_writes_record_and_moves_post(conn):
    out = apply.queue(conn, P1)
    assert out["status"] == "ok"
    a = conn.execute("SELECT * FROM applications WHERE id = ?", (out["app_id"],)).fetchone()
    assert (a["status"], a["channel"]) == ("queued", "greenhouse")
    assert conn.execute("SELECT stage FROM posts WHERE id = ?", (P1,)).fetchone()[0] == "queued"
    assert apply.queue(conn, P1)["status"] == "exists"
    assert apply.queue(conn, "nope")["status"] == "not_found"


def test_queue_checks_variant_and_arm(conn):
    _variant(conn, "v-other", P2)
    _variant(conn, "v-base", None)
    assert apply.queue(conn, P1, resume="v-other")["status"] == "bad_variant"
    assert apply.queue(conn, P1, hypothesis="H1", arm="a")["status"] == "bad_hypothesis"
    conn.execute("INSERT INTO hypotheses (id, thesis) VALUES ('H1', 'tailored beats base')")
    assert apply.queue(conn, P1, hypothesis="H1")["status"] == "bad_arm"
    assert apply.queue(conn, P1, resume="v-base", hypothesis="H1", arm="control")["status"] == "ok"


def test_lifecycle_matches_careerindex(conn):
    app = apply.queue(conn, P1)["app_id"]
    st = lambda: apply.state(conn, conn.execute("SELECT * FROM applications WHERE id = ?", (app,)).fetchone())
    assert st() == "queued"
    assert apply.outcome(conn, app, "screen")["status"] == "bad_state"     # not submitted yet
    apply.submitted(conn, app, at="2026-12-01T00:00:00+00:00")
    assert st() == "submitted"
    apply.outcome(conn, app, "viewed", at="2026-12-02T00:00:00+00:00")
    assert st() == "submitted" and conn.execute("SELECT first_response_at FROM applications").fetchone()[0] is None
    assert apply.outcome(conn, app, "screen", at="2026-12-05T00:00:00+00:00")["state"] == "interviewing"
    assert conn.execute("SELECT first_response_at FROM applications").fetchone()[0].startswith("2026-12-05")
    apply.outcome(conn, app, "interview", at="2026-12-10T00:00:00+00:00")
    assert apply.outcome(conn, app, "rejected", at="2026-12-20T00:00:00+00:00")["state"] == "rejected"
    assert conn.execute("SELECT first_response_at FROM applications").fetchone()[0].startswith("2026-12-05")
    assert apply.outcome(conn, app, "hired")["status"] == "bad_stage"


def test_offer_wins(conn):
    app = apply.queue(conn, P1)["app_id"]
    apply.submitted(conn, app)
    apply.outcome(conn, app, "offer", at="2026-12-05T00:00:00+00:00")
    assert apply.outcome(conn, app, "rejected", at="2026-12-06T00:00:00+00:00")["state"] == "offer"


def test_silence_marks_once_and_reply_overrides(conn):
    old, new = apply.queue(conn, P1)["app_id"], apply.queue(conn, P2)["app_id"]
    apply.submitted(conn, old, at="2026-01-01T00:00:00+00:00")
    apply.submitted(conn, new)
    assert apply.silence(conn, days=30)["marked"] == 1
    assert apply.silence(conn, days=30)["marked"] == 0
    rows = {r["app_id"]: r["state"] for r in apply.listing(conn)}
    assert rows == {old: "ghosted", new: "submitted"}
    apply.outcome(conn, old, "rejected")                     # a late reply beats silence
    assert {r["app_id"]: r["state"] for r in apply.listing(conn)}[old] == "rejected"


def test_withdraw_failed_and_resume_swap(conn):
    app = apply.queue(conn, P1)["app_id"]
    _variant(conn, "v1", P1)
    assert apply.set_resume(conn, app, "v1")["status"] == "ok"
    assert apply.failed(conn, app, note="form broke")["state"] == "failed"
    assert apply.submitted(conn, app)["state"] == "submitted"            # retried by hand
    assert apply.set_resume(conn, app, "v1")["status"] == "bad_state"   # fixed once submitted
    assert apply.withdraw(conn, app)["state"] == "withdrawn"
    assert apply.submitted(conn, app)["status"] == "bad_state"


def test_applied_posts_survive_prune(conn):
    from elastic_match import prune
    apply.queue(conn, P1)
    conn.execute("UPDATE posts SET stage = 'scored', last_seen_at = '2020-01-01T00:00:00+00:00'")
    conn.execute("INSERT INTO fetch_runs (source, at, status) VALUES ('greenhouse', ?, 'ok')", (db.now(),))
    out = prune.prune(conn, limits={"post_expiry_days": 30})
    assert out["expired_posts"] == 1    # P2 only
    assert conn.execute("SELECT id FROM posts").fetchall()[0][0] == P1
