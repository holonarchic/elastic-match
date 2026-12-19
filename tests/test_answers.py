"""elastic_match.answers: the bank, code rules, agent exchange, owner round trip. A made-up person throughout."""
import copy
import importlib
import json
from datetime import date
from pathlib import Path

import pytest
import yaml

from elastic_match import answers, brand, db
from elastic_match import normalize as geo
from elastic_match.forms import Form, Option, Question

FORMS = Path(__file__).parent / "fixtures" / "forms"
CLOSED = {"ashby-thumbtack-ff328b", "greenhouse-affirm-cd0510"}
OPEN = sorted(p.stem for p in FORMS.glob("*.json") if p.stem not in CLOSED)
TODAY = date(2026, 12, 18)

B = brand.Brand.model_validate({
    "identity": {"name": "Robin Sample", "public": {
        "email": "robin@example.com", "phone": "555-0142", "city": "Vancouver, BC",
        "links": {"linkedin": "https://linkedin.com/in/example", "github": "https://github.com/example"}}},
    "roles": [{"id": "role-now", "employer": "Example Bank", "title": "Developer", "start": "2025-06", "current": True,
               "bullets": [{"id": "role-now.b1", "text": "Designed and maintained several REST APIs"}]},
              {"id": "role-old", "employer": "Example Consulting", "title": "Junior Developer", "start": "2023-01", "end": "2025-05"}],
    "education": [{"id": "edu-bsc", "institution": "Example University", "degree": "BSc", "field": "Computer Science",
                   "start": "2019-09", "end": "2023-05"}]})

# Made-up answers, different in every way that matters between the two countries.
FILLED = {
    "legal-first-name": "Robin", "legal-last-name": "Sample", "legal-name": "Robin Sample", "preferred-name": "Rob",
    "pronouns": "they/them", "address": "1 Example Street, Vancouver, BC", "home-area": ["Metro Vancouver", "Greater Vancouver"],
    "time-zone": "Pacific Time", "work-from": "Vancouver, British Columbia", "work-country": "Canada",
    "relocation": {"CA": True, "US": False}, "on-site": True, "travel": {"CA": True, "US": True}, "core-hours-pacific": True,
    "work-authorization": {"CA": True, "US": False}, "work-authorization-now": {"CA": True, "US": False},
    "sponsorship": {"CA": False, "US": True}, "visa-support": {"US": True},
    "work-status": {"CA": "permanent resident", "US": "none"}, "citizenship": ["France"],
    "security-clearance": {"CA": "none", "US": "none"}, "security-clearance-willing": {"CA": True, "US": False},
    "previously-employed": False, "relative-employed": False, "competitor": False, "non-compete": False,
    "notice-period": "2 weeks", "earliest-start": "3 weeks", "pay-expectation": {"CA": "100,000 CAD", "US": "100,000 USD"},
    "pay-minimum": {"CA": 90000, "US": 90000}, "how-heard": ["LinkedIn"], "interview-language": ["Kotlin", "Python"],
    "work-interests": ["Internal tools"], "ai-interview-policy": True, "interview-recording": True,
    "interview-recording-other-uses": False, "graduation-date": "2023-05-25"}


def bank(**changes) -> answers.Bank:
    """The shipped template with the made-up answers; None empties an entry."""
    raw = yaml.safe_load(answers.TEMPLATE.read_text(encoding="utf-8"))
    for e in raw["answers"]:
        v = copy.deepcopy({**FILLED, **{k.replace("_", "-"): x for k, x in changes.items()}}.get(e["id"]))
        if "by_country" in e:
            e["by_country"] = v or {c: None for c in e["by_country"]}
        else:
            e["value"] = v
    raw["settings"]["write_optional"] = changes.get("write_optional", False)
    raw["answers"] += changes.get("extra", [])
    return answers.Bank.model_validate(raw)


def payload(name) -> dict:
    return json.loads((FORMS / f"{name}.json").read_text(encoding="utf-8"))


def form(name) -> Form:
    d = payload(name)
    return importlib.import_module(f"elastic_match.forms.{d['ats']}").parse(d["payload"], url=d["url"])


def post(company="Acme", where=("Vancouver, BC",), remote=(), **more) -> dict:
    locs = geo.parse_locations(list(where))["locations"]
    return {"company": company, "title": "Developer", "location_raw": "; ".join(where), "locations": json.dumps(locs),
            "remote_scope": json.dumps(list(remote)), "country": locs[0]["country"] if locs else None, **more}


