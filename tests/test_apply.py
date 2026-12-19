"""elastic_match.apply: the application record and its funnel state (decision 23), the shared
queue, auto-queueing and the status changes of a run (docs/autoapply-plan.md)."""
import json
import threading
from datetime import datetime, timedelta, timezone

import pytest

from elastic_match import apply, db, rank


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


# --- the shared queue (docs/autoapply-plan.md) -------------------------------------------------

ON = {"enabled": True, "autoqueue": True, "channels": ["greenhouse", "ashby"], "min_score": 70, "daily_limit": 10,
      "per_employer": 2}


@pytest.fixture
def cfg(monkeypatch, tmp_path):
    """[autoapply] with everything on (tests change it in place), and a made-up brand inventory."""
    c = dict(ON)
    monkeypatch.setattr(db, "settings", lambda: {"autoapply": c})
    monkeypatch.setattr(rank, "BRAND", tmp_path / "inventory.md")
    rank.BRAND.write_text("made-up inventory", encoding="utf-8")
    return c


@pytest.fixture
def clock(monkeypatch):
    """db.now() under the test's control, moving a second per call so every pick has its own time."""
    t = {"now": datetime(2026, 12, 10, 12, tzinfo=timezone.utc)}

    def now():
        t["now"] += timedelta(seconds=1)
        return t["now"].isoformat(timespec="seconds")
    monkeypatch.setattr(db, "now", now)
    monkeypatch.setattr(apply, "LOCAL_TZ", timezone.utc)
    return t


def _post(conn, jid, score=None, company=None, *, ats="greenhouse", hard_pass=1, stage="scored", profile="p",
          version=None):
    """A post that finished matching; `score` = an LLM read for the current brand unless `version` is given."""
    db.upsert_post(conn, "greenhouse", jid, {"company": company or f"Co {jid}", "title": "Dev", "url": f"https://x/{jid}",
                                             "ats": ats}, run_id="r", profile=profile, stage=stage)
    pid = db.post_id("greenhouse", jid)
    conn.execute("UPDATE posts SET hard_pass = ?, rule_score = 99, rank_score = 99 WHERE id = ?", (hard_pass, pid))
    if score is not None:
        conn.execute("INSERT INTO fit_scores (post_id, profile, brand_version, score, scored_at) VALUES (?,?,?,?,?)",
                     (pid, profile or "", version or rank.brand_version(), score, db.now()))
    conn.commit()
    return pid


def _row(conn, app_id):
    return conn.execute("SELECT * FROM applications WHERE id = ?", (app_id,)).fetchone()


def _app_of(conn, pid):
    return conn.execute("SELECT * FROM applications WHERE post_id = ?", (pid,)).fetchone()


def _force(conn, app_id, status, **cols):
    sets = "".join(f", {k} = ?" for k in cols)
    conn.execute(f"UPDATE applications SET status = ?{sets} WHERE id = ?", (status, *cols.values(), app_id))
    conn.commit()


def _drain(conn):
    """The order a run would process the line in."""
    out = []
    while (a := apply.next_application(conn)) is not None:
        out.append(a["post_id"])
        apply.park(conn, a["id"], "fill_failed")
    return out


def test_line_order_and_promotion(conn, cfg, clock):
    low, high, mid = _post(conn, "a", 75), _post(conn, "b", 95), _post(conn, "c", 85)
    apply.autoqueue(conn)
    m1, m2 = _post(conn, "d"), _post(conn, "e")
    apply.queue(conn, m1)
    apply.queue(conn, m2)
    out = apply.queue(conn, low)
    assert (out["status"], out["promoted"], out["state"]) == ("ok", True, "queued")
    assert (_app_of(conn, low)["origin"], _app_of(conn, low)["match_score"]) == ("manual", 75)
    assert apply.queue(conn, low)["status"] == "exists"         # already the owner's pick
    assert _drain(conn) == [low, m1, m2, high, mid]


def test_promoted_picks_keep_pick_order(conn, cfg, clock):
    a, b = _post(conn, "a", 75), _post(conn, "b", 95)
    apply.autoqueue(conn)
    apply.queue(conn, a)
    apply.queue(conn, b)
    assert _drain(conn) == [a, b]


