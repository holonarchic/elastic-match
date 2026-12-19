"""elastic_match.forms.greenhouse / ashby: the saved real forms and the readers' request handling."""
import importlib
import json
from collections import Counter
from pathlib import Path

import pytest
import requests

from elastic_match.forms import Form, ashby, greenhouse
from elastic_match.sources import Blocked, SchemaChanged

FILES = sorted((Path(__file__).parent / "fixtures" / "forms").glob("*.json"))
CLOSED = {"ashby-thumbtack-ff328b", "greenhouse-affirm-cd0510"}


def load(name) -> dict:
    return json.loads(next(f for f in FILES if f.stem == name).read_text(encoding="utf-8"))


def parse(name) -> Form:
    d = load(name)
    return importlib.import_module(f"elastic_match.forms.{d['ats']}").parse(d["payload"], url=d["url"])


def by_label(form) -> dict:
    return {q.label: q for q in form.questions}


def test_every_saved_form_parses():
    forms = {f.stem: parse(f.stem) for f in FILES}
    assert len(forms) == 27 and {n for n, f in forms.items() if f.status == "closed"} == CLOSED
    for n, f in forms.items():
        assert Form.from_dict(json.loads(json.dumps(f.as_dict()))) == f
        if f.status == "open":
            ids = [q.id for q in f.questions]
            assert len(ids) == len(set(ids)) and {"file", "email"} <= {q.type for q in f.questions}
            assert all(bool(q.options) == (q.type in ("select", "multiselect")) for q in f.questions), n
    types = Counter(q.type for f in forms.values() for q in f.questions)
    assert set(types) == {"text", "textarea", "email", "phone", "location", "date", "boolean", "select", "multiselect", "file"}


def test_greenhouse_page_ids_and_paired_fields():
    f = parse("greenhouse-greenhouse-0be2f0")
    q = by_label(f)
    assert [x.id for x in f.questions if x.type == "file"] == ["resume", "cover_letter"]
    assert (q["Location"].id, q["Location"].type) == ("candidate-location", "location")
    assert not {"latitude", "longitude", "resume_text", "cover_letter_text"} & {x.id for x in f.questions}
    ai = q["Guidelines for using AI in our interviewing process"]
    assert (ai.id, ai.type, ai.required) == ("question_69290518", "multiselect", True) and "<" not in ai.help
    assert (q["Email"].type, q["Phone"].type) == ("email", "phone")


def test_greenhouse_compliance_and_demographics_are_eeo():
    f = parse("greenhouse-mozilla-49d07d")
    assert {q.id for q in f.questions if q.eeo} == {"veteran_status", "race", "gender"}
    payload = {"questions": [], "demographic_questions": {"questions": [{
        "id": 4001, "label": "Age", "required": False, "type": "multi_value_single_select",
        "answer_options": [{"id": 1, "label": "Under 40"}, {"id": 2, "label": "Decline", "decline_to_answer": True}]}]}}
    q, = greenhouse.parse(payload, url="u").questions
    assert (q.id, q.eeo, [o.value for o in q.options]) == ("4001", True, ["1", "2"])


def test_ashby_fields():
    f = parse("ashby-quora-77b250")
    q = by_label(f)
    assert q["School Name"].type == "text" and q["School Name"].id == "_systemfield_education_history"
    assert q["Graduation Date or Anticipated Graduation Date"].type == "date"
    assert [x.label for x in f.questions if x.eeo][0] == "How would you describe your gender identity?"
    assert sum(x.eeo for x in f.questions) == 4


def entry(**field):
    return {"field": {"path": "p", "title": "T", "type": "String"} | field, "isRequired": True}


def ashby_form(*entries):
    return {"data": {"jobPosting": {"applicationForm": {"sections": [{"title": "S", "fieldEntries": list(entries)}]}}}}