def post_of(name) -> dict:
    """A posts row for a saved form. Ashby's form JSON has no location, so those get a Canadian one."""
    d = payload(name)
    where = (d["payload"].get("location") or {}).get("name") or "Remote Canada" if d["ats"] == "greenhouse" else "Vancouver, BC"
    geo_ = geo.parse_locations([where])
    return post(d["board_key"], (where,), sorted(geo_["remote_countries"]), ats=d["ats"], board_key=d["board_key"], url=d["url"],
                apply_url=d["url"], description_text="Build things.")


def facts(b=None, p=None, br=B) -> answers.Facts:
    return answers.Facts(br, b or bank(), p or post(), resume="data/resumes/x/resume.pdf", today=TODAY)


def facts_of(name, b=None) -> answers.Facts:
    return facts(b, post_of(name))


def ask(label, type="boolean", options=(), required=True, f=None, **more):
    """Settle one question: (state, answer as the option labels or the value, answer ID)."""
    q = Question("q", label, type, required, tuple(Option(str(n), o) for n, o in enumerate(options)), **more)
    r = (f or facts()).settle(q)
    names = {o.value: o.label for o in q.options}
    v = [names[x] for x in r.value] if isinstance(r.value, list) else names.get(r.value, r.value) if options else r.value
    return r.state, v, r.ref


YN = ("Yes", "No")


# --- the bank --------------------------------------------------------------------------------

def test_template_is_valid_and_holds_no_answers():
    res = answers.check(answers.TEMPLATE)
    assert res["status"] == "ok" and res["filled"] == 0 and "not_in_bank" not in res
    assert {"work-authorization.CA", "work-authorization.US", "sponsorship.CA", "work-status.US", "visa-support.US",
            "citizenship"} <= set(res["unfilled"])
    assert answers.load_bank(answers.TEMPLATE).settings.write_optional is False


@pytest.mark.parametrize("entry, says", [
    ({"id": "a", "kind": "yes-no", "value": "maybe"}, "yes or no"),
    ({"id": "a", "value": False}, "quotes"),
    ({"id": "a", "kind": "date", "value": "May 2023"}, "YYYY-MM-DD"),
    ({"id": "a", "by_country": {"Canada": "x"}}, "two-letter"),
    ({"id": "a", "value": "x", "by_country": {"CA": "x"}}, "not both"),
    ({"id": "a", "covers": ["re:("]}, "bad pattern"),
    ({"id": "a", "answer": "x"}, "Extra inputs"),
])
def test_check_reports_bad_entries(tmp_path, entry, says):
    f = tmp_path / "answers.yaml"
    f.write_text(yaml.safe_dump({"answers": [entry]}), encoding="utf-8")
    res = answers.check(f)
    assert res["status"] == "invalid" and says in " ".join(res["errors"])


def test_unfilled_entry_is_no_answer():
    assert ask("What is your notice period?", "text", f=facts(bank(notice_period=None))) == ("unfilled", None, "notice-period")


# --- option matching -------------------------------------------------------------------------

def test_yes_is_ambiguous_next_to_a_longer_yes():
    q = "Do you have a relative that works at Acme?"
    assert ask(q, "select", YN) == ("answer", "No", "relative-employed")
    assert ask(q, "select", ("Yes", "No", "No, but a friend does"))[0] == "unsure"


def test_statement_options_need_a_single_denial():
    q = "Have you previously been employed at Acme?"
    assert ask(q, "select", ("I have not been employed at Acme", "I was an employee", "I was an intern"))[1].startswith("I have not")
    assert ask(q, "select", ("I was never employed", "I was not an employee but a contractor", "I was"))[0] == "unsure"


def test_previously_employed_follows_the_brand_over_the_bank():
    f = facts(p=post("Example Bank"))
    assert ask("Have you ever worked for Example Bank?", f=f) == ("answer", True, "role-now")
    assert ask("Have you ever worked for Example Bank Group?", f=facts(p=post("Example Bank Group")))[0] == "unsure"


def test_past_employment_comes_from_the_brand_when_the_bank_is_silent():
    b = bank(previously_employed=None)
    def said(q, company="Acme Labs"): return ask(q, f=facts(b, post(company)))
    assert said("Have you previously been employed at Acme for any length of time?") == ("answer", False, "brand.roles")
    assert ask("Have you previously been employed at Acme?", "select", ("I have not been employed at Acme", "I was an employee",
               "I was an intern"), f=facts(b)) == ("answer", "I have not been employed at Acme", "brand.roles")
    assert said("Have you previously worked for us?") == ("answer", False, "brand.roles")
    assert said("Have you ever worked for Example Bank?", "Example Bank") == ("answer", True, "role-now")
    assert said("Have you ever worked for Example Bank Group?", "Example Bank Group")[0] == "unsure"
    assert said("Have you ever worked with Kafka?")[0] == "unsure"           # not about the employer