def test_manual_pick_mid_run_goes_next(conn, cfg, clock):
    first, second = _post(conn, "a", 95), _post(conn, "b", 85)
    apply.autoqueue(conn)
    a = apply.next_application(conn)
    assert a["post_id"] == first
    apply.ready(conn, a["id"])
    apply.submitting(conn, a["id"])
    other = db.connect(conn.execute("PRAGMA database_list").fetchone()["file"])     # the owner, in another process
    pick = _post(other, "c")
    apply.queue(other, pick)
    other.close()
    apply.submitted(conn, a["id"])
    assert _drain(conn) == [pick, second]


def test_promotion_takes_options_and_stops_once_sent(conn, cfg, clock):
    pid = _post(conn, "a", 90)
    apply.autoqueue(conn)
    app = _app_of(conn, pid)["id"]
    _variant(conn, "v1", pid)
    _variant(conn, "v-other", P1)
    apply.ready(conn, app)
    assert apply.queue(conn, pid, resume="v-other")["status"] == "bad_variant"
    assert _row(conn, app)["origin"] == "match"
    assert apply.queue(conn, pid, resume="v1", note="like it")["state"] == "queued"     # a new resume: settle it again
    a = _row(conn, app)
    assert (a["resume_variant_id"], a["note"], a["channel"]) == ("v1", "like it", "greenhouse")
    for status in ("submitting", "unconfirmed", "submitted", "failed", "closed", "withdrawn"):
        _force(conn, app, status, origin="match")
        assert apply.queue(conn, pid) == {"status": "exists", "app_id": app}
        assert _row(conn, app)["origin"] == "match"


def test_promoting_a_parked_one_keeps_it_parked(conn, cfg, clock):
    pid = _post(conn, "a", 90)
    apply.autoqueue(conn)
    app = _app_of(conn, pid)["id"]
    apply.park(conn, app, "missing_answer")
    assert apply.queue(conn, pid)["state"] == "parked"
    assert apply.next_application(conn) is None
    apply.unpark(conn, app)
    assert apply.next_application(conn)["origin"] == "manual"


def test_next_application_switches(conn, cfg, clock):
    apply.queue(conn, P1, channel="workday")
    assert apply.next_application(conn) is None                 # channel not switched on
    apply.queue(conn, P2)
    assert apply.next_application(conn)["post_id"] == P2
    cfg["channels"] = []
    assert apply.next_application(conn) is None
    cfg.update(channels=["greenhouse"], enabled=False)
    assert apply.next_application(conn) is None


def test_both_switches_default_to_off(conn, monkeypatch):
    real = db.settings()["autoapply"]
    assert (real["enabled"], real["autoqueue"], real["channels"]) == (False, False, [])
    apply.queue(conn, P1)
    for settings in ({"autoapply": real}, {}):
        monkeypatch.setattr(db, "settings", lambda: settings)
        assert apply.autoqueue(conn) == {"status": "off"}
        assert apply.next_application(conn) is None


# --- autoqueue -----------------------------------------------------------------------------------

def test_autoqueue_takes_only_qualified_posts(conn, cfg):
    best, edge = _post(conn, "best", 90), _post(conn, "edge", 70)
    _post(conn, "low", 69.9)
    _post(conn, "rule-only")
    _post(conn, "old-brand", 95, version="older")
    _post(conn, "hard-fail", 95, hard_pass=0)
    _post(conn, "off-channel", 95, ats="workday")
    _post(conn, "no-ats", 95, ats=None)
    _post(conn, "not-finished", 95, stage="tagged")
    other = _post(conn, "other-profile", 95)
    conn.execute("UPDATE fit_scores SET profile = 'q' WHERE post_id = ?", (other,))     # scored for another profile
    had = _post(conn, "had", 95)
    apply.queue(conn, had)
    apply.withdraw(conn, _app_of(conn, had)["id"])
    conn.execute("UPDATE posts SET stage = 'scored' WHERE id = ?", (had,))
    out = apply.autoqueue(conn)
    ids = [_app_of(conn, p)["id"] for p in (best, edge)]
    assert out == {"status": "ok", "eligible": 2, "queued": 2, "over_employer_limit": 0, "over_daily_limit": 0,
                   "app_ids": ids}
    a = _row(conn, ids[0])
    assert (a["origin"], a["match_score"], a["status"], a["channel"]) == ("match", 90, "queued", "greenhouse")
    assert conn.execute("SELECT stage FROM posts WHERE id = ?", (best,)).fetchone()[0] == "queued"
    assert apply.autoqueue(conn)["queued"] == 0


