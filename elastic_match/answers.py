"""Application answers: settle every question on a form before a browser opens (docs/autoapply-plan.md).

    python -m elastic_match.answers init                           # copy the template to brand/answers.yaml
    python -m elastic_match.answers check [--file F]               # validate the bank; list the unfilled entries
    python -m elastic_match.answers resolve --app N [N ...]        # read the form, answer what code can
    python -m elastic_match.answers pull --agent matcher|writer [--app N ...] [--limit L]
    python -m elastic_match.answers save --agent matcher|writer < answers.json
    python -m elastic_match.answers finish --app N [N ...]         # after the agents: ready | missing
    python -m elastic_match.answers owner-answers [--file F]       # missing questions of all parked applications
    python -m elastic_match.answers import [--file F]              # the owner's answers -> the bank

Each question is tried in this order: brand facts, the answer bank (brand/answers.yaml), what follows
from those by a code rule, an agent, a neutral option the form offers ("Prefer not to say"), then blank
if optional and `missing` if required. Facts are never guessed, and no neutral option is used for work
eligibility or a legal statement. Demographic questions are declined, or left blank, before any of that.

Agents (code never calls a model, decision 11):
- `form-matcher` gets questions code couldn't settle. It returns a known answer's ID, a listed option with
  the ID of the fact that supports it, or none.
- `answer-writer` gets open-ended questions and returns text, or none.

A question that still waits for an agent has no `application_answers` row; `finish` gives every remaining
one a row. On a `missing` row, `answer_id` names the empty bank entry (`sponsorship.CA`) that would settle
it. Output holds labels, IDs and counts, never answers (except `pull`, which gives the matcher the facts).
"""
from __future__ import annotations

import argparse
import importlib
import json
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Literal

import pycountry
import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from elastic_match import brand as brand_mod
from elastic_match import db
from elastic_match import normalize as geo
from elastic_match.forms import Form, Question
from elastic_match.rank import trim_description
from elastic_match.sources import Blocked, SchemaChanged

TEMPLATE = db.ROOT / "config" / "answers.template.yaml"
BANK = brand_mod.DIR / "answers.yaml"
OWNER_FILE = brand_mod.DIR / "owner-questions.yaml"

OPEN_STATES = ("queued", "ready", "parked", "failed")   # answers are fixed once submitting starts
CHOICE = ("select", "multiselect")


# --- the bank --------------------------------------------------------------------------------

class _M(BaseModel):
    model_config = ConfigDict(extra="forbid")


def norm(s: str | None) -> str:
    """A label or wording for comparison: one line, lower case, plain quotes, no closing punctuation."""
    s = (geo.clean_line(s) or "").lower().translate(str.maketrans("\u2018\u2019\u201c\u201d\u2013\u2014", "''\"\"--"))
    return s.strip(" *?:.!")


def _typed(v, kind: str, where: str):
    """A YAML value as the entry's kind stores it, or ValueError."""
    if v is None:
        return None
    if kind == "list":
        items = [_typed(x, "text", where) for x in (v if isinstance(v, list) else [v])]
        return [x for x in items if x] or None
    if isinstance(v, (list, dict)):
        raise ValueError(f"{where}: one answer, not a list")
    s = str(v).strip()
    if not s:
        return None
    if kind == "yes-no":
        if s.lower() not in ("yes", "no", "true", "false"):
            raise ValueError(f"{where}: answer yes or no")
        return s.lower() in ("yes", "true")
    if isinstance(v, bool):
        raise ValueError(f"{where}: put the answer in quotes (YAML reads a bare yes or no as true or false)")
    if kind == "date":
        try:
            return date.fromisoformat(s).isoformat()
        except ValueError:
            raise ValueError(f"{where}: a date as YYYY-MM-DD") from None
    if kind == "number":
        try:
            return float(re.sub(r"[,\s$]", "", s))
        except ValueError:
            raise ValueError(f"{where}: a plain number") from None
    return s


class Entry(_M):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]*$")
    ask: str | None = None
    kind: Literal["yes-no", "text", "list", "number", "date"] = "text"
    value: object = None
    by_country: dict[str, object] | None = None
    covers: list[str] = []
    employer: str | None = None

    @model_validator(mode="after")
    def _check(self):
        if self.by_country is not None:
            if self.value is not None:
                raise ValueError(f"{self.id}: value or by_country, not both")
            bad = [c for c in self.by_country if not (c.isupper() and pycountry.countries.get(alpha_2=c))]
            if bad:
                raise ValueError(f"{self.id}: by_country needs two-letter country codes, not {bad}")
            self.by_country = {c: _typed(v, self.kind, f"{self.id}.{c}") for c, v in self.by_country.items()}
        else:
            self.value = _typed(self.value, self.kind, self.id)
        for c in self.covers:
            if c.startswith("re:"):
                try:
                    re.compile(c[3:])
                except re.error as e:
                    raise ValueError(f"{self.id}: bad pattern {c!r}: {e}") from None
        return self

    def slots(self) -> dict[str, object]:
        """Answer ID -> value: `id`, or `id.CC` per country."""
        if self.by_country is None:
            return {self.id: self.value}
        return {f"{self.id}.{c}": v for c, v in self.by_country.items()}

    def exact(self, label: str) -> bool:
        return any(not c.startswith("re:") and norm(c) == label for c in self.covers)

    def pattern(self, label: str) -> bool:
        return any(c.startswith("re:") and re.search(c[3:], label, re.I) for c in self.covers)


class Settings(_M):
    write_optional: bool = False


class Bank(_M):
    version: int = 1
    settings: Settings = Settings()
    answers: list[Entry] = []

    @model_validator(mode="after")
    def _unique(self):
        dupes = sorted(i for i, n in Counter(e.id for e in self.answers).items() if n > 1)
        if dupes:
            raise ValueError(f"duplicate ids: {dupes}")
        return self

    def entry(self, eid: str) -> Entry | None:
        return next((e for e in self.answers if e.id == eid), None)

    def get(self, ref: str):
        """The value of an answer ID; None when it's unknown or unfilled."""
        e = self.entry(ref.split(".")[0])
        return e.slots().get(ref) if e else None


def _parse_bank(text: str) -> Bank:
    return Bank.model_validate(yaml.safe_load(text) or {})


def load_bank(path: Path | str | None = None) -> Bank:
    """The owner's bank, or the empty template while there is none."""
    p = Path(path or BANK)
    return _parse_bank((p if p.exists() else TEMPLATE).read_text(encoding="utf-8"))


def init() -> dict:
    if BANK.exists():
        return {"status": "exists", "file": _rel(BANK)}
    BANK.parent.mkdir(parents=True, exist_ok=True)
    BANK.write_text(TEMPLATE.read_text(encoding="utf-8"), encoding="utf-8")
    return {"status": "ok", "file": _rel(BANK)}


def _errors(e: Exception) -> list[str]:
    if isinstance(e, ValidationError):
        return [": ".join(x for x in ('.'.join(map(str, d["loc"])), d["msg"]) if x) for d in e.errors()][:20]
    return [str(e)[:300]]


def check(path: Path | str | None = None) -> dict:
    p = Path(path or BANK)
    if not p.exists():
        return {"status": "no_bank", "file": _rel(p), "notes": "run `python -m elastic_match.answers init`"}
    try:
        b = load_bank(p)
    except (ValueError, yaml.YAMLError) as e:
        return {"status": "invalid", "file": _rel(p), "errors": _errors(e)}
    slots = {k: v for e in b.answers for k, v in e.slots().items()}
    out = {"status": "ok", "file": _rel(p), "entries": len(b.answers), "filled": sum(v is not None for v in slots.values()),
           "unfilled": [k for k, v in slots.items() if v is None]}
    absent = sorted({e.id for e in load_bank(TEMPLATE).answers} - {e.id for e in b.answers})
    return out | ({"not_in_bank": absent} if absent else {})


def _rel(p: Path) -> str:
    try:
        return p.relative_to(db.ROOT).as_posix()
    except ValueError:
        return p.as_posix()


# --- what a question is ----------------------------------------------------------------------

_EEO = re.compile(r"\b(gender|sex|race(?! condition)|racial|ethnic\w*|hispanic|latin[oax]|veteran|disabilit\w+|sexual orientation|"
                  r"transgender|lgbt\w*|visible minority)\b")
_OPEN = re.compile(r"^(please |briefly )*(describe|tell us|explain|why|imagine|walk us)\b|"
                   r"\b(tell us|please describe|briefly describe|what excites|what interests|why (do|are|would) you)\b|"
                   r"\bhow (do|would|did|have) you (approach|evaluated?|use|build|built|handle|decide|ensure|clean)\b|"
                   r"^what is your experience")