def test_employer_entry_wins_over_the_general_one():
    extra = [{"id": "prev-acme", "kind": "yes-no", "value": True, "employer": "Acme", "covers": ["re:previously worked"]}]
    q = "Have you previously worked here?"
    assert ask(q, f=facts(bank(extra=extra))) == ("answer", True, "prev-acme")
    assert ask(q, f=facts(bank(extra=extra), post("Other Co"))) == ("answer", False, "previously-employed")


def test_names():
    assert ask("First Name", "text")[1] == "Robin"
    three = B.model_copy(update={"identity": B.identity.model_copy(update={"name": "Ana Maria Sample"})})
    assert ask("First Name", "text", f=facts(br=three)) == ("answer", "Robin", "legal-first-name")
    assert ask("Last Name", "text", f=facts(bank(legal_last_name=None), br=three)) == ("unfilled", None, "legal-last-name")


def test_current_employer_needs_a_current_role():
    past = B.model_copy(update={"roles": B.roles[1:]})
    assert ask("Current Company", "text")[1] == "Example Bank"
    assert ask("Current Company", "text", f=facts(br=past))[0] == "unfilled"
    assert ask("Most recent employer", "text", f=facts(br=past))[1] == "Example Consulting"


def test_highest_education_counts_finished_degrees_only():
    ms = brand.Education(id="edu-ms", institution="Example University", degree="MS", start="2025-09", end="2027-05")
    studying = B.model_copy(update={"education": [ms, *B.education]})
    levels = ("High school", "Bachelors", "Masters / Doctorate")
    assert ask("Highest level of education", "select", levels, f=facts(br=studying))[1] == "Bachelors"
    assert ask("Degree", "select", ("Bachelor's Degree", "Master's Degree"), f=facts(br=studying))[1] == "Master's Degree"


def test_places():
    assert ask("Are you based in Canada?")[1] is True
    assert ask("Are you currently located in Ontario?")[1] is False
    assert ask("Do you live in Greater Vancouver?")[1] is True
    assert ask("Do you live in the Lower Mainland?", f=facts(bank(home_area=None)))[0] == "unsure"
    assert ask("Are you willing to commute to our office in Toronto, ON?")[0] == "unsure"   # on-site is about the home area
    assert ask("Are you willing to commute to our office?")[1] is True                       # the post is in Vancouver


def test_optional_follow_up_is_left_blank():
    q = 'If you selected "Location not listed", where do you intend to work from?'
    assert ask(q, "text", required=False)[0] == "unfilled" and ask(q, "text")[1] == "Vancouver, British Columbia"


def test_start_date_counts_from_today_and_is_never_past():
    assert ask("When are you available to work?", "text")[1] == "2027-01-08"
    assert ask("Earliest start date", "date", f=facts(bank(earliest_start="2026-01-01")))[1] == "2026-12-18"


def test_pay_range_is_comfortable_only_when_it_reaches_the_minimum():
    q = "The pay range for this role is $80,000 - ${} CAD. Based on this range, are you comfortable moving forward?"
    assert ask(q.format("110,000"), "select", YN) == ("answer", "Yes", "pay-minimum.CA")
    assert ask(q.format("85,000"), "select", YN)[0] == "unsure"


# --- work eligibility ------------------------------------------------------------------------

CA, US, BOTH = post(where=("Toronto, ON",)), post(where=("Seattle, WA",)), post(where=("Toronto, ON", "Seattle, WA"))


def test_eligibility_is_separate_by_country_and_by_what_is_asked():
    b = bank(work_authorization={"CA": True, "US": True}, work_authorization_now={"CA": True, "US": False})
    f = facts(b, US)
    assert ask("Are you legally authorized to work in the United States?", f=f) == ("answer", True, "work-authorization.US")
    assert ask("Are you currently authorized to work in the US?", f=f) == ("answer", False, "work-authorization-now.US")
    assert ask("Will you now or in the future require sponsorship to work in the US?", f=f) == ("answer", True, "sponsorship.US")
    assert ask("Will you now or in the future require sponsorship to work in Canada?", f=f) == ("answer", False, "sponsorship.CA")
    assert ask("Are you authorized to work in the UK?", f=f) == ("unfilled", None, "work-authorization.GB")