def test_autoqueue_switch_profile_and_brand(conn, cfg):
    a, b, none = _post(conn, "a", 90), _post(conn, "b", 90, profile="q"), _post(conn, "c", 90, profile=None)
    cfg["autoqueue"] = False
    assert apply.autoqueue(conn) == {"status": "off"}
    cfg["autoqueue"] = True
    assert apply.autoqueue(conn, "q")["app_ids"] == [_app_of(conn, b)["id"]]
    text = rank.BRAND.read_text(encoding="utf-8")
    rank.BRAND.write_text(text + " changed", encoding="utf-8")
    assert apply.autoqueue(conn)["eligible"] == 0               # every score is now out of date
    rank.BRAND.unlink()
    assert apply.autoqueue(conn) == {"status": "no_brand"}
    rank.BRAND.write_text(text, encoding="utf-8")
    assert apply.autoqueue(conn)["queued"] == 2 and _app_of(conn, a) and _app_of(conn, none)


def test_autoqueue_fills_what_is_left_of_the_day(conn, cfg, clock):
    cfg["daily_limit"] = 5
    sent, doubt, waiting, parked, off = (apply.queue(conn, _post(conn, f"m{i}"))["app_id"] for i in range(5))
    apply.submitted(conn, sent)
    _force(conn, doubt, "unconfirmed", attempted_at=db.now())
    _force(conn, parked, "parked")
    _force(conn, off, "queued", channel="workday")              # waits for the owner, not in the run's line
    posts = {s: _post(conn, f"s{s}", s) for s in (71, 92, 83, 74)}
    out = apply.autoqueue(conn)                                 # 5 - 2 sent - 1 in line
    assert (out["queued"], out["over_daily_limit"]) == (2, 2)
    assert out["app_ids"] == [_app_of(conn, posts[s])["id"] for s in (92, 83)]
    assert apply.autoqueue(conn)["queued"] == 0


@pytest.mark.parametrize("status,is_open", [
    ("queued", True), ("ready", True), ("parked", True), ("submitting", True), ("unconfirmed", True),
    ("submitted", True), ("closed", False), ("failed", False), ("withdrawn", False)])
def test_per_employer_open_statuses(conn, cfg, status, is_open):
    cfg["per_employer"] = 1
    _post(conn, "a", 95, "Acme Corp")
    first = apply.autoqueue(conn)["app_ids"][0]
    _force(conn, first, status, submitted_at=db.now() if status == "submitted" else None)
    _post(conn, "b", 90, " ACME  corp")
    out = apply.autoqueue(conn)
    assert (out["queued"], out["over_employer_limit"]) == ((0, 1) if is_open else (1, 0))


def test_per_employer_frees_on_reply_or_silence_and_ignores_manual(conn, cfg):
    for i, score in enumerate((95, 94, 93, 92)):
        _post(conn, f"a{i}", score, "Initech")
    for i in range(3):
        apply.queue(conn, _post(conn, f"m{i}", company="initech"))
    other = _post(conn, "z", 71)
    out = apply.autoqueue(conn)
    assert (out["queued"], out["over_employer_limit"]) == (3, 2) and _app_of(conn, other)   # held posts don't block others
    silent, replied = out["app_ids"][:2]
    apply.submitted(conn, silent, at="2026-01-01T00:00:00+00:00")
    apply.submitted(conn, replied)
    assert apply.autoqueue(conn)["queued"] == 0                 # both still open
    apply.silence(conn, days=30)
    assert apply.autoqueue(conn)["queued"] == 1                 # an employer that never answers frees up
    apply.outcome(conn, replied, "rejected")
    assert apply.autoqueue(conn)["queued"] == 1


# --- the daily limit -----------------------------------------------------------------------------

def test_daily_limit_counts_sent_and_in_doubt(conn, cfg, clock):
    cfg["daily_limit"] = 3
    a, b, c = (apply.queue(conn, _post(conn, j))["app_id"] for j in "abc")
    apply.queue(conn, P1)
    apply.submitted(conn, a)
    for app in (b, c):
        assert apply.next_application(conn) is not None
        apply.ready(conn, app)
        apply.submitting(conn, app)
    assert apply.next_application(conn) is None
    apply.unconfirmed(conn, c)
    assert apply.next_application(conn) is None
    apply.failed(conn, c)                                       # the owner: it didn't go out
    assert apply.next_application(conn)["post_id"] == P1


