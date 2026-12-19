"""elastic_match.status --funnel and the experiment statistics (decision 23, spec 5.3)."""
import pytest

from elastic_match import apply, db, status


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "LOGS", tmp_path / "logs")
    c = db.connect(tmp_path / "t.db")
    c.execute("INSERT INTO hypotheses (id, thesis, status) VALUES ('H1', 'tailored beats base', 'running')")
    yield c
    c.close()


def _app(conn, jid, source="greenhouse", seniority="junior", arm=None, events=(), submitted="2026-11-02T00:00:00+00:00"):
    db.upsert_post(conn, source, jid, {"company": "A", "title": "Dev", "url": f"https://x/{jid}"}, run_id="r", profile="p")
    pid = db.post_id(source, jid)
    conn.execute("INSERT INTO post_tags VALUES (?, 'seniority', ?, 'rule', 0.9)", (pid, seniority))
    app = apply.queue(conn, pid, hypothesis="H1" if arm else None, arm=arm)["app_id"]
    if submitted:
        apply.submitted(conn, app, at=submitted)
    for stage, at in events:
        apply.outcome(conn, app, stage, at=at)
    return app


def test_funnel_rates_and_groups(conn):
    _app(conn, "1", events=[("screen", "2026-11-06T00:00:00+00:00")])
    _app(conn, "2", events=[("rejected", "2026-11-12T00:00:00+00:00")])
    _app(conn, "3", source="lever", seniority="senior")
    _app(conn, "4", submitted=None)
    f = status.funnel(conn)
    assert f["applications"] == 4
    assert f["by_state"] == {"interviewing": 1, "rejected": 1, "submitted": 1, "queued": 1}
    o = f["overall"]
    assert (o["submitted"], o["replied"], o["callbacks"]) == (3, 2, 1)
    assert o["reply_rate"] == 0.667 and o["callback_rate"] == 0.333 and o["avg_days_to_reply"] == 7.0
    assert f["by_source"]["greenhouse"]["reply_rate"] == 1.0 and f["by_source"]["lever"]["replied"] == 0
    assert set(f["by_seniority"]) == {"junior", "senior"}
    assert f["weekly_submitted"] == {"2026-W45": 3}
    assert "experiments" not in f


def test_arm_stats_needs_samples_before_a_verdict():
    small = status.arm_stats({"control": (1, 10), "tailored": (5, 10)})
    assert small["verdict"] == "insufficient" and small["arms"]["tailored"]["p_beats_control"] > 0.9
    lo, hi = small["arms"]["control"]["ci95"]
    assert 0 < lo < 0.1 < hi < 0.5
    big = status.arm_stats({"control": (3, 60), "tailored": (15, 60)})
    assert big["verdict"] == "tailored_wins"
    same = status.arm_stats({"control": (6, 60), "tailored": (7, 60)})
    assert same["verdict"] == "no_difference_yet"


def test_funnel_reports_experiments(conn):
    for i in range(3):
        _app(conn, f"c{i}", arm="control")
    _app(conn, "t0", arm="tailored", events=[("callback", "2026-11-04T00:00:00+00:00")])
    e = status.funnel(conn)["experiments"]["H1"]
    assert e["status"] == "running" and e["baseline"] == "control" and e["verdict"] == "insufficient"
    assert e["arms"]["control"]["n"] == 3 and e["arms"]["tailored"]["callbacks"] == 1


def test_funnel_splits_by_origin_and_leaves_out_unsubmitted(conn):
    _app(conn, "1", events=[("screen", "2026-11-06T00:00:00+00:00")])
    auto = _app(conn, "2")
    conn.execute("UPDATE applications SET origin = 'match', match_score = 90 WHERE id = ?", (auto,))
    before = status.funnel(conn)
    assert before["by_origin"]["manual"]["callback_rate"] == 1.0
    assert (before["by_origin"]["match"]["submitted"], before["by_origin"]["match"]["replied"]) == (1, 0)
    unsent = ("ready", "parked", "submitting", "unconfirmed", "closed")
    for s in unsent:
        conn.execute("UPDATE applications SET status = ? WHERE id = ?", (s, _app(conn, s, arm="control", submitted=None)))
    after = status.funnel(conn)
    assert after["by_state"] == {"interviewing": 1, "submitted": 1, **{s: 1 for s in unsent}}
    same = ("overall", "by_source", "by_seniority", "by_origin", "weekly_submitted")
    assert {k: after[k] for k in same} == {k: before[k] for k in same} and "experiments" not in after