def test_no_country_named_uses_the_posts_location():
    q = "Will you now or in the future require visa sponsorship?"
    assert ask(q, f=facts(p=CA)) == ("answer", False, "sponsorship.CA")
    assert ask(q, f=facts(p=US)) == ("answer", True, "sponsorship.US")
    assert ask(q, f=facts(p=post(where=("Remote",))))[0] == "unsure"                 # no country to go by
    assert ask(q, f=facts(p=post(where=("Remote",), remote=["global"])))[0] == "unsure"


def test_post_in_both_countries_needs_the_same_answer():
    q = "Will you now or in the future require visa sponsorship?"
    assert ask(q, f=facts(p=BOTH))[0] == "unsure"
    assert ask(q, f=facts(bank(sponsorship={"CA": False, "US": False}), BOTH))[:2] == ("answer", False)
    assert ask(q, f=facts(bank(sponsorship={"CA": False, "US": None}), BOTH)) == ("unfilled", None, "sponsorship.US")


@pytest.mark.parametrize("q", [
    "Will you require TN sponsorship?",
    "Do you need a TN visa to work in the United States?",
    "Will you need any employer support for a visa, now or in the future?",
    "Do you require any immigration assistance from the company?",
])
def test_tn_and_employer_support_have_their_own_entry(q):
    assert ask(q, f=facts(bank(visa_support=None), US)) == ("unfilled", None, "visa-support.US")
    f = facts(bank(sponsorship={"CA": False, "US": False}, visa_support={"US": True}), US)
    assert ask(q, f=f) == ("answer", True, "visa-support.US")


def test_authorized_without_sponsorship_needs_both():
    q = "Are you legally authorized to work in Canada without requiring employer-sponsored visa support?"
    assert ask(q)[1] is True
    assert ask(q, f=facts(bank(sponsorship={"CA": True, "US": True})))[1] is False
    assert ask(q, f=facts(bank(sponsorship=None))) == ("unfilled", None, "sponsorship.CA")
    us = "Can you lawfully work in the US without sponsorship?"
    assert ask(us, f=facts(bank(work_authorization={"CA": True, "US": True}, sponsorship={"CA": False, "US": False}), US))[1] is True


def test_yes_with_sponsorship_goes_to_the_matcher():
    assert ask("Are you authorized to work in Canada?", "select", ("Yes", "Yes, with sponsorship", "No"))[0] == "unsure"


def test_status_matches_only_the_same_status():
    q = "What is your work authorization status in Canada?"
    opts = ("Citizen", "Permanent resident", "Open work permit", "Other")
    assert ask(q, "select", opts)[1] == "Permanent resident"
    assert ask(q, "select", opts, f=facts(bank(work_status={"CA": "open work permit", "US": None})))[1] == "Open work permit"
    assert ask(q, "select", ("Citizen or permanent resident", "Work permit"))[0] == "unsure"
    tn = facts(bank(work_status={"CA": "citizen", "US": "TN"}), US)
    us = "What is your work authorization status in the US?"
    assert ask(us, "select", ("US citizen", "Green card", "H-1B", "TN"), f=tn) == ("answer", "TN", "work-status.US")
    assert ask(us, "select", ("US citizen", "Green card", "H-1B", "Other visa"), f=tn)[0] == "unsure"


def test_lawful_work_option_needs_a_lasting_status():
    q, opts = "Eligibility to work in Canada", ("I can lawfully work in Canada", "I do not have a work permit",
                                                "I have an open work permit", "I will need a work permit")
    assert ask(q, "select", opts)[1] == "I can lawfully work in Canada"
    assert ask(q, "select", opts, f=facts(bank(work_status={"CA": "open work permit", "US": None})))[1] == "I have an open work permit"
    assert ask(q, "select", opts, f=facts(bank(work_status={"CA": "my own words", "US": None})))[0] == "unsure"


def test_citizenship_is_its_own_entry():
    assert ask("Are you a citizen of Canada?") == ("answer", False, "citizenship")
    assert ask("Are you a Canadian citizen?", f=facts(bank(citizenship=["Canada"])))[1] is True
    assert ask("Are you a Canadian citizen?", f=facts(bank(citizenship=None))) == ("unfilled", None, "citizenship")
    assert ask("Are you a Canadian citizen or permanent resident?")[0] == "unsure"


