"""elastic_match.submit: filling, checking and submitting, in headless Chromium against local pages that behave
like the two sites' widgets (tests/fixtures/pages). Every request is answered here: nothing reaches a real site.
"""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from elastic_match import db, submit
from elastic_match.forms import Form, Option, Question as Q

PAGES = Path(__file__).parent / "fixtures" / "pages"
URL = {"greenhouse": "https://job-boards.greenhouse.io/acme/jobs/1", "ashby": "https://jobs.ashbyhq.com/acme/1/application"}
FAST = submit.Limits(load=3, ready=1, field=1.5, options=0.6, upload=3, quiet=0.1, save=2, button=1, outcome=1.2,
                     challenge=0.6, poll=0.03, key=0)
SHORT = ("first_name", "email", "resume", "_systemfield_name", "_systemfield_email", "_systemfield_resume")


def opts(*labels):
    return tuple(Option(str(i), x) for i, x in enumerate(labels, 1))


QUESTIONS = {
    "greenhouse": (
        Q("first_name", "First Name", "text", True), Q("email", "Email", "email", True), Q("phone", "Phone", "phone", True),
        Q("candidate-location", "Location (City)", "location", True), Q("resume", "Resume/CV", "file", True),
        Q("cover_letter", "Cover Letter", "file"), Q("question_1", "Website", "url"),
        Q("question_2", "Why us?", "textarea", True), Q("question_3", "Years", "number"),
        Q("question_4", "Time zone", "select", True, opts("Pacific Time", "Eastern Time")),
        Q("question_5", "Sponsorship?", "boolean", True),
        Q("question_6[]", "Offices", "multiselect", False, opts("Vancouver", "Toronto", "Remote")),
        Q("question_7[]", "AI guidelines", "multiselect", True, opts("Acknowledge/Confirm", "Ask me later"))),
    "ashby": (
        Q("_systemfield_name", "Name", "text", True), Q("_systemfield_email", "Email", "email", True),
        Q("p-phone", "Phone", "phone", True), Q("_systemfield_resume", "Resume", "file", True),
        Q("p-title", "Recent Job Title", "text"), Q("p-loc", "Location", "location", True),
        Q("p-auth", "Authorized?", "boolean", True),
        Q("p-edu", "Education", "select", True, opts("High School", "Bachelors ", "Masters")),
        Q("p-teams", "Teams", "multiselect", True, opts("Web", "Data", "Infra")),
        Q("p-lang", "Language", "select", True, opts("Python", "Go")),
        Q("p-site", "Work site", "select", True, opts("Vancouver office", "Remote")),
        Q("p-date", "Start date", "date", True), Q("p-why", "Why us?", "textarea", True)),
}
ANSWERS = {
    "greenhouse": {"first_name": "Robin", "email": "robin@mail.example", "phone": "+16045550123",
                   "candidate-location": "Vancouver, BC", "resume": "data/cv.pdf", "cover_letter": None,
                   "question_1": "https://robin.example", "question_2": "Line one.\n\nLine two.", "question_3": "12",
                   "question_4": "1", "question_5": False, "question_6[]": ["1", "3"], "question_7[]": ["1"]},
    "ashby": {"_systemfield_name": "Robin Sample", "_systemfield_email": "robin@mail.example", "p-phone": "+16045550123",
              "_systemfield_resume": "data/cv.pdf", "p-title": None, "p-loc": "Vancouver, BC", "p-auth": False,
              "p-edu": "2", "p-teams": ["1", "3"], "p-lang": "2", "p-site": "1", "p-date": "2027-01-05",
              "p-why": "Line one.\n\nLine two."},
}
BOTH = pytest.mark.parametrize("ats", ["greenhouse", "ashby"])


@pytest.fixture(scope="module")
def browser():
    api = pytest.importorskip("playwright.sync_api")
    with api.sync_playwright() as pw:
        try:
            b = pw.chromium.launch()
        except api.Error as e:
            if "Executable doesn't exist" in str(e):
                pytest.skip("Chromium isn't installed")
            raise
        yield b
        b.close()