_ELIGIBLE = re.compile(r"sponsor|\bvisas?\b|work permit|citizen|immigration|right to work|\btn\b|residency status|permanent resident|"
                       r"(authori[sz]ed|eligible|permitted|allowed|entitled) (to|for) (work|employment)|eligibility to work|"
                       r"work (authori[sz]ation|eligibility)|(legally|lawfully) (able to )?work\b")
_LEGAL = re.compile(r"non-?compet|non-?solicit|clearance|criminal|convict|felon|background check|export control|\bcertify\b|\battest\b|"
                    r"acknowledge|\bconsent\b|\bi (agree|understand|confirm)\b|privacy (policy|notice)|recording|\bpolic(y|ies)\b|"
                    r"\bterms (and|&|of)\b")
_CONDITIONAL = re.compile(r"^if (you|yes|no|so|other|applicable)\b")
_FOLLOW_UP = re.compile(r"^if you (selected|chose|picked|answered|checked)\b")
_DECLINE = re.compile(r"\b(prefer not|prefer to not|rather not|choose not|decline|(don't|do not) (wish|want) to (answer|say|disclose|"
                      r"self))\b")


def is_eeo(q: Question) -> bool:
    return q.eeo or bool(_EEO.search(norm(q.label)))


def is_eligibility(q: Question) -> bool:
    return bool(_ELIGIBLE.search(norm(q.label)))


def is_sensitive(q: Question) -> bool:
    """Work eligibility or a legal statement: never neutral, never written by a model."""
    return is_eligibility(q) or bool(_LEGAL.search(norm(q.label)))


def is_open(q: Question) -> bool:
    return q.type == "textarea" or (q.type == "text" and bool(_OPEN.search(norm(q.label))))


def agent_for(q: Question) -> str | None:
    """Which agent gets a question code couldn't settle."""
    if q.type == "file" or is_eeo(q):
        return None
    return "writer" if is_open(q) and not is_sensitive(q) else "matcher"


def limits(q: Question) -> dict:
    """The length limit stated in the label or help: {"max_words": n, "max_chars": n}, only what is stated."""
    out: dict = {}
    text = f"{q.label}\n{q.help or ''}".lower()
    for m in re.finditer(r"(\d[\d,]*)[\s-]*(words?|characters?|chars?)\b", text):
        before = text[max(0, m.start() - 25):m.start()]
        if re.search(r"(at least|minimum( of)?|min\.?|more than|over)\s*$", before) and not re.search(r"(no|not) more than\s*$", before):
            continue
        n = int(m.group(1).replace(",", "")) - bool(re.search(r"(under|below|less than|fewer than)\s*$", before))
        key = "max_words" if m.group(2).startswith("word") else "max_chars"
        out[key] = min(n, out.get(key, n))
    return out


# --- fitting a known value to a question -----------------------------------------------------

def _pick(q: Question, test) -> str | None:
    """The one option whose label passes the test; None when none or several do."""
    hits = [o.value for o in q.options if test(o.label)]
    return hits[0] if len(hits) == 1 else None


def _as(q: Question, v):
    return [v] if q.type == "multiselect" and v is not None else v


def _same(option: str, value: str) -> bool:
    """Same wording, ignoring brackets; "he/him" also equals "he/him/his"."""
    a, b = (norm(re.sub(r"\([^)]*\)", " ", x)) for x in (option, value))
    if a == b or norm(option) == norm(value):
        return True
    x, y = ([p.strip() for p in s.split("/")] for s in (a, b))
    n = min(len(x), len(y))
    return n >= 2 and " " not in x[0] and x[:n] == y[:n]


_NEG = re.compile(r"\b(not|never|no|unable|nor|without)\b|n't\b")
_YES, _NO = ("yes", "true"), ("no", "false")


def _is_yes_no(q: Question) -> bool:
    return q.type == "boolean" or any(norm(o.label) in _YES + _NO for o in q.options)


def _yes_no(q: Question, v: bool, *, statements: bool) -> str | None:
    """The option that says yes or no. A longer option with the same start ("Yes, with sponsorship") makes
    it ambiguous. `statements` also accepts sentences, when one option alone is a denial."""
    labels = {o.value: norm(o.label) for o in q.options}
    want = _YES if v else _NO
    plain = [k for k, s in labels.items() if s in want]
    if plain:
        longer = [k for k, s in labels.items() if s not in want and re.match(rf"({'|'.join(want)})\b", s)]
        return plain[0] if len(plain) == 1 and not longer else None
    if len(labels) == 1:
        (k, s), = labels.items()
        return k if v and re.search(r"\b(acknowledge|confirm|agree|accept|understand|consent)\b", s) and not _NEG.search(s) else None
    if statements:
        neg = [k for k, s in labels.items() if _NEG.search(s)]
        pos = [k for k in labels if k not in neg]
        side = pos if v else neg
        return side[0] if len(side) == 1 and len(neg) == 1 else None
    return None


_CAREERS = re.compile(r"\b(careers?|jobs?) ?(web)?(site|page)\b|\bcompany (web)?site\b")


def _option_for(q: Question, value: str) -> str | None:
    hit = _pick(q, lambda o: _same(o, value))
    if hit is None and _CAREERS.search(norm(value)):
        hit = _pick(q, lambda o: _CAREERS.search(norm(o)))
    return hit


def fit(q: Question, v, *, statements: bool = False):
    """A known value in the question's format, or None when it doesn't clearly fit."""
    if v is None or q.type == "file":
        return None
    if q.type in CHOICE:
        if isinstance(v, bool):
            return _as(q, _yes_no(q, v, statements=statements))
        hits = [h for x in (v if isinstance(v, list) else [v]) if (h := _option_for(q, str(x)))]
        if not hits:
            return None
        return list(dict.fromkeys(hits)) if q.type == "multiselect" else hits[0]
    if q.type == "boolean":
        return v if isinstance(v, bool) else None
    if isinstance(v, bool):
        v = "Yes" if v else "No"
    elif isinstance(v, list):
        v = ", ".join(map(str, v))
    elif isinstance(v, float):
        v = f"{v:.2f}".removesuffix(".00")
    if q.type == "date":
        return v if re.fullmatch(r"\d{4}-\d\d-\d\d", v) else None
    if q.type == "number":
        s = re.sub(r"[,\s$]", "", v)
        return s if re.fullmatch(r"\d+(\.\d+)?", s) else None
    return v


# --- places ----------------------------------------------------------------------------------

_US = re.compile(r"\bU\.?S\.?(A\.?)?(?!\w)")
_COUNTRY = {n: c for n, c in geo._COUNTRY_NAMES.items() if len(n) > 3 and n not in ("georgia", "jersey", "america")}
_COUNTRY_RE = re.compile(r"\b(" + "|".join(sorted(map(re.escape, _COUNTRY), key=len, reverse=True)) + r")\b")


def _countries_in(text: str) -> set[str]:
    """Countries a text names, as two-letter codes. "US" and "UK" only in capitals ("join us")."""
    out = {_COUNTRY[m] for m in _COUNTRY_RE.findall(text.lower())}
    for code, rx in (("US", r"\bamerican\b"), ("CA", r"\bcanadian\b"), ("GB", r"\bbritish (citizen|national)")):
        if re.search(rx, text, re.I):
            out.add(code)
    if _US.search(text):
        out.add("US")
    if re.search(r"\bU\.?K\b", text):
        out.add("GB")
    return out


def _places(text: str) -> list[dict]:
    return geo.parse_locations([text.strip(" .?!,")])["locations"]


def _region_names(place: dict) -> set[str]:
    s = pycountry.subdivisions.get(code=f"{place['country']}-{place['region']}")
    name = s.name.lower() if s else ""
    return {place["region"].lower(), name, name.replace("é", "e"), re.sub(r" and .*", "", name)} - {""}


_BASED = re.compile(r"\b(?:based|located|live|living|reside|residing)\b(?: currently)? (?:out of|in|within) (?:the )?(.+)", re.I)
_CUT = re.compile(r"\?|\(|\band\b|,? (?:or|but) (?:are |be )?(?:willing|open|able|planning)|\bregion\b| - |;|\. ", re.I)
_WHERE = re.compile(r"where (do|are) you (currently )?(live|reside|located|based)")
_WILLING = r"\b(willing|open|able|happy)\b[^,.]{0,15}\brelocat"
_UNWILLING = r"\b(not|nor|never|unable)\b[^,.]{0,15}" + r"(\b(am i |currently )?(willing|open|able|happy)\b[^,.]{0,15})?\brelocat"
_OFFICE = re.compile(r"\bcommut|\bin[- ]office\b|\boffice\b|\bon-?site\b|\bhybrid\b")


# --- one application's facts -----------------------------------------------------------------

@dataclass
class Result:
    """What code made of one question. `state`: answer | unfilled (a known topic with no answer; `ref` names
    it) | unsure (a known topic whose answer doesn't clearly fit: the matcher's) | unknown."""
    state: str
    value: object = None
    origin: str | None = None
    ref: str | None = None