def test_eligibility_is_never_neutral():
    f = facts(bank(sponsorship=None))
    for label in ("Do you require sponsorship to work in Canada?", "Do you consent to a background check?"):
        q = Question("q", label, "select", True, (Option("1", "Yes"), Option("2", "Prefer not to say")))
        assert f.neutral(q, None) is None


def test_matcher_cites_only_what_the_question_asks():
    opts = tuple(Option(str(n), o) for n, o in enumerate(("Yes", "Yes, with sponsorship", "No")))
    q = Question("q", "Are you authorized to work here?", "select", True, opts)
    both = bank(work_authorization={"CA": True, "US": True})
    assert facts(both, CA).eligible_refs(q) == {"work-authorization.CA", "sponsorship.CA"}
    assert facts(both, BOTH).eligible_refs(q) == set()                                # sponsorship differs
    assert facts(bank(sponsorship=None), CA).eligible_refs(q) == set()


# --- neutral options, limits -----------------------------------------------------------------

def test_neutral_options():
    f = facts(bank(how_heard=None, pronouns=None))
    q = Question("q", "Pronouns", "select", True, (Option("1", "She/her"), Option("2", "I prefer not to say")))
    assert f.neutral(q, "pronouns") == "2"
    q = Question("q", "How did you hear about us?", "select", True, (Option("1", "LinkedIn"), Option("2", "Other")))
    assert f.neutral(q, "how-heard") == "2"
    q = Question("q", "Degree", "select", True, (Option("1", "BSc"), Option("2", "Other")))
    assert f.neutral(q, None) is None                                                # "Other" would be a claim here


def test_demographic_questions_are_declined_unless_the_owner_answers_the_exact_wording():
    q = "What is your gender?"
    assert ask(q, "select", ("Male", "Decline to answer"))[0] == "unfilled"
    extra = [{"id": "gender", "value": "Male", "covers": [q]}]
    assert ask(q, "select", ("Male", "Decline to answer"), f=facts(bank(extra=extra)))[1] == "Male"


@pytest.mark.parametrize("text, want", [
    ("Tell us in 200 words or less", {"max_words": 200}), ("In under 300 words, tell us", {"max_words": 299}),
    ("Write 100-150 words", {"max_words": 150}), ("Max 1,000 characters", {"max_chars": 1000}),
    ("At least 50 words", {}), ("No more than 80 words", {"max_words": 80}), ("Why us?", {}),
])
def test_limits(text, want):
    assert answers.limits(Question("q", text, "textarea")) == want


# --- the steps, on the saved forms -----------------------------------------------------------

@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(brand, "INVENTORY", tmp_path / "inventory.md")
    c = db.connect(tmp_path / "t.db")
    pdf = tmp_path / "resume.pdf"
    pdf.write_bytes(b"%PDF")
    c.execute("INSERT INTO variants (id, kind, brand_version, schema_version, data, pdf_path, created_at) "
              "VALUES ('v1', 'resume', 'x', 3, '{}', ?, ?)", (str(pdf), db.now()))
    return c


def add(conn, n: int, p: dict, status="queued") -> int:
    f = {k: p.get(k) for k in db.POST_FIELDS if p.get(k) is not None}
    db.upsert_post(conn, p.get("ats") or "greenhouse", str(n), f, run_id=None, profile=None)
    pid = db.post_id(p.get("ats") or "greenhouse", str(n))
    cur = conn.execute("INSERT INTO applications (post_id, resume_variant_id, status, queued_at) VALUES (?, 'v1', ?, ?)",
                       (pid, status, db.now()))
    conn.commit()
    return cur.lastrowid


def run(conn, app, f: Form, b=None):
    return answers.resolve(conn, app, read=lambda post: f, brand=B, bank=b or bank(), today=TODAY)


def rows(conn, app) -> dict:
    return {r["label"]: (json.loads(r["value"]) if r["value"] else None, r["origin"])
            for r in conn.execute("SELECT * FROM application_answers WHERE application_id = ?", (app,))}