def test_ashby_leaves_out_what_the_page_hides():
    f = ashby.parse(ashby_form(entry(), entry(path="h") | {"isHidden": True}, entry(path="d", isDeactivated=True), entry(
        path="s", type="ValueSelect", selectableValues=[{"label": "A", "value": "a"}, {"label": "B", "value": "b", "isArchived": True}])),
        url="u")
    assert [q.id for q in f.questions] == ["p", "s"] and [o.value for o in f.questions[1].options] == ["a"]


@pytest.mark.parametrize("mod, payload", [
    (ashby, {"errors": [{"message": "x"}]}), (ashby, ashby_form(entry(type="Signature"))), (ashby, ashby_form({"isRequired": True})),
    (ashby, ashby_form(entry(type="EducationHistory", schoolName="required", degree="required"))),
    (greenhouse, {"title": "x"}), (greenhouse, {"questions": [{"label": "x"}]}),
    (greenhouse, {"questions": [], "education": "education_required"}),
    (greenhouse, {"questions": [{"label": "x", "fields": [{"name": "n", "type": "input_signature"}]}]}),
])
def test_unknown_shapes_raise(mod, payload):
    with pytest.raises(SchemaChanged):
        mod.parse(payload, url="u")


# --- reading ---------------------------------------------------------------------------------

class Http:
    def __init__(self, status=200, payload=None, error=None):
        self.status_code, self.payload, self.error, self.calls = status, payload, error, []

    def get(self, url, **kw):
        self.calls.append((url, kw))
        if self.error:
            raise self.error
        return self

    post = get

    def json(self):
        if self.payload is None:
            raise ValueError
        return self.payload


def row(**kw):
    return {"source": "linkedin", "source_job_id": "7", "board_key": None, "url": None, "apply_url": None} | kw


JOB = "0d1ebb00-0000-4000-8000-000000000000"


def test_read_greenhouse():
    http = Http(payload=load("greenhouse-mozilla-49d07d")["payload"])
    f = greenhouse.read(row(apply_url="https://job-boards.greenhouse.io/mozilla/jobs/8239648?gh_src=x"), session=http)
    assert f.status == "open" and f.url == "https://job-boards.greenhouse.io/mozilla/jobs/8239648"
    (url, kw), = http.calls
    assert url == "https://boards-api.greenhouse.io/v1/boards/mozilla/jobs/8239648?questions=true"
    assert kw["headers"] == {"User-Agent": "elastic-match/0.1"}


def test_read_ashby():
    http = Http(payload=load("ashby-cohere-0d1ebb")["payload"])
    f = ashby.read(row(apply_url=f"https://jobs.ashbyhq.com/Some%20Org/{JOB}"), session=http)
    assert f.url == f"https://jobs.ashbyhq.com/Some%20Org/{JOB}/application"
    (_, kw), = http.calls
    assert kw["json"]["variables"] == {"organizationHostedJobsPageName": "Some Org", "jobPostingId": JOB}


def test_locate():
    assert greenhouse.locate(row(board_key="acme", url="https://acme.com/careers?gh_jid=12")) == ("acme", "12")
    assert greenhouse.locate(row(source="greenhouse", board_key="acme", url="https://acme.com/x")) == ("acme", "7")
    assert ashby.locate(row(source="ashby", board_key="acme")) == ("acme", "7")
    for mod in (greenhouse, ashby):
        with pytest.raises(SchemaChanged):
            mod.locate(row(url="https://acme.com/jobs"))


@pytest.mark.parametrize("mod, p", [(greenhouse, row(source="greenhouse", board_key="a")), (ashby, row(source="ashby", board_key="a"))])
def test_read_failures(mod, p):
    assert mod.read(p, session=Http(404)).status == "closed"
    for http in (Http(429), Http(403), Http(500), Http(error=requests.ConnectionError())):
        with pytest.raises(Blocked):
            mod.read(p, session=http)
    with pytest.raises(SchemaChanged):
        mod.read(p, session=Http(200))