UNSURE, UNKNOWN = Result("unsure"), Result("unknown")


def _answer(value, origin: str, ref: str | None) -> Result:
    return Result("answer", value, origin, ref) if value is not None else UNSURE


ELIGIBILITY = {"work-authorization", "work-authorization-now", "sponsorship", "visa-support", "work-status", "citizenship"}
_SETTLED_STATUS = {"citizen", "permanent resident"}


def _status(text: str) -> set[str]:
    s = norm(text)
    return {k for k, rx in (("citizen", r"\bcitizen"), ("permanent resident", r"permanent residen|\bgreen card"),
                            ("open work permit", r"open work permit"), ("tn", r"\btn\b"),
                            ("employer-specific", r"(employer[- ]specific|closed) work permit|\bh-?1b?\b|\blmia\b")) if re.search(rx, s)}


_LINKS = {"linkedin": ("linkedin",), "github": ("github",), "portfolio": ("portfolio", "website", "site"),
          "website": ("website", "site", "portfolio", "blog"), "twitter": ("twitter", "x")}
_DEGREES = (("doctorate", r"ph\.? ?d|doctor\w*|dphil"), ("master", r"m\.?sc|m\.?s|masters?|mba|m\.?eng|m\.?a"),
            ("bachelor", r"b\.?sc|b\.?s|bachelors?|b\.?a|b\.?eng|b\.?tech|b\.?com"),
            ("associate", r"associates?"), ("high school", r"high school|secondary school|ged"))   # highest first


def _degrees(text: str) -> set[str]:
    return {name for name, rx in _DEGREES if re.search(rf"(?<!\w)({rx})(?!\w)", norm(text))}


