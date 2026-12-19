"""The unattended run (elastic_match.autoapply), with a stand-in for the browser filler."""
from types import SimpleNamespace

import pytest

from elastic_match import answers, apply, autoapply, codes, db


@pytest.fixture
def cfg(monkeypatch):
    c = {"enabled": True, "autoqueue": False, "channels": ["greenhouse"], "daily_limit": 10, "per_employer": 2, "owner_wait_s": 9}
    monkeypatch.setattr(db, "settings", lambda: {"autoapply": c})
    return c


@pytest.fixture
def conn(tmp_path, monkeypatch, cfg):
    monkeypatch.setattr(db, "LOGS", tmp_path / "logs")
    c = db.connect(tmp_path / "t.db")
    yield c
    c.close()


def _app(conn, n, *, ready=True, resume=True):
    db.upsert_post(conn, "greenhouse", str(n), {"company": f"Co {n}", "title": "Dev", "url": f"https://x/{n}", "ats": "greenhouse"},
                   run_id="r", profile="p", stage="scored")
    i = apply.queue(conn, db.post_id("greenhouse", str(n)))["app_id"]
    if resume:
        conn.execute("INSERT OR IGNORE INTO variants (id, kind, brand_version, schema_version, data, created_at) VALUES ('v','resume','b',1,'{}','t')")
        conn.execute("UPDATE applications SET resume_variant_id = 'v' WHERE id = ?", (i,))
    if ready:
        apply.ready(conn, i)
    conn.commit()
    return i


def _status(conn, i):
    a = conn.execute("SELECT status, parked_reason FROM applications WHERE id = ?", (i,)).fetchone()
    return a["status"], a["parked_reason"]


class Page:
    closed = False

    def close(self):
        self.closed = True

    def is_closed(self):
        return self.closed


def res(status, clicked=False, page=None, note="", questions=(), screenshot=None):
    return SimpleNamespace(status=status, clicked=clicked, page=page, note=note, questions=questions, screenshot=screenshot)


class Filler:
    """Plays a script: app ID -> results, one per call. `sent` counts clicks."""

    def __init__(self, script, resumed=()):
        self.script, self.resumed, self.sent, self.order = script, list(resumed), [], []

    def run_one(self, conn, app_id, session, *, do_submit, before_click):
        assert do_submit
        self.order.append(app_id)
        r = self.script[app_id].pop(0) if isinstance(self.script[app_id], list) else self.script[app_id]
        if callable(r):
            r = r(conn, app_id)
        if isinstance(r, Exception):
            raise r
        if r == "crash after click":
            assert before_click()
            self.sent.append(app_id)
            raise RuntimeError("browser died")
        if r.clicked:
            if not before_click():
                return res("failed", note="not clicked: before_click refused")
            self.sent.append(app_id)
        return r

    def submit(self, page, form, *, before_click, shots):
        assert not page.closed and before_click()
        self.sent.append(int(shots.name))
        return self.same_tab

    def load(self, conn, app_id):
        return None, {}

    def resume_after_check(self, page, form):
        return self.resumed.pop(0) if self.resumed else res("bot_check", page=page)


def go(conn, filler, **kw):
    t = iter(range(0, 10_000, 3))
    return autoapply.Run(conn, None, filler, sleep=lambda s: None, clock=lambda: next(t), **kw).go()


def test_run_maps_every_result_and_goes_on(conn):
    ids = [_app(conn, n) for n in range(6)]
    f = Filler(dict(zip(ids, (
        res("submitted", True, screenshot="data/applications/1/ok.png"), res("failed", note="field gone", questions=("q1",)),
        res("unconfirmed", True, Page()), RuntimeError("boom"), "crash after click", res("failed", True, note="phone is invalid")))))
    out = go(conn, f)
    assert [_status(conn, i) for i in ids] == [
        ("submitted", None), ("parked", "fill_failed"), ("unconfirmed", None), ("parked", "fill_failed"), ("unconfirmed", None),
        ("failed", None)]
    assert f.order == ids and (out["submitted"], out["unconfirmed"], out["parked"], out["failed"]) == (1, 2, 2, 1)
    assert conn.execute("SELECT evidence FROM applications WHERE id = ?", (ids[0],)).fetchone()[0].endswith("ok.png")
    assert out["applications"][1]["note"] == "field gone; questions: q1" and "log" in out["applications"][3]
    again = Filler({})
    assert go(conn, again)["applications"] == [] and again.order == []          # nothing in doubt or parked is picked up again


