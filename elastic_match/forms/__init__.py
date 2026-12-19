"""Application forms in one shape (docs/autoapply-plan.md). Readers: forms/greenhouse.py, forms/ashby.py.

Reader contract, one module per ATS, named after the post's `ats`:

    def parse(payload: dict, *, url: str) -> Form       # pure: the endpoint's JSON -> Form
    def read(post, *, session=requests) -> Form         # GET/POST the form JSON for a posts row, then parse

A posting that no longer exists gives Form(status="closed"). Other failures raise sources.Blocked or
sources.SchemaChanged. `Question.id` is the ID the hosted page uses for the field, so the filler
(elastic_match.submit) finds it without per-employer selectors.

Answers travel through the `application_answers` table. `value` is JSON, by question type:
    text, textarea, email, phone, url, number, location   "string"
    date                                                  "YYYY-MM-DD"
    boolean                                               true | false
    select                                                "option value"            (Option.value)
    multiselect                                           ["option value", ...]
    file                                                  "path, relative to the repo root"
A question left blank has a row with value NULL and origin "blank". A required question without an
answer has value NULL and origin "missing": the application is parked, never filled.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

TYPES = ("text", "textarea", "email", "phone", "url", "number", "location", "date", "boolean", "select",
         "multiselect", "file")
ORIGINS = ("brand", "bank", "matcher", "written", "neutral", "owner", "blank", "missing")


@dataclass(frozen=True)
class Option:
    value: str                # what an answer stores: the site's own ID, or the label when it has none
    label: str                # what a person sees; the filler picks by label


@dataclass(frozen=True)
class Question:
    id: str
    label: str
    type: str                 # one of TYPES
    required: bool = False
    options: tuple[Option, ...] = ()
    help: str | None = None   # the question's description, as plain text
    eeo: bool = False         # demographic / compliance question

    def __post_init__(self):
        if self.type not in TYPES:
            raise ValueError(f"unknown question type: {self.type}")


@dataclass(frozen=True)
class Form:
    status: str               # open | closed
    ats: str
    url: str                  # the hosted page with the form
    questions: tuple[Question, ...] = ()

    def as_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Form":
        qs = tuple(Question(**{**q, "options": tuple(Option(**o) for o in q.get("options") or ())})
                   for q in d.get("questions") or ())
        return cls(d["status"], d["ats"], d["url"], qs)