@dataclass
class Facts:
    brand: brand_mod.Brand
    bank: Bank
    post: dict
    resume: str | None = None
    cover: str | None = None
    today: date = field(default_factory=date.today)

    def settle(self, q: Question) -> Result:
        label = norm(q.label)
        mine = [e for e in self.bank.answers if e.employer is None or norm(e.employer) == norm(self.post.get("company"))]
        exact = [e for e in mine if e.exact(label)]
        if is_eeo(q):   # only an entry with this exact wording, else decline
            return self.from_bank(q, exact) if exact else Result("unfilled")
        if q.type == "file":
            return self.document(label)
        if _FOLLOW_UP.search(label) and not q.required:   # it may not apply, and nothing is lost by leaving it
            return Result("unfilled")
        res = self.from_brand(q, label)
        if res.state == "answer":
            return res
        if exact:
            return self.from_bank(q, exact)
        if res.state != "unknown" or _OPEN.search(label):   # a pattern is too loose for an open-ended question
            return res
        hits = [e for e in mine if e.pattern(label)]
        if not any(e.employer or e.id in ("work-from", "work-country") for e in hits):
            res = self.from_place(q, label)
        return res if res.state != "unknown" else self.from_bank(q, hits)

    def document(self, label: str) -> Result:
        if re.search(r"\b(resume|cv)\b|résumé", label):
            return _answer(self.resume, "brand", "resume") if self.resume else Result("unfilled", ref="resume")
        if "cover letter" in label and self.cover:
            return _answer(self.cover, "brand", "cover")
        return Result("unfilled")

    # --- brand facts ---

    def from_brand(self, q: Question, label: str) -> Result:
        def got(v, ref):
            return Result("unfilled", ref=ref) if v is None else _answer(fit(q, v), "brand", ref)

        pub, words = self.brand.identity.public, self.brand.identity.name.split()
        if q.type == "email" or re.fullmatch(r"e-?mail( address)?", label):
            return got(pub.email, "brand.email")
        if q.type == "phone" or re.fullmatch(r"(mobile |cell )?(phone|telephone)( number)?|mobile|cell", label):
            return got(pub.phone, "brand.phone")
        if q.type == "location" or (q.type == "text" and re.fullmatch(rf"(current )?(location|city)|{_WHERE.pattern}", label)):
            return got(pub.city, "brand.city")
        if q.type not in ("text", "url", "textarea", *CHOICE):
            return UNKNOWN
        if re.fullmatch(r"(your )?(full )?name", label):
            return got(self.brand.identity.name, "brand.name")
        if m := re.fullmatch(r"(your )?(?P<k>first|given|last|family) name|surname", label):
            first = m["k"] in ("first", "given")
            if len(words) == 2:
                return got(words[0 if first else 1], "brand.name")
            ref = "legal-first-name" if first else "legal-last-name"   # three words don't say where the split is
            v = self.bank.get(ref)
            return _answer(v, "bank", ref) if v else Result("unfilled", ref=ref)
        if re.fullmatch(r"preferred (first )?name", label) and q.required and not self.bank.get("preferred-name") and len(words) == 2:
            return got(words[0], "brand.name")
        if q.type in ("text", "url") and len(label) < 60 and not _OPEN.search(label):
            links = {k.lower(): v for k, v in pub.links.items()}
            for site, keys in _LINKS.items():
                if re.search(rf"\b{site}\b", label):
                    return got(next((links[k] for k in keys if links.get(k)), None), f"brand.links.{site}")
        if m := re.fullmatch(r"(?P<when>current|present|(most )?recent|latest|last)(?P<or> or (most )?(recent|previous|last))? "
                             r"(?P<what>company|employer|(job )?title|role|position)( name)?", label):
            roles = sorted(self.brand.roles, key=lambda r: (r.current, r.end or "", r.start or ""), reverse=True)
            if not roles or (m["when"] in ("current", "present") and not m["or"] and not roles[0].current):
                return Result("unfilled", ref="brand.roles")
            return got(roles[0].employer if m["what"] in ("company", "employer") else roles[0].title, roles[0].id)
        return self.education(q, label, got)

    def education(self, q: Question, label: str, got) -> Result:
        eds = self.brand.education
        highest = re.search(r"^highest (completed )?(level of )?(education|degree)|^(education|degree) level", label)
        what = ("degree" if re.fullmatch(r"degree( type| name)?", label) else
                "institution" if re.fullmatch(r"(name of )?(school|university|college|institution)( name| attended)?", label) else
                "field" if re.fullmatch(r"(discipline|field of study|major|area of study)(/(discipline|field of study|major))?", label)
                else None)
        if not highest and what is None:
            return UNKNOWN
        if not eds:
            return Result("unfilled", ref="brand.education")
        if highest:
            if any(not e.end or len(_degrees(e.degree)) != 1 for e in eds):
                return UNSURE
            rank = [name for name, _ in _DEGREES]
            done = sorted((e for e in eds if e.end <= self.today.isoformat()[:7]), key=lambda e: rank.index(*_degrees(e.degree)))
            return self.degree(q, done[0]) if done else UNSURE
        if len(eds) > 1 and any(not (e.end or e.start) for e in eds):
            return UNSURE
        last = max(eds, key=lambda e: e.end or "9999")   # no end date yet: still in progress
        return self.degree(q, last) if what == "degree" else got(getattr(last, what), last.id)

    def degree(self, q: Question, e) -> Result:
        if q.type not in CHOICE:
            return _answer(e.degree, "brand", e.id)
        level = _degrees(e.degree)
        return _answer(_as(q, _pick(q, lambda o: level & _degrees(o)) if len(level) == 1 else None), "brand", e.id)

    # --- places: what follows from the city, the home area and the owner's standing preferences ---

    def home(self) -> dict:
        p = _places(self.brand.identity.public.city or "")
        home = dict(p[0]) if p else {"city": None, "region": None, "country": None}
        if (r := _places(self.bank.get("province") or "")) and r[0]["region"]:
            home |= {"region": r[0]["region"], "country": r[0]["country"]}
        return home

    def is_home(self, place: dict) -> bool | None:
        """Is the owner's home in this place? None when the known facts don't tell."""
        home, areas = self.home(), {norm(a) for a in self.bank.get("home-area") or []}
        for k in ("country", "region"):
            if place[k] and home[k] and place[k] != home[k]:
                return False
        if place["city"]:
            city = norm(place["city"])
            if city == norm(home["city"]) or city in areas:
                return True
            return False if areas and home["city"] else None   # without the area's names, "Bay Area" could be home
        key = "region" if place["region"] else "country"
        return True if home[key] and place[key] == home[key] else None

    def based(self, text: str) -> bool | None:
        """Is "based in X [or Y]" true of the owner? None when it names no place or that can't be told."""
        m = _BASED.search(text)
        got = [self.is_home(p) for p in _places(_CUT.split(m.group(1))[0])] if m else []
        return True if True in got else False if got and None not in got else None

    def label(self, q: Question) -> str:
        """The label without brackets and the employer's name, so neither is read as a place."""
        s = re.sub(r"\([^)]*\)", " ", q.label)
        return re.sub(rf"\b{re.escape(self.post['company'])}\b", " ", s, flags=re.I) if self.post.get("company") else s

    def from_place(self, q: Question, label: str) -> Result:
        province = self.bank.entry("province")
        if province and province.pattern(label) and (home := self.home())["region"]:
            if q.type in CHOICE:
                return _answer(_as(q, self.region_option(q, home)), "brand", "brand.city")
            s = pycountry.subdivisions.get(code=f"{home['country']}-{home['region']}")
            return _answer(s.name if s and q.type == "text" else None, "brand", "brand.city")
        if not (_BASED.search(self.label(q)) or _WHERE.fullmatch(label)) or q.type not in ("boolean", *CHOICE):
            return UNKNOWN
        if not _is_yes_no(q):
            return self.place_options(q)
        here = self.based(self.label(q))
        if here is None:
            return UNSURE
        res = Result("answer", here, "brand", "brand.city")
        if here and _OFFICE.search(label):
            ok = self.bank.get("on-site")
            res = Result("unfilled", ref="on-site") if ok is None else Result("answer", ok, "bank", "on-site")
        elif not here and "relocat" in label:
            res = self.relocation(q)
        return res if res.state != "answer" else _answer(fit(q, res.value), res.origin, res.ref)

    def relocation(self, q: Question) -> Result:
        """Would the owner relocate to the country the question, or else the post, is in?"""
        m = _BASED.search(self.label(q)) or re.search(r"\brelocat\w* to (?:the )?(.+)", self.label(q), re.I)
        named = {p["country"] for p in _places(_CUT.split(m.group(1))[0])} - {None} if m else set()
        return self.per_country(_countries_in(self.label(q)) or named or self.post_countries(), lambda c: self.slot("relocation", c))

    def place_options(self, q: Question) -> Result:
        """Options that are statements: "I live in X", "No, but I am willing to relocate"."""
        here, elsewhere = [], []
        for o in q.options:
            s = norm(o.label)
            if _BASED.search(o.label) and not re.match(r"no\b", s) and not _NEG.search(s):
                at = self.based(o.label)
                if at is None:
                    return UNSURE
                (here if at else elsewhere).append(o)
        if len(here) == 1:
            pick, ref, origin = here[0], "brand.city", "brand"
        elif here or not elsewhere:
            return UNSURE
        else:
            res = self.relocation(q)
            if res.state != "answer":
                return res
            no = [o for o in q.options if re.search(_UNWILLING, norm(o.label))]
            side = no if not res.value else [o for o in q.options if o not in no and re.search(_WILLING, norm(o.label))]
            if len(side) != 1:
                return UNSURE
            pick, ref, origin = side[0], res.ref, "bank"
            if not res.value:
                return _answer(_as(q, pick.value), origin, ref)
        if _OFFICE.search(norm(pick.label)):   # the statement also promises to come to the office
            ok = self.bank.get("on-site")
            if not ok:
                return Result("unfilled", ref="on-site") if ok is None else UNSURE
        return _answer(_as(q, pick.value), origin, ref)

    def region_option(self, q: Question, place: dict) -> str | None:
        """The option for a province or state: "British Columbia", "BC", "British Columbia, Canada"."""
        names = _region_names(place)

        def same(o: str) -> bool:
            s = re.sub(r"\([^)]*\)", " ", o)
            head, _, tail = s.rpartition(",")
            return norm(head if head and _countries_in(tail) == {place["country"]} else s) in names
        return _pick(q, same)

    def near_home(self, q: Question) -> bool:
        """Is the office in the home area? By the place the question names, else by the post's cities."""
        m = re.search(r"\bin (?:the )?([A-Z].*)", self.label(q))
        places = [p for p in _places(_CUT.split(m.group(1))[0]) if p["city"] or p["region"]] if m else []
        places = places or [p for p in json.loads(self.post.get("locations") or "[]") if p.get("city")]
        return bool(places) and all(self.is_home(p) for p in places)

    # --- which country a question is about ---

    def post_countries(self) -> set[str]:
        """Countries the post covers; "?" stands for anywhere else it's open to."""
        out = {p.get("country") for p in json.loads(self.post.get("locations") or "[]")} - {None}
        for s in json.loads(self.post.get("remote_scope") or "[]"):
            out |= {s} if len(s) == 2 else {"CA", "US"} if s == "north_america" else {"?"}
        return out or ({self.post["country"]} if self.post.get("country") else set())

    def countries(self, q: Question) -> set[str] | Result:
        """Named in the question, "that country" from the question before it, else the post's."""
        text = self.label(q)
        named = _countries_in(text) or ({"US"} if re.search(r"\btn\b", text, re.I) else set())
        if not named and re.search(r"\bthat country\b", text, re.I):
            want = self.bank.get("work-country")
            return _countries_in(want) if want else Result("unfilled", ref="work-country")
        return named or self.post_countries()

    def slot(self, eid: str, country: str) -> tuple | None:
        """(value, ID) of a by-country answer. A country the entry doesn't list yet counts as unfilled."""
        e = self.bank.entry(eid)
        return None if e is None or country == "?" else (e.slots().get(f"{eid}.{country}"), f"{eid}.{country}")

    def per_country(self, countries: set[str] | Result, value_of) -> Result:
        """One answer for all the countries. `value_of(country)` gives (value, ID), or None when no rule
        applies. Answers that differ go to the matcher, which may not choose between them either."""
        if isinstance(countries, Result):
            return countries
        got = [value_of(c) for c in sorted(countries)]
        if not got or None in got:
            return UNSURE
        empty = next((ref for v, ref in got if v is None), None)
        if empty:
            return Result("unfilled", ref=empty)
        return Result("answer", got[0][0], "bank", got[0][1]) if all(v == got[0][0] for v, _ in got) else UNSURE

    # --- the bank ---

    def from_bank(self, q: Question, hits: list[Entry]) -> Result:
        own = [e for e in hits if e.employer]
        hits = own or hits
        ids = {e.id for e in hits}
        if ids & ELIGIBILITY:
            return self.eligibility(q, ids)
        if len(hits) != 1:
            return UNSURE if hits else UNKNOWN
        e = hits[0]
        if e.id == "pay-minimum":
            return self.pay_range(q)
        if e.id == "previously-employed" and (role := self.past_employer(q)):
            return _answer(fit(q, True) if role is not UNSURE else None, "brand", getattr(role, "id", None))
        if e.id == "previously-employed" and e.value is None:      # the brand is the owner's whole work history
            return _answer(fit(q, False, statements=True), "brand", "brand.roles") if self.asks_this_employer(q) else UNSURE
        if e.id == "on-site" and not self.near_home(q):
            return UNSURE
        if e.by_country is not None:
            res = self.per_country(self.countries(q), lambda c: self.slot(e.id, c))
        else:
            res = Result("answer", e.value, "bank", e.id) if e.value is not None else Result("unfilled", ref=e.id)
        if res.state == "unfilled" and e.id == "work-permit-expiry" and q.type == "text" and q.required:
            ref = res.ref.replace(e.id, "work-status")
            if (have := _status(self.bank.get(ref) or "")) and have <= _SETTLED_STATUS:
                return _answer("N/A", "bank", ref)   # no permit to expire
        return res if res.state != "answer" else self.fitted(q, e, res)

    def fitted(self, q: Question, e: Entry, res: Result) -> Result:
        v = res.value
        if e.id == "earliest-start":
            v = self.start_date(v)
        elif e.id == "how-heard" and q.type not in CHOICE:
            v = v[0]
        elif e.id == "security-clearance" and _is_yes_no(q):
            level = re.search(r"\b(top secret|secret|reliability|confidential)\b", norm(q.label))
            v = False if norm(v) == "none" else True if not level or level[1] == norm(v) else None
        elif e.id == "security-clearance" and q.type in CHOICE and norm(v) == "none":
            hit = _pick(q, lambda o: norm(o) == "none" or re.search(r"\b(not|don't) have\b.*clearance|^no .*clearance", norm(o)))
            return _answer(_as(q, hit), "bank", res.ref)
        elif e.id in ("work-from", "work-country") and q.type in CHOICE:
            return _answer(_as(q, self.place_choice(q, v)), "bank", res.ref)
        return _answer(fit(q, v, statements=True), "owner" if e.id.startswith("owner-") else "bank", res.ref)

    def place_choice(self, q: Question, value: str) -> str | None:
        """The option for the place the owner would work from; "not listed" when the list really lacks it."""
        want = (_places(value) or [None])[0]
        if not want or not want["country"]:
            return None
        listed = [(o, p[0]) for o in q.options if len(p := _places(re.sub(r"\([^)]*\)", " ", o.label))) == 1]
        hit = self.region_option(q, want) if want["region"] else None
        if hit is None:
            same = [o.value for o, p in listed if p == {"city": None, "region": None, "country": want["country"]}]
            hit = same[0] if len(same) == 1 else None
        near = any(p["country"] == want["country"] and p["region"] in (None, want["region"]) for _, p in listed)
        return hit or (None if near else _pick(q, lambda o: re.search(r"\bnot listed\b", norm(o))))

    def start_date(self, v: str) -> str:
        """A date, or "3 weeks" counted from today. A date already past means today."""
        if m := re.fullmatch(r"(?:in )?(\d+) (day|week|month)s?", norm(v)):
            return (self.today + timedelta(days=int(m[1]) * {"day": 1, "week": 7, "month": 30}[m[2]])).isoformat()
        try:
            return max(date.fromisoformat(v), self.today).isoformat()
        except ValueError:
            return v

    def asks_this_employer(self, q: Question) -> bool:
        """Whether a past-employment question is about the posting's employer, not any employer, tool or field."""
        name = (norm(self.post.get("company")).split() or [""])[0]
        label = norm(q.label)
        return bool(re.search(r"\b(here|us|our company|this company)\b", label)
                    or name and re.search(rf"(?<!\w){re.escape(name)}(?!\w)", label))

    def past_employer(self, q: Question):
        """A brand role at the employer in question; UNSURE when the names only partly match."""
        company, label = norm(self.post.get("company")), norm(q.label)
        for r in self.brand.roles:
            name = norm(r.employer)
            if re.search(rf"(?<!\w){re.escape(name)}(?!\w)", f"{company} | {label}"):
                return r if name == company else UNSURE
            if company and re.search(rf"(?<!\w){re.escape(company)}(?!\w)", name):
                return UNSURE
        return None

    def pay_range(self, q: Question) -> Result:
        """Comfortable with a stated range that reaches the owner's minimum; below it, it's the owner's call."""
        comp = geo.parse_comp(q.label)
        where = {"CAD": {"CA"}, "USD": {"US"}}.get(comp["currency"]) or self.countries(q)
        res = self.per_country(where, lambda c: self.slot("pay-minimum", c))
        if res.state != "answer":
            return res
        top = comp["comp_max"] or 0
        return _answer(fit(q, True) if top >= 10000 and top >= res.value else None, "bank", res.ref)

    # --- work eligibility: separate by country and by what is asked ---

    def eligibility(self, q: Question, ids: set[str]) -> Result:
        label = norm(q.label)
        if ids - ELIGIBILITY:
            return UNSURE
        if "citizenship" in ids:
            return self.citizenship(q, label) if len(ids) == 1 else UNSURE
        if "work-status" in ids:
            return self.work_status(q)
        auth = "work-authorization-now" if "work-authorization-now" in ids else "work-authorization"
        asks_sponsor, asks_auth = bool(ids & {"sponsorship", "visa-support"}), bool(ids & {"work-authorization", auth})
        without = re.search(r"\bwithout\b.*(sponsor|support|assist|visa)", label)
        needs = re.search(r"\b(require|need|request)\w*\b.*(sponsor|support|assist|help|letter|petition|\btn\b)|"
                          r"(sponsor|support)\w*\b.*\b(required|needed)\b", label)
        negated = re.search(r"\b(not|never)\b|n't\b", norm(self.label(q)))

        def value_of(c: str):
            a, s = self.slot(auth, c), self.sponsor_slot(c, "visa-support" in ids)
            if negated or a is None or s is None:
                return None
            if asks_sponsor and without:   # "authorized to work without sponsorship": both have to hold
                empty = next((ref for v, ref in (a, s) if v is None), None)
                return (None, empty) if empty else (False, a[1]) if not a[0] else (not s[0], s[1])
            if asks_sponsor and needs and not asks_auth:
                return s
            return a if asks_auth and not asks_sponsor else None

        res = self.per_country(self.countries(q), value_of)
        if res.state != "answer":
            return res
        value = fit(q, res.value)
        if value is None and q.type in CHOICE and asks_sponsor and not without:
            value = _as(q, self.sponsor_option(q, res.value))
        return _answer(value, "bank", res.ref)

    def sponsor_slot(self, country: str, support: bool) -> tuple | None:
        """The sponsorship answer. A question that names TN or any employer support has its own entry where the
        bank keeps one for that country, and is never answered from the general one there."""
        e = self.bank.entry("visa-support") if support else None
        return self.slot("visa-support" if e and f"visa-support.{country}" in e.slots() else "sponsorship", country)

    def sponsor_option(self, q: Question, needed: bool) -> str | None:
        """The one option that says sponsorship is needed, or isn't."""
        def says(o: str) -> bool | None:
            s = norm(o)
            return not re.search(r"(\b(without|not|never|no)\b|n't\b).*sponsor", s) if "sponsor" in s else None
        return _pick(q, lambda o: says(o) is needed)

    def work_status(self, q: Question) -> Result:
        """Forms that offer statuses. An option counts only when it names the same status and nothing more."""
        countries = self.countries(q)
        auth = self.per_country(countries, lambda c: self.slot("work-authorization", c))
        if q.type in CHOICE and any("sponsor" in norm(o.label) for o in q.options):
            need = self.per_country(countries, lambda c: self.slot("sponsorship", c))
            if auth.state != "answer" or need.state != "answer":
                return auth if auth.state != "answer" else need
            hit = self.sponsor_option(q, need.value) if auth.value or need.value else None
            return _answer(_as(q, hit), "bank", need.ref)
        res = self.per_country(countries, lambda c: self.slot("work-status", c))
        if res.state != "answer" or q.type not in CHOICE:
            return res if res.state != "answer" else _answer(fit(q, res.value), "bank", res.ref)
        have = _status(res.value)
        hit = _pick(q, lambda o: _same(o, res.value) or (len(have) == 1 and not _NEG.search(norm(o)) and _status(o) == have))
        if hit is None and have and have <= _SETTLED_STATUS and not any(_status(o.label) & have for o in q.options) \
                and auth.state == "answer" and auth.value:   # "I can lawfully work in Canada", with no condition attached
            hit = _pick(q, lambda o: re.fullmatch(r"(yes, )?i (can|may|am) (lawfully|legally|authori[sz]ed to|eligible to) "
                                                  r"work( in [a-z .]+)?", norm(o)))
        return _answer(_as(q, hit), "bank", res.ref)

    def citizenship(self, q: Question, label: str) -> Result:
        have = self.bank.get("citizenship")
        if not have:
            return Result("unfilled", ref="citizenship")
        mine = set().union(*(_countries_in(x) for x in have))
        if _is_yes_no(q):
            named = _countries_in(self.label(q))
            clear = len(named) == 1 and len(mine) == len(have) and not re.search(r"\b(or|and|not)\b|resident", label)
            return _answer(fit(q, named <= mine) if clear else None, "bank", "citizenship")
        if q.type in CHOICE:
            hits = [o.value for o in q.options if len(c := _countries_in(o.label)) == 1 and c <= mine and not _NEG.search(norm(o.label))
                    and "resident" not in norm(o.label)]
            return _answer(hits or None if q.type == "multiselect" else hits[0] if len(hits) == 1 else None, "bank", "citizenship")
        return _answer(fit(q, have), "bank", "citizenship")

    def eligible_refs(self, q: Question) -> set[str]:
        """The answers a matcher may cite on a work-eligibility question: only for what it asks and for its own
        countries, and none at all when one of the things it asks is unfilled or differs between them."""
        countries, label = self.countries(q), norm(q.label)
        if isinstance(countries, Result) or not countries or "?" in countries:
            return set()
        asked = {e.id for e in self.bank.answers if e.id in ELIGIBILITY and (e.exact(label) or e.pattern(label))}
        support = "visa-support" in asked
        if any("sponsor" in norm(o.label) for o in q.options):
            asked.add("sponsorship")
        out: set[str] = set()
        for eid in (asked - {"visa-support"}) | ({"sponsorship"} if support else set()) or ELIGIBILITY - {"visa-support"}:
            if eid == "citizenship":
                got = [(self.bank.get(eid), eid)]
            else:
                got = [self.sponsor_slot(c, support) if eid == "sponsorship" else self.slot(eid, c) for c in countries]
            if None not in got and got[0][0] is not None and all(v == got[0][0] for v, _ in got):
                out |= {ref for _, ref in got}
            elif asked:
                return set()
        return out

    # --- the last resort ---

    def neutral(self, q: Question, ref: str | None):
        """An option or wording the form offers that claims nothing, or None."""
        if is_sensitive(q) and not is_eeo(q):
            return None
        if q.type in CHOICE:
            hit = next((o.value for o in q.options if _DECLINE.search(norm(o.label))), None)
            if hit is None and (e := self.bank.entry("how-heard")) and e.pattern(norm(q.label)):
                hit = _pick(q, lambda o: norm(o) == "other")
            return _as(q, hit)
        if q.type in ("text", "url") and (ref or "").startswith("brand.links.") and re.search(
                r"\b(write|enter|put|type|say|use)\b.{0,12}\bn/?a\b", norm(f"{q.label} {q.help or ''}")):
            return "N/A"   # what the form asks for when there is no such profile
        return None