def test_a_pick_made_during_the_run_goes_next(conn):
    a, b = _app(conn, 1), _app(conn, 2)
    conn.execute("UPDATE applications SET origin = 'match', match_score = 90")
    late = []

    def first(conn, app_id):
        late.append(_app(conn, 3))
        return res("submitted", True)
    f = Filler({a: first, b: res("submitted", True)})
    f.script = {**f.script, 3: res("submitted", True)}
    go(conn, f)
    assert f.order == [a, late[0], b]


def test_unprepared_applications_do_not_hold_up_the_line(conn):
    waiting, ok = _app(conn, 1, ready=False), _app(conn, 2)
    f = Filler({ok: res("submitted", True)})
    go(conn, f)
    assert f.order == [ok] and _status(conn, waiting)[0] == "queued"


def test_withdrawn_while_filling_is_not_sent(conn):
    i = _app(conn, 1)

    def withdraw(conn, app_id):
        apply.withdraw(conn, app_id)
        return res("submitted", True)
    f = Filler({i: withdraw})
    go(conn, f)
    assert f.sent == [] and _status(conn, i)[0] == "withdrawn"


def test_daily_limit_stops_the_run(conn, cfg):
    cfg["daily_limit"] = 1
    a, b = _app(conn, 1), _app(conn, 2)
    f = Filler({a: res("submitted", True), b: res("submitted", True)})
    go(conn, f)
    assert f.sent == [a] and _status(conn, b)[0] == "ready"


# --- bot checks: the one thing that may call for the owner -----------------------------------------

def test_bot_check_before_click_cleared_then_sent_once(conn):
    a, b = _app(conn, 1), _app(conn, 2)
    page = Page()
    f = Filler({a: [res("bot_check", page=page), res("submitted", True)], b: res("submitted", True)},
               resumed=[res("bot_check"), res("failed", note="the bot check is cleared; nothing was sent, run it again")])
    go(conn, f)
    assert f.order == [a, b, a] and f.sent == [b, a] and page.closed       # the rest went on meanwhile
    assert _status(conn, a) == ("submitted", None)


def test_a_check_cleared_on_a_filled_form_is_sent_from_the_same_tab(conn, cfg):
    i, page = _app(conn, 1), Page()
    f = Filler({i: res("bot_check", page=page)}, resumed=[res("filled", page=page)])
    f.same_tab = res("submitted", True, page)
    go(conn, f)
    assert f.order == [i] and f.sent == [i] and _status(conn, i) == ("submitted", None) and page.closed


def test_a_tab_the_owner_closed_stays_parked(conn):
    i, page = _app(conn, 1), Page()
    f = Filler({i: res("bot_check", page=page)}, resumed=[res("failed", note="the tab was closed")])
    page.closed = True
    go(conn, f)
    assert f.sent == [] and _status(conn, i) == ("parked", "bot_check")


def test_bot_check_not_cleared_is_parked_after_the_wait(conn):
    i, page = _app(conn, 1), Page()
    f = Filler({i: res("bot_check", page=page)})
    out = go(conn, f)
    assert _status(conn, i) == ("parked", "bot_check") and page.closed and f.sent == []
    assert out["applications"] == [{"app_id": i, "state": "parked", "reason": "bot_check"}]


def test_the_owner_is_called_once_per_application(conn):
    i, pages = _app(conn, 1), [Page(), Page()]
    f = Filler({i: [res("bot_check", page=p) for p in pages]}, resumed=[res("failed", note="the bot check is cleared")])
    go(conn, f)
    assert f.order == [i, i] and _status(conn, i) == ("parked", "bot_check") and all(p.closed for p in pages)