def test_daily_limit_uses_the_local_day(conn, cfg, clock, monkeypatch):
    monkeypatch.setattr(apply, "LOCAL_TZ", timezone(timedelta(hours=-8)))
    cfg["daily_limit"] = 1
    sent = apply.queue(conn, P1)["app_id"]
    apply.queue(conn, P2)
    clock["now"] = datetime(2026, 12, 11, 7, 30, tzinfo=timezone.utc)       # 23:30 on the 10th, local
    apply.submitted(conn, sent, at="2026-12-10T09:00:00+00:00")             # 01:00 on the 10th
    assert apply.next_application(conn) is None
    apply.withdraw(conn, sent)
    _force(conn, sent, "submitted", submitted_at="2026-12-10T07:59:59+00:00")    # 23:59:59 on the 9th
    assert apply.next_application(conn)["post_id"] == P2
    _force(conn, sent, "unconfirmed", submitted_at=None, attempted_at="2026-12-11T07:00:00+00:00")
    assert apply.next_application(conn) is None
    clock["now"] = datetime(2026, 12, 11, 8, 0, tzinfo=timezone.utc)        # local midnight
    assert apply.next_application(conn)["post_id"] == P2


# --- status changes ------------------------------------------------------------------------------

MOVES = {"ready": {"queued"}, "park": {"queued", "ready"}, "unpark": {"parked"}, "submitting": {"ready"},
         "submitted": {"queued", "ready", "parked", "submitting", "unconfirmed", "failed"},
         "unconfirmed": {"submitting"}, "closed": {"queued", "ready", "parked"},
         "failed": {"queued", "ready", "parked", "submitting", "unconfirmed"},
         "withdraw": {"queued", "ready", "parked", "submitting", "unconfirmed", "submitted", "failed"}}
STATUSES = ("queued", "ready", "parked", "submitting", "submitted", "unconfirmed", "closed", "failed", "withdrawn")


@pytest.mark.parametrize("move", MOVES)
def test_legal_and_illegal_moves(conn, move):
    app = apply.queue(conn, P1)["app_id"]
    args = ("bot_check",) if move == "park" else ()
    end = {"park": "parked", "unpark": "queued", "withdraw": "withdrawn"}.get(move, move)
    for status in STATUSES:
        _force(conn, app, status)
        out = getattr(apply, move)(conn, app, *args)
        if status in MOVES[move]:
            assert out == {"status": "ok", "app_id": app, "state": end}
        else:
            assert out == {"status": "bad_state", "app_id": app, "state": status}
            assert _row(conn, app)["status"] == status
    assert getattr(apply, move)(conn, 999, *args) == {"status": "not_found", "app_id": 999}


def test_park_reasons(conn):
    app = apply.queue(conn, P1)["app_id"]
    assert apply.park(conn, app, "bored")["status"] == "bad_reason"
    for reason in apply.PARKED_REASONS:
        assert apply.park(conn, app, reason)["state"] == "parked"
        assert _row(conn, app)["parked_reason"] == reason
        apply.unpark(conn, app)
        assert _row(conn, app)["parked_reason"] is None


def test_in_doubt_never_returns_to_the_line(conn, cfg, clock):
    app = apply.queue(conn, P1)["app_id"]
    apply.ready(conn, app)
    apply.submitting(conn, app)
    for _ in range(2):
        assert apply.next_application(conn) is None
        assert apply.queue(conn, P1)["status"] == "exists"
        assert {f(conn, app)["status"] for f in (apply.ready, apply.unpark, apply.submitting, apply.closed)} == {"bad_state"}
        assert apply.park(conn, app, "bot_check")["status"] == "bad_state"
        apply.unconfirmed(conn, app)


def test_submitted_dates_and_evidence(conn, clock):
    app = apply.queue(conn, P1)["app_id"]
    apply.ready(conn, app)
    apply.submitting(conn, app)
    attempted = _row(conn, app)["attempted_at"]
    apply.unconfirmed(conn, app)
    clock["now"] += timedelta(days=3)
    apply.submitted(conn, app, evidence="data/x.png")
    a = _row(conn, app)
    assert (a["submitted_at"], a["evidence"]) == (attempted, "data/x.png")
    _force(conn, app, "failed")
    apply.submitted(conn, app)                                  # sent by hand later: dated now, evidence kept
    assert _row(conn, app)["submitted_at"] > attempted and _row(conn, app)["evidence"] == "data/x.png"