@pytest.fixture
def site(browser, tmp_path, monkeypatch):
    """A context whose whole internet is the local pages, plus counters for what the filler did."""
    ctx = browser.new_context()
    s = SimpleNamespace(context=ctx, root=tmp_path, clicks=[], landed=[], calls=[], loads=[], drop_confirmation=False)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "cv.pdf").write_bytes(b"%PDF-1.4 sample")

    def serve(route):
        r, url = route.request, route.request.url
        if url.endswith("/common.js"):
            return route.fulfill(path=PAGES / "common.js", content_type="text/javascript")
        if url.endswith("/presigned_fields"):
            return route.fulfill(json={})
        if "/api/submit" in url:
            if "mode=crash" in url:
                try:
                    r.frame.page.goto("chrome://crash")
                except Exception:  # noqa: BLE001 - the crash itself
                    pass
            if "mode=close" in url:
                r.frame.page.close()
            if any(f"mode={m}" in url for m in ("hang", "crash", "close")):
                return None                                  # never answered
            return route.fulfill(json={})
        if "/confirmation" in url:
            if s.drop_confirmation:
                return route.abort()
            return route.fulfill(content_type="text/html",
                                 body='<div class="confirmation"><div class="confirmation__content">Thank you</div></div>')
        for ats, page in URL.items():
            if url.startswith(page):
                s.loads.append(url)
                return route.fulfill(path=PAGES / f"{ats}.html", content_type="text/html; charset=utf-8",
                                     status=403 if "mode=blocked" in url else 200)
        if r.resource_type == "document":                    # the CAPTCHA frames
            return route.fulfill(content_type="text/html", body="<p>check</p>")
        return route.abort()

    ctx.route("**/*", serve)
    ctx.expose_function("clicked", lambda: s.landed.append(1))
    real = submit._click

    def click(button, lim):
        s.clicks.append(1)
        real(button, lim)

    def before():
        s.calls.append(len(s.clicks))
        return True

    monkeypatch.setattr(submit, "_click", click)
    s.before = before
    yield s
    ctx.close()


def form(ats, mode="ok", only=None, questions=()):
    """Every question, or with `only` the three basic ones plus those: quicker, for tests about something else."""
    qs = tuple(q for q in QUESTIONS[ats] if only is None or q.id in (*SHORT, *only))
    qs = tuple(next((n for n in questions if n.id == q.id), q) for q in qs)
    short = "" if only is None else f"&short={','.join(only)}"
    return Form("open", ats, f"{URL[ats]}?mode={mode}{short}", qs + tuple(n for n in questions if n.id not in {q.id for q in qs}))


def answers(f, **changes):
    return {q.id: ANSWERS[f.ats][q.id] for q in f.questions if q.id in ANSWERS[f.ats]} | changes


def do_fill(site, ats, mode="ok", only=None, questions=(), **changes):
    page, f = site.context.new_page(), form(ats, mode, only, questions)
    return page, f, submit.fill(page, f, answers(f, **changes), shots=site.root / "shots", limits=FAST, root=site.root)


def do_submit(site, ats, mode="ok"):
    page, f, r = do_fill(site, ats, mode, only=())
    assert r.status == "filled", r
    return page, f, submit.submit(page, f, before_click=site.before, shots=site.root / "shots", limits=FAST)


def value(page, f, qid):
    return submit.read(*submit.find(page, f, qid))


# --- fill ---------------------------------------------------------------------------------------

def test_fill_every_type_greenhouse(site):
    page, f, r = do_fill(site, "greenhouse")
    assert (r.status, r.questions, r.note, r.clicked) == ("filled", (), "", False)
    assert Path(r.screenshot).is_file()
    got = {q.id: value(page, f, q.id) for q in f.questions}
    assert got["candidate-location"] == ["Vancouver, British Columbia, Canada"] == [page.evaluate("window.place")]
    assert got["question_4"] == ["Pacific Time"]               # exact label, not "Pacific Time (no DST)"
    assert got["question_5"] == ["No"] and got["question_6[]"] == ["Vancouver", "Remote"]
    assert got["question_7[]"] == ["Acknowledge/Confirm"]
    assert [x.strip() for x in got["resume"]] == ["cv.pdf"] and got["cover_letter"] == []
    assert got["question_2"] == "Line one.\n\nLine two." and got["question_3"] == "12"
    assert value(page, f, "country") == ["Canada"]             # set by the phone widget from the number
    assert site.clicks == [] and page.evaluate("window.clicks") == 0