MATCHER, WRITER, OWNER = "matcher", "writer", "missing"
LEFT = {   # what a filled bank still leaves, by who gets it; every other form is fully settled
    "ashby-ema-a6b896": {},
    "ashby-quora-77b250": {MATCHER: 2, WRITER: 2},
    "ashby-quora-8327ee": {MATCHER: 2, WRITER: 2},
    "ashby-remarcable-inc-4bd59a": {WRITER: 2},
    "ashby-remarcable-inc-7a3aab": {WRITER: 3},
    "ashby-remarcable-inc-c1029d": {MATCHER: 1, WRITER: 1},
    "greenhouse-mercury-34f1f2": {MATCHER: 1, WRITER: 1},
    "greenhouse-mercury-e3cc84": {MATCHER: 1, WRITER: 1},
    "greenhouse-mercury-f28307": {MATCHER: 1, WRITER: 1},
    "greenhouse-mozilla-49d07d": {MATCHER: 1, WRITER: 1},
}


@pytest.mark.parametrize("name", OPEN)
def test_every_saved_form_resolves_or_says_what_is_left(conn, name):
    app, f = add(conn, 1, post_of(name)), form(name)
    res = run(conn, app, f)
    assert res["status"] == "ok" and res["missing"] == []
    assert {k: v for k, v in res["left"].items() if v} == LEFT.get(name, {})
    assert len(rows(conn, app)) <= res["questions"] == len(f.questions) == sum(res["settled"].values()) + sum(res["left"].values())
    by_id = {q.id: q for q in f.questions}
    for r in conn.execute("SELECT * FROM application_answers WHERE application_id = ?", (app,)):
        q, v = by_id[r["question_id"]], json.loads(r["value"]) if r["value"] else None
        assert (v is None) == (r["origin"] in ("blank", "missing"))
        if v is not None and q.options:                                               # only options the form lists
            assert set(v if q.type == "multiselect" else [v]) <= {o.value for o in q.options}
            assert isinstance(v, list) == (q.type == "multiselect")
        if q.type == "boolean" and v is not None:
            assert isinstance(v, bool)
    end = answers.finish(conn, app, brand=B, bank=bank())
    assert end["status"] == ("missing" if sum(res["left"].values()) else "ready")
    assert len(end.get("questions", [])) == sum(res["left"].values())
    assert conn.execute("SELECT status FROM applications").fetchone()[0] == "queued"


@pytest.mark.parametrize("name", OPEN)
def test_the_empty_template_names_the_entry_behind_each_missing_question(conn, name):
    res = run(conn, add(conn, 1, post_of(name)), form(name), answers.load_bank(answers.TEMPLATE))
    assert res["status"] == "ok" and all(m.get("answer_id") for m in res["missing"])
    eligible = [m for m in res["missing"] if "sponsorship" in m["label"].lower()]
    assert all("." in m["answer_id"] for m in eligible)


def test_closed_form(conn):
    app = add(conn, 1, post_of("greenhouse-affirm-cd0510"))
    assert run(conn, app, form("greenhouse-affirm-cd0510")) == {"status": "closed", "app_id": app}
    assert answers.finish(conn, app, brand=B, bank=bank())["status"] == "closed"


def test_resolve_statuses(conn):
    from elastic_match.sources import Blocked
    assert run(conn, 99, None)["status"] == "not_found"
    sent = add(conn, 1, post_of(OPEN[0]), "submitted")
    assert run(conn, sent, None)["status"] == "bad_state"
    app = add(conn, 2, post_of(OPEN[0]))

    def blocked(post):
        raise Blocked("429")
    assert answers.resolve(conn, app, read=blocked, brand=B, bank=bank())["status"] == "blocked"
    other = add(conn, 3, post(ats="lever"))
    assert answers.resolve(conn, other, brand=B, bank=bank())["status"] == "unsupported"


def test_missing_resume_blocks(conn):
    app = add(conn, 1, post())
    conn.execute("UPDATE applications SET resume_variant_id = NULL")
    res = run(conn, app, Form("open", "greenhouse", "u", (Question("resume", "Resume/CV", "file", True),)))
    assert res["missing"] == [{"question_id": "resume", "label": "Resume/CV", "type": "file", "answer_id": "resume"}]


# --- the agents ------------------------------------------------------------------------------