@pytest.mark.parametrize("later, state", [(res("submitted", True), "submitted"), (res("unconfirmed", True), "unconfirmed"),
                                          (res("failed", True, note="invalid"), "failed")])
def test_bot_check_after_click_is_never_sent_again(conn, later, state):
    i = _app(conn, 1)
    f = Filler({i: res("bot_check", True, Page())}, resumed=[later])
    go(conn, f)
    assert f.sent == [i] and _status(conn, i)[0] == state


def test_bot_check_after_click_not_cleared_stays_unconfirmed(conn):
    i = _app(conn, 1)
    f = Filler({i: res("bot_check", True, Page())})
    go(conn, f)
    assert f.sent == [i] and _status(conn, i)[0] == "unconfirmed"


# --- emailed codes ----------------------------------------------------------------------------------

class CodeFiller(Filler):
    """Stands in for the code step: `results` are what each code leads to, `look` what's seen while waiting."""

    def __init__(self, script, results=(), **kw):
        super().__init__(script, **kw)
        self.results, self.codes = list(results), []

    def enter_code(self, page, form, code, *, shots):
        assert not page.closed
        self.codes.append(code)
        return self.results.pop(0)

    def resume_after_check(self, page, form):
        return self.resumed.pop(0) if self.resumed else res("needs_code", True, page)


def go_with_mail(conn, filler, mail):
    """Run while someone answers each request with the next code in `mail`."""
    seen, t = [], iter(range(0, 10_000, 3))

    def sleep(_):
        for w in codes.waiting(conn):
            seen.append(w)
            if mail:
                assert codes.give(conn, w["app_id"], mail.pop(0))["status"] == "ok"
    return autoapply.Run(conn, None, filler, sleep=sleep, clock=lambda: next(t)).go(), seen


def test_code_is_passed_to_the_waiting_tab(conn):
    i, b, page = _app(conn, 1), _app(conn, 2), Page()
    f = CodeFiller({i: res("needs_code", True, page), b: res("submitted", True)}, [res("submitted", True, page)])
    out, seen = go_with_mail(conn, f, ["A1b2 C3d4"])
    assert f.order == [i, b] and f.codes == ["A1b2C3d4"] and page.closed and _status(conn, i) == ("submitted", None)
    assert seen[0]["company"] == "Co 1" and seen[0]["since"] and seen[0]["tries"] == 0
    assert codes.waiting(conn) == [] and "A1b2" not in str(out)


def test_turned_down_codes_are_asked_for_again_up_to_a_limit(conn, capsys):
    i, page = _app(conn, 1), Page()
    f = CodeFiller({i: res("needs_code", True, page)}, [res("needs_code", True, page)] * 3)
    _, seen = go_with_mail(conn, f, ["AAAA", "BBBB", "CCCC", "DDDD"])
    assert f.codes == ["AAAA", "BBBB", "CCCC"] and [w["tries"] for w in seen] == [0, 1, 2]
    assert _status(conn, i)[0] == "unconfirmed" and f.sent == [i] and page.closed
    err = capsys.readouterr().err
    assert "needs you" in err and "AAAA" not in err


def test_no_code_in_time_stays_unconfirmed(conn):
    i, page = _app(conn, 1), Page()
    go_with_mail(conn, CodeFiller({i: res("needs_code", True, page)}), [])
    assert _status(conn, i)[0] == "unconfirmed" and page.closed and codes.waiting(conn) == []


def test_code_is_not_entered_once_withdrawn(conn):
    i, page = _app(conn, 1), Page()
    f = CodeFiller({i: res("needs_code", True, page)})
    t = iter(range(0, 10_000, 3))

    def sleep(_):
        codes.give(conn, i, "A1b2C3d4")
        apply.withdraw(conn, i)
    autoapply.Run(conn, None, f, sleep=sleep, clock=lambda: next(t)).go()
    assert f.codes == [] and page.closed and _status(conn, i)[0] == "withdrawn"