def test_greenhouse_file_waits_for_the_upload_keys(site):
    page, f, r = do_fill(site, "greenhouse", only=())
    assert r.status == "filled" and "uploadFile" not in page.inner_text("body")      # never attached too early


def test_fill_every_type_ashby(site):
    page, f, r = do_fill(site, "ashby")
    assert (r.status, r.note) == ("filled", "")
    got = {q.id: value(page, f, q.id) for q in f.questions}
    assert got["_systemfield_name"] == "Robin Sample"          # the resume parser had written over it
    assert got["p-title"] == ""                                # and filled this one, which has no answer
    assert got["p-loc"] == "Vancouver, British Columbia, Canada" and got["p-site"] == "Vancouver office"
    assert got["p-auth"] == ["No"] and got["p-edu"] == ["Bachelors"] and got["p-teams"] == ["Web", "Infra"]
    assert got["p-lang"] == ["Go"] and got["p-date"] == "01/05/2027" and got["_systemfield_resume"] == ["cv.pdf"]
    assert page.evaluate("window.clicks") == 0


def test_country_answer_matches_label_without_dial_code(site):
    qs = [Q("country", "Country", "select", True, opts("Canada", "United States"))]
    page, f, r = do_fill(site, "greenhouse", only=("country", "phone"), questions=qs, country="1")
    assert r.status == "filled" and value(page, f, "country") in (["Canada"], ["Canada +1"])


def test_phone_needs_its_dial_code(site):
    assert do_fill(site, "greenhouse", "national", only=("country", "phone"))[2].status == "filled"     # the field then shows 604..., beside Canada
    r = do_fill(site, "greenhouse", only=("country", "phone"), phone="6045550123")[2]   # the page can't tell the country
    assert r.status == "failed" and r.questions == ("country",)


def test_ashby_value_changed_late_is_written_again(site):
    page, f, r = do_fill(site, "ashby", "late", only=("p-why",))
    assert r.status == "filled" and value(page, f, "_systemfield_email") == "robin@mail.example"


@pytest.mark.parametrize("mode, qid", [("cut", "question_3"), ("flip", "question_5")])
def test_read_back_mismatch(site, mode, qid):
    r = do_fill(site, "greenhouse", mode, only=(qid,))[2]
    assert (r.status, r.note) == ("failed", f"page shows something else: {qid}") and r.questions == (qid,)
    assert Path(r.screenshot).is_file()


@BOTH
def test_missing_field_is_failed(site, ats):
    r = do_fill(site, ats, only=(), questions=[Q("question_99", "Gone", "text")], question_99="private words")[2]
    assert (r.status, r.questions, r.note) == ("failed", ("question_99",), "no field on the page: question_99")


@BOTH
def test_required_field_the_form_didnt_list(site, ats):
    new = {"greenhouse": "question_new", "ashby": "p-new"}[ats]
    r = do_fill(site, ats, "extra", only=(new,))[2]
    assert r.status == "failed" and r.questions == (new,)


@pytest.mark.parametrize("ats, qid, label", [("greenhouse", "question_4", "Pacific"), ("ashby", "p-edu", "Bachelor"),
                                             ("ashby", "p-lang", "Rust"), ("ashby", "p-site", "Vancouver")])
def test_option_must_match_exactly(site, ats, qid, label):
    r = do_fill(site, ats, only=(qid,), questions=[Q(qid, "Question", "select", True, opts(label))], **{qid: "1"})[2]
    assert r.status == "failed" and r.questions == (qid,) and r.note == f"no matching option: {qid}"


