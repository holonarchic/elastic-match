"""Greenhouse application forms, from the public board API (reader contract: elastic_match/forms/__init__.py).

`?questions=true` adds `questions`, `location_questions`, `compliance` (US EEO) and `demographic_questions`
to the job JSON. A question can list several fields: the resume and cover letter pair a file with a
paste-in textarea, which is one file question here. The hidden latitude and longitude are left out: the
page sets them from the location field. Question IDs are the hosted page's field IDs: the API name
(without `[]` for multi-selects), except `candidate-location` for the location field.
"""
from __future__ import annotations

import re

import requests

from elastic_match.forms import Form, Option, Question
from elastic_match.normalize import clean_line, clean_text
from elastic_match.sources import Blocked, SchemaChanged

API = "https://boards-api.greenhouse.io/v1/boards/{key}/jobs/{id}?questions=true"
PAGE = "https://job-boards.greenhouse.io/{key}/jobs/{id}"
UA = {"User-Agent": "elastic-match/0.1"}
TIMEOUT = 30

TYPES = {"input_text": "text", "textarea": "textarea", "input_file": "file", "multi_value_single_select": "select",
         "multi_value_multi_select": "multiselect"}
_BY_NAME = {"email": "email", "phone": "phone", "location": "location"}
_IDS = {"location": "candidate-location"}


def _type(t: str) -> str:
    if t not in TYPES:
        raise SchemaChanged(f"greenhouse: unknown field type {t!r}")
    return TYPES[t]


def _options(values) -> tuple[Option, ...]:
    return tuple(Option(str(v["value"]), clean_line(str(v["label"])) or "") for v in values or ())


def _question(q: dict, *, eeo: bool = False) -> Question | None:
    fields = [f for f in q["fields"] if f["type"] != "input_hidden"]
    if not fields:
        return None
    f = next((x for x in fields if x["type"] == "input_file"), fields[0])
    name = f["name"].removesuffix("[]")
    return Question(id=_IDS.get(name, name), label=clean_line(q["label"]) or name, type=_BY_NAME.get(name) or _type(f["type"]),
                    required=bool(q.get("required")), options=_options(f.get("values")), help=clean_text(q.get("description")), eeo=eeo)


def _demographic(q: dict) -> Question:
    return Question(id=str(q["id"]), label=clean_line(q["label"]) or str(q["id"]), type=_type(q["type"]),
                    required=bool(q.get("required")), eeo=True,
                    options=_options({"value": o["id"], "label": o["label"]} for o in q.get("answer_options") or ()))


def parse(payload: dict, *, url: str) -> Form:
    if payload.get("status") == 404:
        return Form("closed", "greenhouse", url)
    if not isinstance(payload.get("questions"), list):
        raise SchemaChanged("greenhouse: no questions in the job JSON")
    if payload.get("education") == "education_required":   # its fields are on the page but not in the JSON
        raise SchemaChanged("greenhouse: the form requires its education section, which the API doesn't describe")
    try:
        qs = [_question(q) for q in payload["questions"] + (payload.get("location_questions") or [])]
        qs += [_question(q, eeo=True) for c in payload.get("compliance") or [] for q in c.get("questions") or []]
        qs += [_demographic(q) for q in (payload.get("demographic_questions") or {}).get("questions") or []]
    except (KeyError, TypeError, AttributeError) as e:
        raise SchemaChanged(f"greenhouse: unexpected question shape ({type(e).__name__}: {e})") from e
    return Form("open", "greenhouse", url, tuple(q for q in qs if q))


def locate(post) -> tuple[str, str]:
    """(board key, job ID) of a posts row, whichever source it came from."""
    urls = [post["apply_url"] or "", post["url"] or ""]
    for u in urls:
        if m := re.search(r"greenhouse\.io/(?:v1/boards/)?([\w-]+)/jobs/(\d+)", u):
            return post["board_key"] or m[1], m[2]
    if post["board_key"]:
        for u in urls:
            if m := re.search(r"[?&](?:gh_jid|token)=(\d+)", u):
                return post["board_key"], m[1]
        if post["source"] == "greenhouse":
            return post["board_key"], str(post["source_job_id"])
    raise SchemaChanged("greenhouse: can't tell the board and job ID from the post")


def read(post, *, session=requests) -> Form:
    key, jid = locate(post)
    url = PAGE.format(key=key, id=jid)
    try:
        r = session.get(API.format(key=key, id=jid), headers=UA, timeout=TIMEOUT)
    except requests.RequestException as e:
        raise Blocked(f"greenhouse: {type(e).__name__}") from e
    if r.status_code in (404, 410):
        return Form("closed", "greenhouse", url)
    if r.status_code != 200:
        raise Blocked(f"{r.status_code} from boards-api.greenhouse.io")
    try:
        payload = r.json()
    except ValueError as e:
        raise SchemaChanged("greenhouse: the answer isn't JSON") from e
    return parse(payload, url=url)