def test_matcher_round_trip(conn):
    app = add(conn, 1, post_of("ashby-remarcable-inc-c1029d"))
    run(conn, app, form("ashby-remarcable-inc-c1029d"))
    got = answers.pull(conn, "matcher", brand=B, bank=bank())
    item, = got["questions"]
    ids = {f["id"]: f["value"] for f in got["facts"]}
    assert "RESTful APIs" in item["label"] and len(item["options"]) == 5
    assert ids["brand.phone"] == ids["address"] == "(filled)" and "555-0142" not in json.dumps(got)
    key = {"app_id": app, "question_id": item["question_id"]}

    def save(**a):
        return answers.save(conn, "matcher", [key | a], brand=B, bank=bank())
    assert "unknown or unfilled" in save(option=item["options"][3], fact_id="role-x")["problems"][0]
    assert "not a listed option" in save(option="Lots", fact_id="role-now.b1")["problems"][0]
    assert "with fact_id" in save(option=item["options"][3])["problems"][0]
    assert "Extra inputs" in save(text="I know APIs")["problems"][0]
    assert save(option=item["options"][3], fact_id="role-now.b1") == {"status": "ok", "saved": 1, "none": 0}
    assert "not a question waiting" in save(none=True)["problems"][0]
    r = conn.execute("SELECT * FROM application_answers WHERE origin = 'matcher'").fetchone()
    assert r["answer_id"] == "role-now.b1"
    assert run(conn, app, form("ashby-remarcable-inc-c1029d"))["settled"]["matcher"] == 1   # kept on a second read


def test_matcher_may_not_guess_between_countries(conn):
    app = add(conn, 1, BOTH)
    f = Form("open", "greenhouse", "u", (Question("q", "Do you require visa sponsorship?", "select", True,
                                                  (Option("1", "Yes"), Option("0", "No"))),))
    assert run(conn, app, f)["left"]["matcher"] == 1
    item, = answers.pull(conn, "matcher", brand=B, bank=bank())["questions"]
    assert item["only_facts"] == []
    a = {"app_id": app, "question_id": "q"}
    for bad in ({"answer_id": "sponsorship.CA"}, {"option": "No", "fact_id": "citizenship"}, {"option": "No", "fact_id": "sponsorship.CA"}, {"option": "Yes", "fact_id": "role-now"}):
        assert answers.save(conn, "matcher", [a | bad], brand=B, bank=bank())["status"] == "rejected"
    assert answers.save(conn, "matcher", [a | {"none": True}], brand=B, bank=bank())["none"] == 1
    assert answers.finish(conn, app, brand=B, bank=bank())["status"] == "missing"


def test_matcher_may_not_use_general_sponsorship_for_tn(conn):
    app = add(conn, 1, US)
    f = Form("open", "greenhouse", "u", (Question("q", "Which applies: TN support, or none?", "select", True,
                                                  (Option("1", "TN support"), Option("0", "None"))),))
    run(conn, app, f)
    item, = answers.pull(conn, "matcher", brand=B, bank=bank())["questions"]
    assert "visa-support.US" in item["only_facts"] and "sponsorship.US" not in item["only_facts"]


def test_writer_round_trip_and_reuse_at_the_same_employer(conn):
    names = ["greenhouse-mercury-34f1f2", "greenhouse-mercury-e3cc84"]
    apps = [add(conn, n, post_of(x)) for n, x in enumerate(names)]
    for a, x in zip(apps, names):
        run(conn, a, form(x))
    got = answers.pull(conn, "writer", brand=B, bank=bank())
    item, = got["questions"]                                                          # asked once for both
    assert item["label"] == "Why Mercury?" and item["max_words"] == 299 and got["posts"][apps[0]]["text"] == "Build things."
    key = {"app_id": item["app_id"], "question_id": item["question_id"]}

    def save(text):
        return answers.save(conn, "writer", {"answers": [key | {"text": text}]}, brand=B, bank=bank())
    assert "300 words, at most 299" in save("word " * 300)["problems"][0]
    assert "placeholder" in save("I admire [Company].")["problems"][0]
    assert save("I build APIs.\n\nMercury needs them.") == {"status": "ok", "saved": 2, "none": 0}
    assert [rows(conn, a)["Why Mercury?"] for a in apps] == [("I build APIs.\n\nMercury needs them.", "written")] * 2
    later = add(conn, 9, post_of("greenhouse-mercury-f28307"))
    assert run(conn, later, form("greenhouse-mercury-f28307"))["settled"]["written"] == 1
    elsewhere = add(conn, 10, post("Other Co"))
    f = Form("open", "greenhouse", "u", (Question("q", "Why Mercury?", "textarea", True),))
    assert run(conn, elsewhere, f)["left"]["writer"] == 1


def test_writer_gets_optional_questions_only_when_told_to(conn):
    app, f = add(conn, 1, post()), Form("open", "ashby", "u", (
        Question("a", "Tell us about a project", "textarea"), Question("b", 'If you selected "Other", please describe', "textarea"),
        Question("c", "Anything else?", "textarea")))
    assert run(conn, app, f)["settled"] == {"blank": 3}
    assert run(conn, app, f, bank(write_optional=True))["left"]["writer"] == 1