def test_ambiguous_location_is_failed(site):
    r = do_fill(site, "greenhouse", only=("candidate-location",), **{"candidate-location": "Vancouver"})[2]
    assert r.status == "failed" and r.questions == ("candidate-location",)


def test_problems_found_before_opening_the_page(site):
    assert do_fill(site, "greenhouse", email=None)[2].questions == ("email",)
    assert do_fill(site, "greenhouse", resume="data/none.pdf")[2].note == "file not found: resume"
    assert do_fill(site, "greenhouse", question_4="77")[2].note == "not one of the options: question_4"
    assert do_fill(site, "greenhouse", question_0="x")[2].questions == ("question_0",)
    assert site.loads == []


def test_no_form_on_the_page(site):
    r = submit.fill(site.context.new_page(), form("ashby", "gone"), ANSWERS["ashby"], root=site.root,
                    limits=submit.Limits(load=0.2, poll=0.03))
    assert (r.status, r.note) == ("failed", "no form on the page")


def test_same_place():
    assert submit.same_place("Montreal, QC", "Montréal, Quebec, Canada")
    assert submit.same_place("Toronto, ON, CA", "Toronto, Ontario, Canada")
    assert not submit.same_place("Vancouver, BC", "Vancouver, Washington, United States")
    assert not submit.same_place("Vancouver, BC", "North Vancouver, British Columbia, Canada")


# --- submit -----------------------------------------------------------------------------------------

@BOTH
def test_submitted(site, ats):
    _, _, r = do_submit(site, ats)
    assert (r.status, r.clicked) == ("submitted", True) and Path(r.screenshot).name == "submitted.png"
    assert site.calls == [0] and len(site.clicks) == len(site.landed) == 1      # before_click, then one click


@pytest.mark.parametrize("ats, mode, status, words", [
    ("greenhouse", "invalid", "failed", "[...] is not a valid email"),
    ("ashby", "invalid", "failed", "Missing entry for required field: Email"),
    ("ashby", "limit", "failed", "application limit"),
    ("ashby", "saving", "failed", "still saving"),
    ("greenhouse", "hang", "unconfirmed", "no confirmation in time"),
    ("ashby", "hang", "unconfirmed", "no confirmation in time"),
    ("greenhouse", "silent", "unconfirmed", "no confirmation in time"),
    ("greenhouse", "failure", "unconfirmed", "Something went wrong"),
    ("ashby", "failure", "unconfirmed", "network connection"),
    ("greenhouse", "close", "unconfirmed", "closed or crashed"),
    ("ashby", "crash", "unconfirmed", "closed or crashed"),
    ("greenhouse", "captcha", "bot_check", "CAPTCHA"),
    ("ashby", "captcha", "bot_check", "CAPTCHA"),
    ("greenhouse", "code", "needs_code", "security code"),
    ("ashby", "challenge_stays", "bot_check", "recaptcha after the click"),
    ("greenhouse", "challenge_clears", "submitted", ""),
])
def test_outcomes_after_exactly_one_click(site, ats, mode, status, words):
    page, f, r = do_submit(site, ats, mode)
    assert r.status == status and words in r.note and r.clicked, r
    assert "robin" not in r.note.lower()
    assert r.questions == {("greenhouse", "invalid"): ("email",), ("ashby", "invalid"): ("_systemfield_email",)}.get((ats, mode), ())
    assert len(site.clicks) == len(site.landed) == len(site.calls) == 1
    again = submit.submit(page, f, before_click=site.before, limits=FAST)        # a second call never clicks
    assert again.status == "unconfirmed" and len(site.clicks) == len(site.calls) == 1


def test_navigation_error_after_the_click(site):
    """The application went through, but its confirmation page never came."""
    site.drop_confirmation = True
    r = do_submit(site, "greenhouse")[2]
    assert r.status == "unconfirmed" and len(site.clicks) == 1


def test_error_while_watching_is_unconfirmed(site, monkeypatch):
    monkeypatch.setattr(submit, "_outcome", lambda *_: 1 / 0)
    r = do_submit(site, "greenhouse")[2]
    assert (r.status, r.note) == ("unconfirmed", "ZeroDivisionError after the click") and len(site.clicks) == 1


