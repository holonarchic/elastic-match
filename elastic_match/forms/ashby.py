"""Ashby application forms, from the hosted page's own GraphQL endpoint (reader contract:
elastic_match/forms/__init__.py).

Question IDs are `field.path`, the name the page gives each input. Hidden and deactivated fields and
archived options are left out, since the page doesn't show them. An EducationHistory field is one text
question (the school), readable only when the school is all it requires.
"""
from __future__ import annotations

import re
from urllib.parse import quote, unquote

import requests

from elastic_match.forms import Form, Option, Question
from elastic_match.normalize import clean_line, clean_text
from elastic_match.sources import Blocked, SchemaChanged

API = "https://jobs.ashbyhq.com/api/non-user-graphql?op=ApiJobPosting"
PAGE = "https://jobs.ashbyhq.com/{key}/{id}/application"
UA = {"User-Agent": "elastic-match/0.1"}
TIMEOUT = 30
QUERY = ("query ApiJobPosting($organizationHostedJobsPageName:String!,$jobPostingId:String!){"
         "jobPosting(organizationHostedJobsPageName:$organizationHostedJobsPageName,jobPostingId:$jobPostingId){"
         "id title applicationForm{id sections{title descriptionHtml fieldEntries{... on FormFieldEntry{"
         "id field isRequired descriptionHtml isHidden}}}}}}")

TYPES = {"String": "text", "LongText": "textarea", "Email": "email", "Phone": "phone", "Url": "url", "Number": "number",
         "Location": "location", "Date": "date", "Boolean": "boolean", "ValueSelect": "select",
         "MultiValueSelect": "multiselect", "File": "file", "EducationHistory": "text"}
_EEO_SECTION = re.compile(r"equal (employment )?opportunity|\beeoc?\b|demographic|self[- ]identif|diversity", re.I)


def _question(entry: dict, eeo: bool) -> Question | None:
    f = entry["field"]
    if entry.get("isHidden") or f.get("isDeactivated"):
        return None
    if f["type"] not in TYPES:
        raise SchemaChanged(f"ashby: unknown field type {f['type']!r}")
    if f["type"] == "EducationHistory" and "required" in [f.get(k) for k in ("degree", "major", "startDate", "endDate")]:
        raise SchemaChanged("ashby: the education history requires more than the school name")
    return Question(id=f["path"], label=clean_line(f["title"]) or f["path"], type=TYPES[f["type"]],
                    required=bool(entry.get("isRequired")), help=clean_text(entry.get("descriptionHtml")), eeo=eeo,
                    options=tuple(Option(str(v["value"]), clean_line(v["label"]) or "")
                                  for v in f.get("selectableValues") or () if not v.get("isArchived")))


def parse(payload: dict, *, url: str) -> Form:
    data = payload.get("data")
    if payload.get("errors") or not isinstance(data, dict) or "jobPosting" not in data:
        raise SchemaChanged("ashby: no jobPosting in the answer")
    if data["jobPosting"] is None:
        return Form("closed", "ashby", url)
    try:
        qs = [_question(e, bool(_EEO_SECTION.search(s.get("title") or "")))
              for s in data["jobPosting"]["applicationForm"]["sections"] for e in s["fieldEntries"] if e]
    except (KeyError, TypeError, AttributeError) as e:
        raise SchemaChanged(f"ashby: unexpected form shape ({type(e).__name__}: {e})") from e
    return Form("open", "ashby", url, tuple(q for q in qs if q))


def locate(post) -> tuple[str, str]:
    """(organization, job posting ID) of a posts row, whichever source it came from."""
    for u in (post["apply_url"], post["url"]):
        if m := re.search(r"jobs\.ashbyhq\.com/([^/?#]+)/([0-9a-f-]{36})", u or "", re.I):
            return unquote(m[1]), m[2]
    if post["source"] == "ashby" and post["board_key"]:
        return post["board_key"], str(post["source_job_id"])
    raise SchemaChanged("ashby: can't tell the organization and job ID from the post")


def read(post, *, session=requests) -> Form:
    key, jid = locate(post)
    url = PAGE.format(key=quote(key), id=jid)
    body = {"operationName": "ApiJobPosting", "query": QUERY,
            "variables": {"organizationHostedJobsPageName": key, "jobPostingId": jid}}
    try:
        r = session.post(API, json=body, headers=UA, timeout=TIMEOUT)
    except requests.RequestException as e:
        raise Blocked(f"ashby: {type(e).__name__}") from e
    if r.status_code in (404, 410):
        return Form("closed", "ashby", url)
    if r.status_code != 200:
        raise Blocked(f"{r.status_code} from jobs.ashbyhq.com")
    try:
        payload = r.json()
    except ValueError as e:
        raise SchemaChanged("ashby: the answer isn't JSON") from e
    return parse(payload, url=url)
