"""elastic_match.mail: new messages matched to applications. Subjects follow Greenhouse's real one, with made-up employers."""
import io
import json
import sys

import pytest

from elastic_match import apply, db, mail

GH = "no-reply@us.greenhouse-mail.io"
SENT, LATER = "2026-12-19T10:00:00+00:00", "2026-12-19T10:00:30Z"


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "t.db")
    yield c
    c.close()


def app(conn, n, company="Acme", title="Engineer II, Web (New Labs)", status="unconfirmed"):
    db.upsert_post(conn, "greenhouse", str(n), {"company": company, "title": title, "url": f"https://x/{n}", "ats": "greenhouse"},
                   run_id="r", profile="p")
    i = apply.queue(conn, db.post_id("greenhouse", str(n)))["app_id"]
    conn.execute("UPDATE applications SET status = ?, attempted_at = ? WHERE id = ?", (status, SENT, i))
    conn.commit()
    return i


def msg(subject, sender=GH, date=LATER, id="m1"):
    return {"id": id, "sender": sender, "subject": subject, "date": date}


def received(title="Engineer II, Web (New Labs)", company="Acme", **kw):
    return msg(f"We’ve received your application for {title} at {company}", **kw)


def status(conn, i):
    return conn.execute("SELECT status FROM applications WHERE id = ?", (i,)).fetchone()[0]


def test_confirmation_settles_an_unconfirmed_application(conn):
    i = app(conn, 1)
    assert mail.sort(conn, [received()]) == {"status": "ok", "confirmed": [{"app_id": i, "changed": True}], "read": [], "other": []}
    a = conn.execute("SELECT * FROM applications").fetchone()
    assert (a["status"], a["submitted_at"], a["evidence"]) == ("submitted", SENT, "mail:m1")
    assert mail.sort(conn, [received()])["confirmed"] == [{"app_id": i, "changed": False}]      # again changes nothing


@pytest.mark.parametrize("m", [
    msg("Thank you for applying to Engineer II, Web (New Labs) at Acme"),       # could be a rejection
    received(title="Engineer III"),                                             # another job there
    received(sender="no-reply@greenhouse-mail.io.evil.example"),                # not the site
    received(date="2026-12-18T10:00:00Z"),                                      # from before it was sent
    msg("Next steps", sender="Jo <jo@acme.com>"),                               # a recruiter
])
def test_anything_less_certain_is_left_to_read(conn, m):
    i = app(conn, 1)
    out = mail.sort(conn, [m])
    assert out["confirmed"] == [] and out["read"] == [{"id": "m1", "app_ids": [i]}] and status(conn, i) == "unconfirmed"


def test_unsent_application_is_not_marked_submitted(conn):
    i = app(conn, 1, status="parked")
    assert mail.sort(conn, [received()])["read"] == [{"id": "m1", "app_ids": [i]}] and status(conn, i) == "parked"


def test_the_longest_title_wins_and_equals_are_left(conn):
    short, long = app(conn, 1, title="Engineer"), app(conn, 2, title="Engineer II")
    assert mail.sort(conn, [received(title="Engineer II")])["confirmed"] == [{"app_id": long, "changed": True}]
    twin = app(conn, 3, title="Engineer")
    assert mail.sort(conn, [received(title="Engineer")])["read"] == [{"id": "m1", "app_ids": [short, twin]}]
    assert status(conn, short) == status(conn, twin) == "unconfirmed"


def test_codes_recorded_and_unrelated_mail(conn):
    i = app(conn, 1, status="submitted")
    reply = msg("Your application at Acme", id="m2")
    assert mail.sort(conn, [reply])["read"] == [{"id": "m2", "app_ids": [i]}]
    apply.outcome(conn, i, "rejected", note="mail:m2", source="email")
    out = mail.sort(conn, [msg("Security code for your application to Acme"), reply, msg("Security alert", "a@google.com", id="m3"),
                           msg("Your application to Nowhere", id="m4")])
    assert out == {"status": "ok", "confirmed": [], "read": [{"id": "m4", "app_ids": []}], "other": ["m3"]}


def test_cli_prints_no_mail_content(conn, tmp_path, monkeypatch, capsys):
    app(conn, 1)
    args = ["sort", "--db", str(tmp_path / "t.db")]

    def run(text):
        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(text.encode()), encoding="utf-8"))
        return mail.main(args), capsys.readouterr().out
    code, out = run(json.dumps([received()]))
    assert code == 0 and "Acme" not in out and "greenhouse" not in out
    for bad in ("not json", "{}", '[{"id": "m1"}]', json.dumps([received(date="soon")])):
        assert run(bad)[0] == 1