def test_only_one_connection_wins_submitting(conn, tmp_path):
    app = apply.queue(conn, P1)["app_id"]
    apply.ready(conn, app)
    n, results = 2, []
    gate = threading.Barrier(n)

    def run():
        c = db.connect(tmp_path / "t.db")
        try:
            assert _row(c, app)["status"] == "ready"            # both have seen it as theirs to take
            gate.wait(timeout=20)
            results.append(apply.submitting(c, app)["status"])
        finally:
            c.close()
    threads = [threading.Thread(target=run) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert sorted(results) == ["bad_state", "ok"]
    other = db.connect(tmp_path / "t.db")
    assert _row(other, app)["status"] == "submitting" and _row(other, app)["attempted_at"]     # committed
    other.close()


def test_set_resume_while_unsent(conn):
    app = apply.queue(conn, P1)["app_id"]
    _variant(conn, "v1", P1)
    for before, after in (("queued", "queued"), ("ready", "queued"), ("parked", "parked")):
        _force(conn, app, before, resume_variant_id=None)
        assert apply.set_resume(conn, app, "v1")["status"] == "ok"
        assert (_row(conn, app)["status"], _row(conn, app)["resume_variant_id"]) == (after, "v1")
    for status in ("submitting", "unconfirmed", "closed"):
        _force(conn, app, status)
        assert apply.set_resume(conn, app, "v1")["status"] == "bad_state"


def test_listing_shows_queue_fields(conn, cfg):
    apply.queue(conn, P1)
    _post(conn, "a", 88)
    app = apply.autoqueue(conn)["app_ids"][0]
    apply.park(conn, app, "no_resume")
    manual, = apply.listing(conn, "queued")
    assert manual["origin"] == "manual" and not {"match_score", "parked_reason"} & set(manual)
    parked, = apply.listing(conn, "parked")
    assert (parked["state"], parked["origin"], parked["match_score"], parked["parked_reason"]) == (
        "parked", "match", 88, "no_resume")


def test_cli(conn, cfg, tmp_path, capsys):
    path = str(tmp_path / "t.db")

    def cli(*args):
        code = apply.main([*args, "--db", path])
        return code, json.loads(capsys.readouterr().out)
    _post(conn, "a", 88)
    code, out = cli("autoqueue", "--profile", "p")
    app = str(out["app_ids"][0])
    assert (code, out["queued"]) == (0, 1)
    assert cli("unpark", "--app", app)[0] == 1
    apply.park(conn, int(app), "missing_answer")
    assert cli("unpark", "--app", app) == (0, {"status": "ok", "app_id": int(app), "state": "queued"})
    assert cli("submitted", "--app", app, "--evidence", "e.png")[0] == 0
    assert _row(conn, int(app))["evidence"] == "e.png"
    cfg["autoqueue"] = False
    assert cli("autoqueue") == (0, {"status": "off"})


def test_reopen_is_explicit_and_starts_over(conn, tmp_path, capsys):
    i = apply.queue(conn, P1)["app_id"]
    assert apply.reopen(conn, i)["status"] == "bad_state"
    apply.ready(conn, i), apply.submitting(conn, i), apply.unconfirmed(conn, i)
    conn.execute("INSERT INTO application_forms VALUES (?, '{}', 't')", (i,))
    _variant(conn, "v-new", P1)
    conn.commit()
    args = ["reopen", "--app", str(i), "--db", str(tmp_path / "t.db")]
    with pytest.raises(SystemExit):
        apply.main(args)
    assert apply.main([*args, "--not-sent"]) == 0
    a = conn.execute("SELECT status, attempted_at, note FROM applications WHERE id = ?", (i,)).fetchone()
    assert (a["status"], a["attempted_at"]) == ("queued", None) and "not sent" in a["note"]
    assert conn.execute("SELECT COUNT(*) FROM application_forms").fetchone()[0] == 0        # prepare has to run again
    assert apply.set_resume(conn, i, "v-new")["status"] == "ok"
    apply.submitted(conn, i)
    assert apply.reopen(conn, i)["status"] == "bad_state"