# --- storage ---------------------------------------------------------------------------------

def _app(conn, app_id: int):
    return conn.execute("SELECT * FROM applications WHERE id = ?", (app_id,)).fetchone()


def _post(conn, post_id: str) -> dict:
    return dict(conn.execute("SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone())


def _form(conn, app_id: int) -> Form | None:
    r = conn.execute("SELECT form FROM application_forms WHERE application_id = ?", (app_id,)).fetchone()
    return Form.from_dict(json.loads(r["form"])) if r else None


def _rows(conn, app_id: int) -> dict:
    return {r["question_id"]: r for r in conn.execute("SELECT * FROM application_answers WHERE application_id = ?", (app_id,))}


def _put(conn, app_id: int, q: Question, value, origin: str, ref: str | None = None) -> None:
    conn.execute("INSERT OR REPLACE INTO application_answers (application_id, question_id, label, value, origin, answer_id, "
                 "updated_at) VALUES (?,?,?,?,?,?,?)",
                 (app_id, q.id, q.label, None if value is None else json.dumps(value, ensure_ascii=False), origin, ref, db.now()))


def _close(conn, app_id: int, q: Question, facts: Facts, ref: str | None = None) -> str:
    """No answer was found: a neutral option, blank, or missing."""
    v = facts.neutral(q, ref)
    origin = "neutral" if v is not None else "missing" if q.required else "blank"
    _put(conn, app_id, q, v, origin, ref if origin == "missing" else None)
    return origin


def _document(conn, variant_id: str | None) -> str | None:
    """The variant's PDF, when the file is there."""
    r = conn.execute("SELECT pdf_path FROM variants WHERE id = ?", (variant_id,)).fetchone() if variant_id else None
    return r["pdf_path"] if r and r["pdf_path"] and (db.ROOT / r["pdf_path"]).exists() else None


def facts_for(conn, app, *, brand=None, bank=None, today: date | None = None) -> Facts:
    return Facts(brand or brand_mod.load(), bank or load_bank(), _post(conn, app["post_id"]),
                 _document(conn, app["resume_variant_id"]), _document(conn, app["cover_variant_id"]), today or date.today())


def _employer(post) -> str:
    return norm(post["company"]) or f"{post['ats']}:{post['board_key']}"


def _written_before(conn, post: dict, q: Question) -> str | None:
    """The text saved for the same question at the same employer, if it still fits the limits."""
    for r in conn.execute("SELECT w.label, w.value, p.company, p.ats, p.board_key FROM application_answers w "
                          "JOIN applications a ON a.id = w.application_id JOIN posts p ON p.id = a.post_id "
                          "WHERE w.origin = 'written' ORDER BY w.updated_at DESC, w.application_id DESC").fetchall():
        if norm(r["label"]) == norm(q.label) and _employer(r) == _employer(post) and not _text_problems(q, json.loads(r["value"])):
            return json.loads(r["value"])
    return None


def _still_valid(facts: Facts, q: Question, row) -> bool:
    """An agent's earlier answer stands while the question is the same, the form still takes it, and the
    fact it cited is still there."""
    value = json.loads(row["value"])
    if norm(row["label"]) != norm(q.label):
        return False
    if row["origin"] == "written":
        return is_open(q) and not _text_problems(q, value)
    if not _fact(facts, row["answer_id"])[0] or (is_eligibility(q) and row["answer_id"] not in facts.eligible_refs(q)):
        return False
    if q.type in CHOICE:
        return set(value if isinstance(value, list) else [value]) <= {o.value for o in q.options}
    return isinstance(value, bool) == (q.type == "boolean")


def _missing(conn, app_id: int, form: Form) -> list[dict]:
    rows = _rows(conn, app_id)
    return [{"question_id": q.id, "label": q.label, "type": q.type,
             **({"answer_id": rows[q.id]["answer_id"]} if rows[q.id]["answer_id"] else {})}
            for q in form.questions if q.id in rows and rows[q.id]["origin"] == "missing"]


# --- the steps -------------------------------------------------------------------------------

def resolve(conn, app_id: int, *, read=None, brand=None, bank=None, today: date | None = None) -> dict:
    """Read the form and answer what code can. `read(post) -> Form` defaults to the post's ATS reader.
    Running it again re-reads the form and keeps agents' answers that still fit."""
    app = _app(conn, app_id)
    if app is None:
        return {"status": "not_found", "app_id": app_id}
    if app["status"] not in OPEN_STATES:
        return {"status": "bad_state", "app_id": app_id, "state": app["status"]}
    try:
        facts = facts_for(conn, app, brand=brand, bank=bank, today=today)
    except FileNotFoundError:
        return {"status": "no_brand", "app_id": app_id}
    post = facts.post
    if read is None:
        ats = post["ats"] or post["source"]
        try:
            read = importlib.import_module(f"elastic_match.forms.{ats}").read
        except ModuleNotFoundError:
            return {"status": "unsupported", "app_id": app_id, "ats": ats}
    conn.commit()   # no open write while the form is fetched
    try:
        form = read(post)
    except (Blocked, SchemaChanged) as e:
        return {"status": "blocked" if isinstance(e, Blocked) else "schema_changed", "app_id": app_id, "notes": str(e)[:300]}
    old = _rows(conn, app_id)
    conn.execute("INSERT OR REPLACE INTO application_forms (application_id, form, read_at) VALUES (?,?,?)",
                 (app_id, json.dumps(form.as_dict(), ensure_ascii=False), db.now()))
    if form.status == "closed":
        conn.commit()
        return {"status": "closed", "app_id": app_id}
    conn.execute("DELETE FROM application_answers WHERE application_id = ?", (app_id,))
    settled, left = Counter(), Counter()
    for q in form.questions:
        res, prev = facts.settle(q), old.get(q.id)
        if res.state == "answer":
            _put(conn, app_id, q, res.value, res.origin, res.ref)
            settled[res.origin] += 1
            continue
        if prev and prev["origin"] in ("matcher", "written") and _still_valid(facts, q, prev):
            _put(conn, app_id, q, json.loads(prev["value"]), prev["origin"], prev["answer_id"])
            settled[prev["origin"]] += 1
            continue
        agent, label = agent_for(q), norm(q.label)
        wanted = agent and res.state != "unfilled" and (q.required or res.state == "unsure" or (
            agent == "writer" and facts.bank.settings.write_optional and _OPEN.search(label) and not _CONDITIONAL.search(label)))
        if not wanted:
            settled[_close(conn, app_id, q, facts, res.ref)] += 1
        elif agent == "writer" and (text := _written_before(conn, post, q)):
            _put(conn, app_id, q, text, "written")
            settled["written"] += 1
        else:
            left[agent] += 1
    conn.commit()
    return {"status": "ok", "app_id": app_id, "questions": len(form.questions), "settled": dict(settled),
            "left": {"matcher": left["matcher"], "writer": left["writer"]}, "missing": _missing(conn, app_id, form)}


def _waiting(conn, agent: str, app_ids: list[int] | None = None):
    """(application, its questions waiting for this agent), oldest application first."""
    for a in conn.execute(f"SELECT a.* FROM applications a JOIN application_forms f ON f.application_id = a.id "
                          f"WHERE a.status IN ({','.join('?' * len(OPEN_STATES))}) ORDER BY a.id", OPEN_STATES).fetchall():
        if app_ids and a["id"] not in app_ids:
            continue
        rows = _rows(conn, a["id"])
        qs = [q for q in _form(conn, a["id"]).questions if q.id not in rows and agent_for(q) == agent]
        if qs:
            yield a, qs


_WITHHELD = ("brand.email", "brand.phone", "address")   # the matcher needs to know they exist, not what they are


def _identity(b: brand_mod.Brand) -> dict:
    pub = b.identity.public
    facts = {"brand.name": b.identity.name, "brand.email": pub.email, "brand.phone": pub.phone, "brand.city": pub.city,
             **{f"brand.links.{k}": v for k, v in pub.links.items()}}
    return {k: v for k, v in facts.items() if v}


def _fact(facts: Facts, ref: str | None) -> tuple[bool, object]:
    """(is this a known, filled fact?, its value). Items of the inventory have no single value: None."""
    v = facts.bank.get(ref or "")
    v = v if v is not None else _identity(facts.brand).get(ref)
    return v is not None or ref in set(brand_mod.all_ids(facts.brand)), v


def pull(conn, agent: str, app_ids: list[int] | None = None, limit: int = 20, *, brand=None, bank=None) -> dict:
    """The next batch for an agent: up to `limit` questions. Saved ones leave the queue."""
    try:
        b = brand or brand_mod.load()
    except FileNotFoundError:
        return {"status": "no_brand"}
    bank = bank or load_bank()
    items, posts, asked = [], {}, set()
    for a, qs in _waiting(conn, agent, app_ids):
        facts = Facts(b, bank, _post(conn, a["post_id"]))
        post = facts.post
        for q in qs:
            key = (_employer(post), norm(q.label))
            if len(items) >= limit or (agent == "writer" and key in asked):   # one text per employer and question
                continue
            asked.add(key)
            item = {"app_id": a["id"], "question_id": q.id, "label": q.label, **({"help": q.help} if q.help else {}), "type": q.type}
            if agent == "matcher":
                item |= {"company": post["company"], "post_location": post["location_raw"]}
                if q.type in (*CHOICE, "boolean"):
                    item["options"] = [o.label for o in q.options] or ["Yes", "No"]
                if is_eligibility(q):
                    item["only_facts"] = sorted(facts.eligible_refs(q))
            else:
                item |= {"required": q.required, **limits(q)}
                posts[a["id"]] = {"title": post["title"], "company": post["company"], "text": trim_description(post["description_text"])}
            items.append(item)
    if not items:
        return {"status": "empty"}
    out = {"status": "ok", "inventory": _rel(brand_mod.INVENTORY), "questions": items}
    if agent == "writer":
        return out | {"posts": posts}
    known = [{"id": k, "value": "(filled)" if k in _WITHHELD else v} for k, v in _identity(b).items()]
    known += [{"id": k, "asks": e.ask, "value": "(filled)" if k in _WITHHELD else v}
              for e in bank.answers for k, v in e.slots().items() if v is not None]
    return out | {"facts": known}


class _Match(_M):
    app_id: int
    question_id: str
    answer_id: str | None = None
    option: str | list[str] | None = None
    fact_id: str | None = None
    none: bool = False

    @model_validator(mode="after")
    def _one(self):
        if (self.answer_id is not None) + (self.option is not None) + self.none != 1 or (self.option is None) != (self.fact_id is None):
            raise ValueError("return answer_id, or option with fact_id, or none: true")
        return self


class _Written(_M):
    app_id: int
    question_id: str
    text: str | None = None
    none: bool = False

    @model_validator(mode="after")
    def _one(self):
        if (self.text is not None) == self.none:
            raise ValueError("return text, or none: true")
        return self


def _match(facts: Facts, q: Question, m: _Match) -> tuple[object, str | None]:
    """(value, problem) for a matcher's answer."""
    ref = m.answer_id or m.fact_id
    known, v = _fact(facts, ref)
    if not known:
        return None, f"unknown or unfilled fact {ref!r}"
    if is_eligibility(q) and ref not in facts.eligible_refs(q):
        return None, f"{ref} can't settle this question: cite one of its only_facts, or return none"
    if is_sensitive(q) and facts.bank.get(ref) is None:
        return None, "a legal question needs an answer from the bank, not a brand fact"
    if m.answer_id:
        value = fit(q, v)
        return value, None if value is not None else f"{ref} doesn't fit the question as it is: pick a listed option, or return none"
    if q.type == "boolean":
        said = norm(m.option) if isinstance(m.option, str) else ""
        return (said == "yes", None) if said in ("yes", "no") else (None, "the option must be Yes or No")
    if q.type not in CHOICE:
        return None, "this question has no options: return an answer_id or none"
    labels = m.option if isinstance(m.option, list) else [m.option]
    if not labels or (q.type == "select" and len(labels) != 1):
        return None, "pick one option"
    picked = [_pick(q, lambda o, x=x: norm(o) == norm(x)) for x in labels]
    if None in picked:
        return None, f"not a listed option: {[x for x, p in zip(labels, picked) if p is None]}"
    if any(_DECLINE.search(norm(x)) for x in labels):
        return None, "code picks neutral options itself: return none"
    return (list(dict.fromkeys(picked)) if q.type == "multiselect" else picked[0]), None


def _text_problems(q: Question, text: str) -> list[str]:
    lim, out = limits(q), []
    if not text:
        return ["empty text"]
    if (n := len(text.split())) > lim.get("max_words", n):
        out.append(f"{n} words, at most {lim['max_words']}")
    if len(text) > lim.get("max_chars", len(text)):
        out.append(f"{len(text)} characters, at most {lim['max_chars']}")
    if re.search(r"\[[A-Za-z][^\]\d]*\]|\{\{|\bTODO\b", text):
        out.append("holds a placeholder")
    return out


def save(conn, agent: str, answers, *, brand=None, bank=None) -> dict:
    """Check and store an agent's answers. Good ones are saved even when others are rejected."""
    if isinstance(answers, dict):
        answers = answers.get("answers", [answers])
    if not isinstance(answers, list):
        return {"status": "rejected", "saved": 0, "none": 0, "problems": ["send a JSON list of answers"]}
    try:
        b, bank = brand or brand_mod.load(), bank or load_bank()
    except FileNotFoundError:
        return {"status": "no_brand"}
    waiting = {(a["id"], q.id): (_post(conn, a["post_id"]), q) for a, qs in _waiting(conn, agent) for q in qs}
    saved, none, problems = 0, 0, []
    for n, raw in enumerate(answers):
        try:
            m = (_Match if agent == "matcher" else _Written).model_validate(raw)
        except ValidationError as e:
            problems.append(f"[{n}] {'; '.join(_errors(e))}")
            continue
        key, where = (m.app_id, m.question_id), f"[{n}] app {m.app_id} {m.question_id}"
        if key not in waiting:
            problems.append(f"{where}: not a question waiting for the {agent}")
            continue
        post, q = waiting[key]
        facts = Facts(b, bank, post)
        if m.none:
            _close(conn, m.app_id, q, facts)
            del waiting[key]
            none += 1
        elif agent == "matcher":
            value, problem = _match(facts, q, m)
            if problem:
                problems.append(f"{where}: {problem}")
                continue
            _put(conn, m.app_id, q, value, "matcher", m.answer_id or m.fact_id)
            del waiting[key]
            saved += 1
        else:
            one_line = " ".join(m.text.split())
            text = m.text.strip() if q.type == "textarea" else one_line
            if bad := _text_problems(q, text):
                problems.append(f"{where}: {'; '.join(bad)}")
                continue
            for k, (p2, q2) in list(waiting.items()):   # also the same question on this employer's other forms
                if k == key or (norm(q2.label) == norm(q.label) and _employer(p2) == _employer(post) and not _text_problems(q2, text)):
                    _put(conn, k[0], q2, text if q2.type == "textarea" else one_line, "written")
                    del waiting[k]
                    saved += 1
    conn.commit()
    status = "ok" if not problems else "partial" if saved or none else "rejected"
    return {"status": status, "saved": saved, "none": none, **({"problems": problems} if problems else {})}


def finish(conn, app_id: int, *, brand=None, bank=None) -> dict:
    """Close what no one answered, and say whether the application can be filled. Leaves its status alone."""
    app, form = _app(conn, app_id), _form(conn, app_id)
    if app is None:
        return {"status": "not_found", "app_id": app_id}
    if app["status"] not in OPEN_STATES:
        return {"status": "bad_state", "app_id": app_id, "state": app["status"]}
    if form is None or form.status == "closed":
        return {"status": "closed" if form else "not_resolved", "app_id": app_id}
    try:
        facts = facts_for(conn, app, brand=brand, bank=bank)
    except FileNotFoundError:
        return {"status": "no_brand", "app_id": app_id}
    rows = _rows(conn, app_id)
    for q in form.questions:
        if q.id not in rows:
            _close(conn, app_id, q, facts)
    conn.commit()
    missing = _missing(conn, app_id, form)
    return {"status": "missing", "app_id": app_id, "questions": missing} if missing else {"status": "ready", "app_id": app_id}


# --- the owner's turn ------------------------------------------------------------------------

_OWNER_HEAD = """\
# Questions that are holding applications up. Fill in `answer` and run
#     python -m elastic_match.answers import
# Leave `answer: null` to skip one. Where `options` are listed, copy one word for word (or a list of them).
"""


def _owner_items(p: Path) -> list[dict]:
    return (yaml.safe_load(p.read_text(encoding="utf-8")) or {}).get("questions") or []


def owner_answers(conn, path: Path | str | None = None, *, bank=None) -> dict:
    """Write the missing questions of all parked applications to one file, each question once. Answers
    already typed into an earlier copy of the file are kept."""
    bank, p = bank or load_bank(), Path(path or OWNER_FILE)
    typed = {x["key"]: x.get("answer") for x in _owner_items(p)} if p.exists() else {}
    items: dict[str, dict] = {}
    documents: set[int] = set()
    for a in conn.execute("SELECT * FROM applications WHERE status = 'parked' ORDER BY id").fetchall():
        form, rows, post = _form(conn, a["id"]), _rows(conn, a["id"]), _post(conn, a["post_id"])
        for q in form.questions if form else ():
            r = rows.get(q.id)
            if r is None or r["origin"] != "missing":
                continue
            if q.type == "file":   # nothing the owner can type
                documents.add(a["id"])
                continue
            entry, company = bank.entry((r["answer_id"] or "").split(".")[0]), norm(post["company"])
            own = is_open(q) or is_eligibility(q) or bool(company and company in norm(q.label))   # true for this employer only
            key = r["answer_id"] if entry else norm(q.label) + (f" @ {company}" if own else "")
            if key not in items:
                about = {"fills": r["answer_id"], "asks": entry.ask, "kind": entry.kind} if entry else {
                    "help": q.help, "type": q.type, "employer": post["company"] if own else None,
                    "options": [o.label for o in q.options] or None}
                items[key] = {"key": key, "question": q.label, **{k: v for k, v in about.items() if v is not None},
                              "applications": [], "answer": typed.get(key)}
            if a["id"] not in items[key]["applications"]:
                items[key]["applications"].append(a["id"])
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(_OWNER_HEAD + yaml.safe_dump({"questions": list(items.values())}, allow_unicode=True, sort_keys=False, width=110),
                 encoding="utf-8")
    out = {"status": "ok", "file": _rel(p), "questions": len(items), "applications": len({i for x in items.values() for i in x["applications"]})}
    return out | ({"missing_documents": sorted(documents)} if documents else {})


def _scalar(v) -> str:
    """A value as one line of YAML (JSON is YAML)."""
    return ("yes" if v else "no") if isinstance(v, bool) else "null" if v is None else json.dumps(v, ensure_ascii=False)


def _set_slot(text: str, ref: str, v) -> str:
    """Set one answer in the bank's text, keeping the owner's comments and layout."""
    eid, _, country = ref.partition(".")
    lines = text.split("\n")
    start = next((n for n, l in enumerate(lines) if re.match(rf"\s*- id:\s*['\"]?{re.escape(eid)}['\"]?\s*(#.*)?$", l)), len(lines))
    for n in range(start + 1, len(lines)):
        if re.match(r"\s*- id:", lines[n]):
            break
        if not country and (m := re.match(r"\s*value:", lines[n])) or country and (m := re.match(rf"\s+{country}:(?=\s|$)", lines[n])):
            lines[n] = f"{m[0]} {_scalar(v)}"
            break
        if country and (m := re.match(r"(\s*by_country:\s*)(\{.*\})\s*(#.*)?$", lines[n])):
            slots = yaml.safe_load(m[2]) | {country: v}
            lines[n] = m[1] + "{" + ", ".join(f"{k}: {_scalar(x)}" for k, x in slots.items()) + "}"
            break
    return "\n".join(lines)


def _owner_entry(x: dict, bank: Bank) -> dict:
    """A new bank entry for a question no entry covers."""
    v, options = x["answer"], x.get("options") or []
    if options:
        said = [("yes" if y else "no") if isinstance(y, bool) else str(y) for y in (v if isinstance(v, list) else [v])]
        picked = [next((o for o in options if norm(o) == norm(s)), None) for s in said]
        if None in picked or (x.get("type") == "select" and len(picked) != 1):
            raise ValueError("the answer must be one of the options, word for word")
        if {norm(o) for o in options} == {"yes", "no"} and len(picked) == 1:
            kind, v = "yes-no", norm(picked[0]) == "yes"
        else:
            kind, v = ("list", picked) if len(picked) > 1 else ("text", picked[0])
    else:
        kind = {"boolean": "yes-no", "number": "number", "date": "date"}.get(x.get("type"), "text")
    slug = "-".join(re.findall(r"[a-z0-9]+", norm(x["question"]))[:7]) or "question"
    eid, n = f"owner-{slug}", 2
    while bank.entry(eid):
        eid, n = f"owner-{slug}-{n}", n + 1
    e = {"id": eid, "ask": x["question"], "kind": kind, "value": _typed(v, kind, eid), "covers": [x["question"]]}
    return e | ({"employer": x["employer"]} if x.get("employer") else {})


def import_answers(path: Path | str | None = None, bank_path: Path | str | None = None) -> dict:
    """Write the owner's answers into the bank, so the same question never blocks twice. Returns the
    applications that asked: resolve them again."""
    p, bp = Path(path or OWNER_FILE), Path(bank_path or BANK)
    if not p.exists():
        return {"status": "no_file", "file": _rel(p)}
    try:
        items = _owner_items(p)
        text = (bp if bp.exists() else TEMPLATE).read_text(encoding="utf-8")
        bank = _parse_bank(text)
    except (ValueError, AttributeError, yaml.YAMLError) as e:
        return {"status": "invalid", "errors": _errors(e)}
    done, skipped, apps, problems = 0, 0, set(), []
    for x in items:
        if x.get("answer") in (None, "", []):
            skipped += 1
            continue
        try:
            if ref := x.get("fills"):
                entry = bank.entry(ref.split(".")[0])
                if entry is None:
                    raise ValueError(f"the bank has no entry {ref}")
                want = _typed(x["answer"], entry.kind, ref)
                new = _set_slot(text, ref, want)
            else:
                made = _owner_entry(x, bank)
                ref, want = made["id"], made["value"]
                before = next((e for e in bank.answers if e.id.startswith("owner-") and e.exact(norm(x["question"]))
                               and norm(e.employer) == norm(x.get("employer")) and e.kind == made["kind"]), None)
                if before:   # answered earlier: replace it
                    ref = before.id
                    new = _set_slot(text, ref, want)
                else:
                    block = "\n    ".join(f"{k}: {v if k in ('id', 'kind') else _scalar(v)}" for k, v in made.items())
                    new = f"{text.rstrip()}\n  - {block}\n"
            changed = _parse_bank(new)
            if want is None or changed.get(ref) != want:
                raise ValueError(f"couldn't place it in the bank: set {ref} there by hand")
        except (ValueError, yaml.YAMLError) as e:
            problems.append(f"{x.get('question')}: {'; '.join(_errors(e))}")
            continue
        text, bank, done = new, changed, done + 1
        apps |= set(x.get("applications") or [])
    if done:
        bp.parent.mkdir(parents=True, exist_ok=True)
        tmp = bp.with_suffix(".tmp.yaml")   # still matches the brand/*.yaml git-ignore rule
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(bp)
    return {"status": "ok" if not problems else "partial" if done else "rejected", "imported": done, "unanswered": skipped,
            "applications": sorted(apps), **({"problems": problems} if problems else {})}


def main(argv=None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="python -m elastic_match.answers")
    ap.add_argument("cmd", choices=["init", "check", "resolve", "pull", "save", "finish", "owner-answers", "import"])
    ap.add_argument("--app", type=int, nargs="+")
    ap.add_argument("--agent", choices=["matcher", "writer"])
    ap.add_argument("--limit", type=int, default=20)
    ap.add_argument("--file")
    ap.add_argument("--db")
    ap.add_argument("--input", help="read the JSON from this file instead of stdin")
    a = ap.parse_args(argv)
    db.use_input(a.input)
    if a.cmd in ("pull", "save") and not a.agent:
        ap.error(f"{a.cmd} needs --agent")
    if a.cmd in ("resolve", "finish") and not a.app:
        ap.error(f"{a.cmd} needs --app")
    try:
        if a.cmd in ("init", "check", "import"):
            outs = [init() if a.cmd == "init" else check(a.file) if a.cmd == "check" else import_answers(a.file)]
        else:
            conn = db.connect(a.db)
            if a.cmd in ("resolve", "finish"):
                outs = [(resolve if a.cmd == "resolve" else finish)(conn, i) for i in a.app]
            elif a.cmd == "pull":
                outs = [pull(conn, a.agent, a.app, a.limit)]
            elif a.cmd == "save":
                sys.stdin.reconfigure(encoding="utf-8")
                outs = [save(conn, a.agent, json.load(sys.stdin))]
            else:
                outs = [owner_answers(conn, a.file)]
    except (ValueError, yaml.YAMLError) as e:   # a broken brand, bank or owner file, or bad JSON on stdin
        outs = [{"status": "invalid", "errors": _errors(e)}]
    for out in outs:
        print(json.dumps(out, ensure_ascii=False))
    return 0 if all(o["status"] in ("ok", "exists", "ready", "missing", "closed", "empty") for o in outs) else 1


if __name__ == "__main__":
    sys.exit(main())