def test_before_click_refuses(site):
    page, f, _ = do_fill(site, "greenhouse", only=())
    r = submit.submit(page, f, before_click=lambda: None, limits=FAST)
    assert (r.status, r.clicked) == ("failed", False) and site.clicks == [] and page.evaluate("window.clicks") == 0


# --- the emailed code ---------------------------------------------------------------------------------

def give(site, page, f, code):
    return submit.enter_code(page, f, code, shots=site.root / "shots", limits=FAST)


@pytest.mark.parametrize("mode, clicks", [("code", 2), ("code_one", 2), ("code_auto", 1)])     # auto: the page sends it itself
def test_code_is_entered_and_sent_once(site, mode, clicks):
    page, f, _ = do_submit(site, "greenhouse", mode)
    assert submit.resume_after_check(page, f, limits=FAST).status == "needs_code"      # looking never clicks
    r = give(site, page, f, "A1b2C3d4")
    assert (r.status, r.clicked) == ("submitted", True), r
    assert len(site.clicks) == clicks and len(site.landed) == 2 and len(site.calls) == 1
    assert give(site, page, f, "A1b2C3d4").status == "submitted" and len(site.clicks) == clicks   # nothing left to click


@pytest.mark.parametrize("mode", ["code", "code_auto"])
def test_wrong_code_asks_again(site, mode):
    page, f, _ = do_submit(site, "greenhouse", mode)
    r = give(site, page, f, "XXXXXXXX")
    assert r.status == "needs_code" and "didn't take" in r.note and "XXXX" not in r.note and len(site.landed) == 2
    r = give(site, page, f, "short")
    assert r.status == "needs_code" and "doesn't fit" in r.note and len(site.landed) == 2
    if mode == "code":
        assert give(site, page, f, "A1b2C3d4").status == "submitted" and len(site.landed) == 3


def test_code_without_an_answer_is_unconfirmed(site):
    page, f, _ = do_submit(site, "greenhouse", "code_silent")
    assert give(site, page, f, "A1b2C3d4").status == "unconfirmed" and len(site.landed) == 2


def test_code_needs_a_tab_that_was_submitted(site):
    page, f, _ = do_fill(site, "greenhouse", "code", only=())
    assert give(site, page, f, "A1b2C3d4").status == "unconfirmed" and site.clicks == site.landed == []


# --- bot checks ---------------------------------------------------------------------------------------

def test_badge_and_hidden_frames_are_no_challenge(site):
    page, _, r = do_fill(site, "greenhouse", only=())
    assert sum("recaptcha" in f.url for f in page.frames) == 2
    assert r.status == "filled" and submit.challenge(page) is None
    page.evaluate("showChallenge(true)")
    assert submit.challenge(page) == "recaptcha"


def test_resume_after_check(site):
    page, f, r = do_submit(site, "ashby", "challenge_stays")
    assert r.page is page and not page.is_closed()
    look = lambda: submit.resume_after_check(page, f, limits=FAST).status
    assert look() == "bot_check"
    page.evaluate("showChallenge(false)")                                # cleared, but nothing came of it
    assert look() == "unconfirmed"
    page.evaluate("document.body.append(el('<p class=\"ashby-application-form-success-container\">Success</p>'))")
    assert look() == "submitted"
    page.close()
    assert look() == "unconfirmed" and len(site.clicks) == 1


def test_resume_before_the_click(site):
    page, f, r = do_fill(site, "greenhouse", "blocked_stays", only=())
    assert r.status == submit.resume_after_check(page, f, limits=FAST).status == "bot_check"
    page.evaluate("document.title = 'Developer'; draw()")
    r = submit.resume_after_check(page, f, limits=FAST)
    assert (r.status, r.clicked) == ("failed", False) and "run it again" in r.note