def test_code_step_behind_a_bot_check(conn):
    i, page = _app(conn, 1), Page()
    f = CodeFiller({i: res("bot_check", True, page)}, [res("submitted", True, page)])
    go_with_mail(conn, f, ["A1b2C3d4"])
    assert f.codes == ["A1b2C3d4"] and _status(conn, i)[0] == "submitted"


def test_code_step_after_a_check_cleared_in_the_same_tab(conn):
    i, page = _app(conn, 1), Page()
    f = CodeFiller({i: res("bot_check", page=page)}, [res("submitted", True, page)], resumed=[res("filled", page=page)])
    f.same_tab = res("needs_code", True, page)
    go_with_mail(conn, f, ["A1b2C3d4"])                 # enter_code checks that the tab is still open
    assert f.sent == [i] and f.codes == ["A1b2C3d4"] and _status(conn, i)[0] == "submitted"


def test_give_checks_the_request(conn, tmp_path, capsys):
    i = _app(conn, 1)
    assert codes.give(conn, i, "A1b2C3d4")["status"] == "not_waiting"
    codes.ask(conn, i)
    assert codes.give(conn, i, "<b>12345678</b>")["status"] == "bad_code"
    db_args = ["--db", str(tmp_path / "t.db")]
    assert codes.main(["waiting", *db_args]) == 0 and codes.main(["give", "--app", str(i), "--code", "A1b2C3d4", *db_args]) == 0
    assert "A1b2" not in capsys.readouterr().out
    assert codes.give(conn, i, "ZZZZZZZZ")["status"] == "not_waiting"           # the first one counts
    assert codes.take(conn, i) == "A1b2C3d4" and codes.take(conn, i) is None


# --- switches and preparation ----------------------------------------------------------------------

def test_off_means_off(conn, cfg):
    i = _app(conn, 1)
    cfg["enabled"] = False
    assert autoapply.run(conn) == {"status": "off"}
    cfg.update(enabled=True, channels=[])
    assert autoapply.run(conn) == {"status": "ok", "applications": []} and _status(conn, i)[0] == "ready"


def test_prepare_sorts_the_line(conn, monkeypatch):
    tailor, agents, done, missing, no_pdf, closed, odd, blocked = (_app(conn, n, ready=False, resume=n > 0) for n in range(8))
    ok = {"status": "ok", "left": {"matcher": 0, "writer": 0}}
    resolved = {agents: {"status": "ok", "left": {"matcher": 0, "writer": 2}}, done: ok, missing: ok, no_pdf: ok,
                closed: {"status": "closed"}, odd: {"status": "schema_changed"}, blocked: {"status": "blocked"}}
    finished = {done: {"status": "ready"}, missing: {"status": "missing", "questions": [{"answer_id": "address"}]},
                no_pdf: {"status": "missing", "questions": [{"answer_id": "resume"}]}, closed: {"status": "closed"}}
    monkeypatch.setattr(answers, "resolve", lambda conn, i, read=None: resolved[i])
    monkeypatch.setattr(answers, "finish", lambda conn, i: finished[i])
    out = autoapply.prepare(conn)
    assert out["needs"] == {"tailor": [{"app_id": tailor, "post_id": db.post_id("greenhouse", "0")}], "writer": [agents]}
    assert [_status(conn, i) for i in (tailor, agents, done, missing, no_pdf, closed, odd, blocked)] == [
        ("queued", None), ("queued", None), ("ready", None), ("parked", "missing_answer"), ("parked", "no_resume"), ("closed", None),
        ("parked", "fill_failed"), ("queued", None)]
    finished[agents] = {"status": "ready"}
    assert autoapply.settle(conn, [agents]) == {"status": "ok", "ready": 1}


def test_retry_puts_answered_applications_back(conn, monkeypatch):
    i = _app(conn, 1)
    apply.park(conn, i, "missing_answer")
    monkeypatch.setattr(answers, "import_answers", lambda: {"status": "ok", "imported": 1, "applications": [i, 99]})
    assert autoapply.retry(conn) == {"status": "ok", "imported": 1, "back_in_line": [i]} and _status(conn, i) == ("queued", None)