def test_legal_questions_never_reach_the_writer(conn):
    f = Form("open", "ashby", "u", (Question("a", "Please describe your work permit and visa history", "textarea", True),))
    assert run(conn, add(conn, 1, post()), f)["left"] == {"matcher": 1, "writer": 0}


# --- the owner's turn ------------------------------------------------------------------------

def test_owner_answers_once_and_never_again(conn, tmp_path):
    years = Question("y", "How many years of Rust do you have?", "select", True, (Option("a", "0-1"), Option("b", "2-3")))
    forms = [Form("open", "greenhouse", "u", qs) for qs in (
        (years, Question("s", "Will you require sponsorship to work in Canada?", "select", True, (Option("1", "Yes"), Option("0", "No")))),
        (years, Question("w", "Why Acme?", "textarea", True), Question("p", "Pay expectations: salary expectation", "text", True)))]
    apps = [add(conn, n, post()) for n in range(2)]
    bp, owner = tmp_path / "answers.yaml", tmp_path / "owner.yaml"
    bp.write_text(answers.TEMPLATE.read_text(encoding="utf-8"), encoding="utf-8")
    for a, f in zip(apps, forms):
        run(conn, a, f, answers.load_bank(bp))
        assert answers.finish(conn, a, brand=B, bank=answers.load_bank(bp))["status"] == "missing"
    conn.execute("UPDATE applications SET status = 'parked'")
    res = answers.owner_answers(conn, owner, bank=answers.load_bank(bp))
    assert (res["questions"], res["applications"]) == (4, 2)
    data = yaml.safe_load(owner.read_text(encoding="utf-8"))
    by = {x["question"]: x for x in data["questions"]}
    assert by[years.label]["applications"] == apps and by[years.label]["options"] == ["0-1", "2-3"]
    assert by["Why Acme?"]["employer"] == "Acme" and "employer" not in by[years.label]
    sponsor = by["Will you require sponsorship to work in Canada?"]
    assert sponsor["fills"] == "sponsorship.CA"

    by[years.label]["answer"], sponsor["answer"], by["Why Acme?"]["answer"] = "lots", False, "Because: it's #1,\nreally"
    owner.write_text(yaml.safe_dump(data), encoding="utf-8")
    res = answers.import_answers(owner, bp)
    assert (res["status"], res["imported"], res["unanswered"]) == ("partial", 2, 1) and "one of the options" in res["problems"][0]
    by[years.label]["answer"], by["Pay expectations: salary expectation"]["answer"] = "2-3", "$90,000, or so"
    owner.write_text(yaml.safe_dump(data), encoding="utf-8")
    assert answers.import_answers(owner, bp) == {"status": "ok", "imported": 4, "unanswered": 0, "applications": apps}

    text, b = bp.read_text(encoding="utf-8"), answers.load_bank(bp)
    assert "# --- timing and pay ---" in text and b.get("sponsorship.CA") is False and b.get("sponsorship.US") is None
    assert b.get("pay-expectation.CA") == "$90,000, or so" and len([e for e in b.answers if e.id.startswith("owner-")]) == 2
    for a, f in zip(apps, forms):
        assert run(conn, a, f, b)["missing"] == [] and answers.finish(conn, a, brand=B, bank=b)["status"] == "ready"
    assert rows(conn, apps[0])[years.label] == ("b", "owner")


def test_owner_file_keeps_typed_answers(conn, tmp_path):
    app, owner = add(conn, 1, post(), "parked"), tmp_path / "owner.yaml"
    run(conn, app, Form("open", "ashby", "u", (Question("n", "What is your notice period?", "text", True),)), bank(notice_period=None))
    answers.owner_answers(conn, owner, bank=bank(notice_period=None))
    owner.write_text(owner.read_text(encoding="utf-8").replace("answer: null\n", "answer: 1 month\n"), encoding="utf-8")
    answers.owner_answers(conn, owner, bank=bank(notice_period=None))
    assert yaml.safe_load(owner.read_text(encoding="utf-8"))["questions"][0]["answer"] == "1 month"


def test_cli(conn, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(answers, "BANK", tmp_path / "brand" / "answers.yaml")
    assert answers.main(["check"]) == 1 and answers.main(["init"]) == 0 and answers.main(["check"]) == 0
    assert answers.main(["init"]) == 0 and json.loads(capsys.readouterr().out.splitlines()[-1])["status"] == "exists"