def test_resume_a_filled_form_goes_on_in_its_tab(site):
    page, f, r = do_submit(site, "greenhouse", "turnstile_stays")
    assert (r.status, r.clicked, site.calls) == ("bot_check", False, [])
    page.evaluate("$('[name=cf-turnstile-response]').value = 'token'; $('button[type=submit]').disabled = false")
    assert submit.resume_after_check(page, f, limits=FAST).status == "filled"
    assert submit.submit(page, f, before_click=site.before, limits=FAST).status == "submitted" and len(site.clicks) == 1


# --- one application from SQLite -------------------------------------------------------------------------

@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "LOGS", tmp_path / "logs")
    c = db.connect(tmp_path / "t.db")
    yield c
    c.close()


def app(conn, ats, f, **changes):
    db.upsert_post(conn, ats, "1", {"company": "Acme", "title": "Dev", "url": URL[ats], "ats": ats}, run_id="r", profile="p")
    n = conn.execute("INSERT INTO applications (post_id, channel, status, queued_at) VALUES (?, ?, 'ready', ?)",
                     (db.post_id(ats, "1"), ats, db.now())).lastrowid
    conn.execute("INSERT INTO application_forms VALUES (?, ?, ?)", (n, json.dumps(f.as_dict()), db.now()))
    for q, v in answers(f, **changes).items():
        conn.execute("INSERT INTO application_answers (application_id, question_id, label, value, origin, updated_at) "
                     "VALUES (?, ?, ?, ?, ?, ?)",
                     (n, q, q, None if v is None else json.dumps(v), "blank" if v is None else "bank", db.now()))
    conn.commit()
    return n


def run(site, conn, n, **kw):
    return submit.run_one(conn, n, site, limits=FAST, root=site.root, **kw)


def test_run_one_fills_then_submits(site, conn):
    n = app(conn, "greenhouse", form("greenhouse"))
    r = run(site, conn, n, do_submit=False)
    assert r.status == "filled" and site.clicks == [] and not r.page.is_closed()
    assert Path(r.screenshot).parent == site.root / "data" / "applications" / str(n)
    r = run(site, conn, n, do_submit=True, before_click=site.before)
    assert r.status == "submitted" and len(site.clicks) == 1 and len(site.context.pages) == 1   # its tab is closed
    assert conn.execute("SELECT status FROM applications").fetchone()[0] == "ready"             # the caller's job
    assert json.loads(json.dumps(r.as_dict()))["status"] == "submitted"


def test_run_one_refuses(site, conn):
    n = app(conn, "ashby", form("ashby"), **{"p-why": None})
    r = run(site, conn, n, do_submit=True, before_click=site.before)
    assert (r.status, r.questions) == ("failed", ("p-why",))
    assert run(site, conn, 99, do_submit=False).status == "failed"
    with pytest.raises(ValueError):
        run(site, conn, n, do_submit=True)
    for done in submit.DONE:
        conn.execute("UPDATE applications SET status = ?", (done,))
        assert run(site, conn, n, do_submit=True, before_click=site.before).note == f"already {done}"
    assert site.loads == site.clicks == site.calls == []


@pytest.mark.parametrize("ats, mode, status, loads, clicks", [
    ("greenhouse", "blocked_clears", "submitted", 1, 1), ("greenhouse", "turnstile_clears", "submitted", 1, 1),
    ("ashby", "blocked_stays", "bot_check", 2, 0), ("greenhouse", "turnstile_stays", "bot_check", 2, 0),   # one fresh tab
    ("greenhouse", "challenge_stays", "bot_check", 1, 1), ("greenhouse", "code", "needs_code", 1, 1),      # no retry
])
def test_run_one_bot_checks(site, conn, ats, mode, status, loads, clicks):
    r = run(site, conn, app(conn, ats, form(ats, mode, only=())), do_submit=True, before_click=site.before)
    assert (r.status, len(site.loads), len(site.clicks), len(site.calls)) == (status, loads, clicks, clicks), r
    assert r.clicked == bool(clicks)
    if status in ("bot_check", "needs_code"):
        assert site.context.pages == [r.page]                  # only the last tab is left, open for the owner


def test_cli_has_no_submit(capsys):
    with pytest.raises(SystemExit):
        submit.main(["submit", "--app", "1"])
    assert "invalid choice" in capsys.readouterr().err
