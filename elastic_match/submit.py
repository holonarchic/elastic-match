"""The browser filler (docs/autoapply-plan.md, silo D): fill one hosted Greenhouse or Ashby form with settled
answers, read it back, and, only when told to, submit it once.

    python -m elastic_match.submit fill --app N [--headless]     # fill and check only; no command submits

    fill(page, form, answers)             -> filled | failed | bot_check
    submit(page, form, before_click=f)    -> submitted | failed | bot_check | needs_code | unconfirmed
    enter_code(page, form, code)          -> the same, after typing the code the site emailed
    resume_after_check(page, form)        -> the same, once the owner has cleared a bot check in the tab
    run_one(conn, app_id, session, ...)   -> fill, then submit if asked; writes nothing to SQLite

The one rule everything else bends to: the submit button is clicked at most once per application. `before_click`
runs right before that click, and from then on anything that isn't a definite outcome is `unconfirmed`. `failed`
after the click means the page said the form wasn't sent. `Result.clicked` tells the two sides of it apart.
The one exception is the site's own second step: Greenhouse may hold the application back until a code it emailed
is entered (`needs_code`), and `enter_code` then clicks the same button, only while that step is showing.

Bot checks are waited out, never solved, clicked through or bypassed. One that stays before the click gets one
fresh tab (run_one); one that comes after the click gets none, since that could apply twice. The tab stays open
for the owner, as `Result.page`.

Fields are found by Question.id. Widgets are recognized by what's on the page, from the stable class names of
the two sites (checked 2026-12-18): Greenhouse uses react-select comboboxes, checkbox fieldsets and an
intl-tel-input phone field that sets a separate, required "country" select; Ashby wraps each field in
[data-field-path]. Notes hold question IDs and the page's own messages, never answer values.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import tomllib
import unicodedata
import weakref
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import urlsplit

from elastic_match import db
from elastic_match.forms import Form, Question
from elastic_match.search_map import CONFIG
from elastic_match.sources import Blocked
from elastic_match.sources._browser import HIDE_AUTOMATION_ARGS, ROOT, WEBDRIVER_SCRIPT, Session, goto

DEFAULTS = {"delegate_user_browser_authority": False, "challenge_wait_s": 60}
FORM = {"greenhouse": "#application-form", "ashby": ".ashby-application-form-container"}
BUTTON = {"greenhouse": '#application-form .application--submit button[type="submit"]',
          "ashby": ".ashby-application-form-submit-button"}
DONE = ("submitting", "submitted", "unconfirmed")      # statuses run_one won't submit again


def settings() -> dict:
    try:
        with open(CONFIG / "settings.toml", "rb") as f:
            return DEFAULTS | tomllib.load(f).get("autoapply", {})
    except FileNotFoundError:
        return dict(DEFAULTS)


@dataclass(frozen=True)
class Limits:
    """Seconds to wait for each thing; tests shorten them."""
    load: float = 30          # the form to show up
    ready: float = 8          # the page's scripts to take the form over
    field: float = 5          # one action on one field
    options: float = 8        # a dropdown's or autocomplete's options
    upload: float = 45        # a file upload, and Ashby's resume parsing
    quiet: float = 1.5        # Ashby saves each field about 1 s after the last change and shows no sign of it
    save: float = 20          # longest wait for those saves
    button: float = 10        # the submit button to become clickable
    outcome: float = 60       # a definite outcome after the click
    challenge: float = 60     # a bot check to clear by itself ([autoapply] challenge_wait_s)
    poll: float = 0.25
    key: float = 0.015        # between typed characters, in fields that react to each one


def _limits(limits: Limits | None) -> Limits:
    return limits or Limits(challenge=float(settings()["challenge_wait_s"]))


@dataclass
class Result:
    status: str                           # filled | submitted | unconfirmed | bot_check | needs_code | failed
    questions: tuple[str, ...] = ()       # the question IDs a failure is about
    note: str = ""
    screenshot: str | None = None         # relative to the repo root when it's inside it
    clicked: bool = False                 # whether submit was clicked: False means nothing can have been sent
    page: object = field(default=None, repr=False, compare=False)   # the live tab, for resume_after_check

    def as_dict(self) -> dict:
        return {k: getattr(self, k) for k in ("status", "questions", "note", "screenshot", "clicked")}


class _FieldError(Exception):
    """A field that can't take its answer. The message is one of a few fixed reasons, never a value."""


# --- text ---------------------------------------------------------------------------------------

def _norm(s: str | None) -> str:
    return " ".join((s or "").split())


def _label(s: str | None) -> str:
    return _norm(s).rstrip("* ")


def _digits(s: str) -> str:
    return re.sub(r"\D", "", s)


def _no_dial_code(s: str) -> str:
    return re.sub(r"\s*\+\d+$", "", _norm(s))          # the phone's country list reads "Canada +1"


_REGIONS: dict[str, set[str]] = {}
for _pair in ("AB=Alberta BC=British_Columbia MB=Manitoba NB=New_Brunswick NL=Newfoundland_and_Labrador NS=Nova_Scotia "
              "NT=Northwest_Territories NU=Nunavut ON=Ontario PE=Prince_Edward_Island QC=Quebec SK=Saskatchewan YT=Yukon "
              "AL=Alabama AK=Alaska AZ=Arizona AR=Arkansas CA=California CO=Colorado CT=Connecticut DE=Delaware "
              "DC=District_of_Columbia FL=Florida GA=Georgia HI=Hawaii ID=Idaho IL=Illinois IN=Indiana IA=Iowa KS=Kansas "
              "KY=Kentucky LA=Louisiana ME=Maine MD=Maryland MA=Massachusetts MI=Michigan MN=Minnesota MS=Mississippi "
              "MO=Missouri MT=Montana NE=Nebraska NV=Nevada NH=New_Hampshire NJ=New_Jersey NM=New_Mexico NY=New_York "
              "NC=North_Carolina ND=North_Dakota OH=Ohio OK=Oklahoma OR=Oregon PA=Pennsylvania RI=Rhode_Island "
              "SC=South_Carolina SD=South_Dakota TN=Tennessee TX=Texas UT=Utah VT=Vermont VA=Virginia WA=Washington "
              "WV=West_Virginia WI=Wisconsin WY=Wyoming CA=Canada US=United_States USA=United_States "
              "UK=United_Kingdom GB=United_Kingdom").split():
    _short, _long = _pair.lower().split("=")
    _REGIONS.setdefault(_short, set()).add(_long.replace("_", " "))


def _places(s: str) -> list[str]:
    plain = "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))
    return [_norm(p).casefold() for p in plain.split(",") if p.strip()]


def same_place(want: str, shown: str) -> bool:
    """"Vancouver, BC" is "Vancouver, British Columbia, Canada": same city, and every other part of the answer
    is in the suggestion, with short region names allowed. The site words its own suggestions."""
    w, s = _places(want), _places(shown)
    same = lambda a, b: a == b or b in _REGIONS.get(a, ()) or a in _REGIONS.get(b, ())
    return bool(w and s) and w[0] == s[0] and all(any(same(a, b) for b in s[1:]) for a in w[1:])


def _pick(want: str, shown: list[str], place: bool = False) -> int | None:
    """The index of the one option that is the answer; None when there's none, or several different ones."""
    hits = [i for i, t in enumerate(shown) if _label(t) == _label(want)]
    if place and not hits:
        hits = [i for i, t in enumerate(shown) if same_place(want, t)]
    return hits[0] if hits and len({_label(shown[i]) for i in hits}) == 1 else None


def _blank(value) -> bool:
    return value is None or value == "" or value == []


# --- waiting ------------------------------------------------------------------------------------

def _errors():
    from playwright.sync_api import Error
    return Error


def _pause(page, lim: Limits) -> None:
    """One poll. Goes through Playwright so page events keep arriving; a dead page still takes the time."""
    try:
        page.wait_for_timeout(lim.poll * 1000)
    except _errors():
        time.sleep(lim.poll)


def _until(page, test, seconds: float, lim: Limits):
    """Poll `test` until it's truthy; its last value otherwise."""
    end = time.monotonic() + seconds
    while True:
        got = test()
        if got or time.monotonic() >= end:
            return got
        _pause(page, lim)


class _Traffic:
    """The site's own fetch/XHR requests in flight: how to tell whether the page is still saving or sending."""

    def __init__(self, page, form: Form):
        self.page, self.domain = page, ".".join((urlsplit(form.url).hostname or "").split(".")[-2:])
        self.open, self.last, self.crashed = set(), time.monotonic(), False
        self.count = 0                                # requests started so far
        self.uploader = form.ats != "greenhouse"      # Greenhouse loses a file attached before its upload keys load
        self._on = {"request": self._start, "requestfinished": self._end, "requestfailed": self._end,
                    "crash": self._crash}

    def __enter__(self):
        for name, f in self._on.items():
            self.page.on(name, f)
        return self

    def __exit__(self, *exc):
        for name, f in self._on.items():
            self.page.remove_listener(name, f)

    def _start(self, r):
        if r.resource_type in ("fetch", "xhr") and (urlsplit(r.url).hostname or "").endswith(self.domain):
            self.open.add(r)
            self.count += 1
            self.last = time.monotonic()

    def _end(self, r):
        if "/presigned_fields" in r.url:
            self.uploader = True
        if r in self.open:
            self.open.discard(r)
            self.last = time.monotonic()

    def _crash(self, *_):
        self.crashed = True

    def quiet(self, seconds: float) -> bool:
        return not self.open and time.monotonic() - self.last >= seconds


# --- bot checks ---------------------------------------------------------------------------------

_INTERSTITIAL_JS = """() => /^(just a moment|attention required)/i.test(document.title)
    || !!document.querySelector('#challenge-form, #challenge-running, #challenge-stage, #cf-challenge-running')"""
_SHOWN_JS = """e => { const r = e.getBoundingClientRect();
    return r.width >= 40 && r.height >= 40 && r.bottom + scrollY > 0 && r.right + scrollX > 0
        && e.checkVisibility({opacityProperty: true, visibilityProperty: true}); }"""
_TOKEN_JS = "name => [...document.getElementsByName(name)].some(e => e.value)"


def challenge(page, *, widgets: bool = True) -> str | None:
    """The bot check a person would see on the page, or None. A reCAPTCHA badge, its script and its hidden
    challenge frame are on every form and don't count; nor does a widget that already has its token.
    `widgets=False` ignores checks that sit inside the form: they stop submitting, not filling."""
    if page.evaluate(_INTERSTITIAL_JS):
        return "cloudflare"
    for f in page.frames[1:]:
        u = urlsplit(f.url)
        host, path = u.hostname or "", u.path
        if host == "challenges.cloudflare.com":
            kind, token = "turnstile", "cf-turnstile-response"
        elif "/recaptcha/" in path and path.endswith("/bframe"):
            kind, token = "recaptcha", None
        elif "/recaptcha/" in path and path.endswith("/anchor") and "size=invisible" not in u.query:
            kind, token = "recaptcha box", "g-recaptcha-response"
        elif host.endswith("hcaptcha.com"):
            kind, token = "hcaptcha", None if "frame=challenge" in u.fragment else "h-captcha-response"
        else:
            continue
        if token and (not widgets or page.evaluate(_TOKEN_JS, token)):
            continue
        try:
            if f.frame_element().evaluate(_SHOWN_JS):
                return kind
        except _errors():      # the frame went away while being looked at
            continue
    return None


# --- finding and reading fields --------------------------------------------------------------------

def _css(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def _has(el) -> bool:
    return el.count() > 0


def find(page, form: Form, qid: str):
    """(widget, locator) for a question's field, or None when the page has none."""
    if form.ats == "ashby":
        root = page.locator(f'[data-field-path="{_css(qid)}"]').first
        if not _has(root):
            return None
        for widget, css in (("file", 'input[type="file"]'), ("yesno", "[data-option]"),
                            ("text", ".ashby-application-form-input-date"), ("native", "select"),
                            ("search", 'input[role="combobox"]'), ("choices", "fieldset")):
            if _has(root.locator(css)):
                return widget, root if widget in ("file", "yesno") else root.locator(css).first
        text = root.locator("textarea, input:not([type=checkbox]):not([type=radio]):not([type=hidden])")
        return ("text", text.first) if _has(text) else None
    for i in dict.fromkeys((qid, qid.removesuffix("[]"), f"{qid}[]")):
        group = page.locator(f'[aria-labelledby="upload-label-{_css(i)}"]')     # outlives the input, which goes
        if _has(group):                                                         # away once a file is attached
            return "file", group.first
        el = page.locator(f'{FORM["greenhouse"]} [id="{_css(i)}"]').first
        if _has(el):
            tag, role = el.evaluate("e => [e.tagName, e.getAttribute('role')]")
            return {"FIELDSET": "choices", "SELECT": "native"}.get(tag) or ("select" if role == "combobox" else "text"), el
    return None


_CHOICES_JS = """e => [...e.querySelectorAll('input[type=radio], input[type=checkbox]')]
    .map(i => ({label: i.labels.length ? i.labels[0].innerText : '', on: i.checked}))"""
_SELECTED_JS = """e => { const s = e.closest('.select-shell'); return s ? [...s.querySelectorAll(
    '.select__single-value, .select__multi-value__label')].map(x => x.innerText) : []; }"""


def read(widget: str, el):
    """What the page holds for a field: a list of labels or file names, or the text typed into it."""
    if widget == "select":
        return el.evaluate(_SELECTED_JS)
    if widget == "choices":
        return [c["label"] for c in el.evaluate(_CHOICES_JS) if c["on"]]
    if widget == "yesno":
        return el.locator('[data-option][aria-pressed="true"]').all_inner_texts()
    if widget == "native":
        return el.evaluate("e => e.value ? [...e.selectedOptions].map(o => o.label) : []")
    if widget == "file":
        return el.locator(".file-upload__filename, .ashby-application-form-input-file-item-name").all_inner_texts()
    return el.input_value()


def _wanted(q: Question, value) -> list[str]:
    """An answer as the page shows it: option labels, a file name, or the text itself."""
    if q.type == "boolean":
        return ["Yes" if value else "No"]
    if q.type in ("select", "multiselect"):
        labels = {o.value: o.label for o in q.options}
        values = value if isinstance(value, list) else [value]
        if any(v not in labels for v in values):
            raise _FieldError("not one of the options")
        return [labels[v] for v in values]
    return [Path(value).name if q.type == "file" else str(value)]


def _us_date(iso: str) -> str:
    y, m, d = iso.split("-")
    return f"{m}/{d}/{y}"


def matches(page, q: Question, widget: str, el, want: list[str]) -> bool:
    """Whether the page holds exactly this answer."""
    got = read(widget, el)
    if isinstance(got, list):
        if q.type == "location":
            return len(got) == 1 and same_place(want[0], got[0])
        if q.id == "country":
            got = [_no_dial_code(g) for g in got]
        return sorted(map(_label, got)) == sorted(map(_label, want))
    if q.type == "phone":
        g, n = _digits(got), _digits(want[0])
        # A phone field may show the national number and keep the dial code in the country select.
        country = page.locator(f'{FORM["greenhouse"]} [id="country"]')
        return g == n or (len(g) >= 7 and n.endswith(g) and _has(country) and bool(read("select", country.first)))
    if q.type == "date":
        return got in (want[0], _us_date(want[0]))
    if q.type == "location" and widget == "search":
        return same_place(want[0], got)
    return _norm(got) == _norm(want[0])


# --- entering answers --------------------------------------------------------------------------------

def _choose(page, q: Question, options, want: str, lim: Limits) -> None:
    """Click the option that is the answer, once the list has stopped changing."""
    seen: list = [None]

    def ready():
        shown = options.all_inner_texts()
        if q.id == "country":
            shown = [_no_dial_code(t) for t in shown]
        steady, seen[0] = shown == seen[0], shown
        i = _pick(want, shown, q.type == "location") if steady else None
        return None if i is None else (i,)

    hit = _until(page, ready, lim.options, lim)
    if not hit:
        raise _FieldError("no matching option" if seen[0] else "no options came up")
    options.nth(hit[0]).click(timeout=lim.field * 1000)


def _search(page, q: Question, el, options, want: str, lim: Limits) -> None:
    """An autocomplete: type the answer, then just the city if the site suggests nothing for all of it."""
    queries = list(dict.fromkeys([want, want.split(",")[0]] if q.type == "location" else [want]))
    for text in queries:
        el.fill("")
        el.press_sequentially(text, delay=lim.key * 1000)
        try:
            return _choose(page, q, options(), want, lim)
        except _FieldError:
            if text == queries[-1]:
                raise


def _tick(root, i: int, on: bool, lim: Limits) -> None:
    box = root.locator("input[type=radio], input[type=checkbox]").nth(i)
    if box.is_checked() == on:
        return
    try:
        box.set_checked(on, timeout=lim.field * 300)
    except _errors():           # the input is drawn over: a person clicks its label, away from any link in it
        if box.is_checked() != on:
            label = box.evaluate_handle("e => e.labels[0]").as_element()
            label.click(position={"x": 3, "y": 3}, timeout=lim.field * 1000)


def put(page, q: Question, widget: str, el, want: list[str], lim: Limits) -> None:
    """Enter one answer the way a person would. Reading it back is the caller's job."""
    ms = lim.field * 1000
    if widget == "select":
        el.focus(timeout=ms)
        for _ in range(len(read(widget, el)) if q.type == "multiselect" else 0):
            el.press("Backspace")
        # aria-controls names the list only while the menu is open
        options = lambda: page.locator(f'[id="{_css(el.get_attribute("aria-controls") or "-")}"] [role="option"]')
        for label in want:
            if q.type == "location":
                _search(page, q, el, options, label, lim)
                continue
            if el.get_attribute("aria-expanded") != "true":
                el.press("ArrowDown")
            _choose(page, q, options(), label, lim)
        if el.get_attribute("aria-expanded") == "true":
            el.press("Escape")
    elif widget == "search":
        el.click(timeout=ms)
        try:
            _search(page, q, el, lambda: page.locator('[role="option"]:visible'), want[0], lim)
        finally:
            el.press("Tab")        # leaving the field drops typed text that wasn't picked, so it can't pass as an answer
    elif widget == "choices":
        labels, chosen = [_label(c["label"]) for c in el.evaluate(_CHOICES_JS)], {_label(w) for w in want}
        if any(labels.count(c) != 1 for c in chosen):
            raise _FieldError("no matching option")
        radio = _has(el.locator("input[type=radio]"))
        for i, label in enumerate(labels):
            if label in chosen or not radio:
                _tick(el, i, label in chosen, lim)
    elif widget == "yesno":
        i = _pick(want[0], el.locator("[data-option]").all_inner_texts())
        if i is None:
            raise _FieldError("no matching option")
        button = el.locator("[data-option]").nth(i)
        if button.get_attribute("aria-pressed") != "true":      # a second click would clear it
            button.click(timeout=ms)
    elif widget == "native":
        i = _pick(want[0], el.evaluate("e => [...e.options].map(o => o.label)"))
        if i is None:
            raise _FieldError("no matching option")
        el.select_option(index=i, timeout=ms)
    elif q.type == "date":
        iso = el.get_attribute("type") == "date"
        el.fill(want[0] if iso else _us_date(want[0]), timeout=ms)
        if not iso:
            el.press("Escape")                     # closes the calendar; Enter would unselect the same day
    elif q.type == "phone":
        el.fill("", timeout=ms)
        el.press_sequentially(want[0], delay=lim.key * 1000)     # the phone widget reads the dial code key by key
    else:
        el.fill(want[0], timeout=ms)


_BUSY_FILE = (".file-upload__progressbar, "
              ".ashby-application-form-autofill-input-pending-layer[data-state]:not([data-state='hidden'])")


def attach(page, form: Form, q: Question, el, want: list[str], path: Path, lim: Limits) -> None:
    """Upload a file and wait until the page shows it as attached, and Ashby is done reading the resume."""
    el.locator('input[type="file"]').first.set_input_files(str(path), timeout=lim.field * 1000)
    item_done = ".ashby-application-form-input-file-item-delete" if form.ats == "ashby" else ".file-upload__filename"

    def done():
        return matches(page, q, "file", el, want) and _has(el.locator(item_done)) and not _has(page.locator(_BUSY_FILE))

    if not _until(page, done, lim.upload, lim):
        raise _FieldError("the upload didn't finish")


# --- fill -----------------------------------------------------------------------------------------

# Required fields the page itself shows as empty, whatever the saved form said.
_EMPTY_JS = {"greenhouse": """root => [...root.querySelectorAll('[aria-required="true"]')].filter(e => {
    if (!e.checkVisibility() || e.closest('#email-verification')) return false;
    if (e.matches('fieldset')) return !e.querySelector('input:checked');
    if (e.matches('.file-upload')) return !e.querySelector('.file-upload__filename');
    if (e.getAttribute('role') === 'combobox') {
        const s = e.closest('.select-shell');
        return !s || !s.querySelector('.select__single-value, .select__multi-value'); }
    return 'value' in e && !e.value.trim();
}).map(e => e.id || (e.getAttribute('aria-labelledby') || '').replace('upload-label-', ''))""",
             "ashby": """root => [...root.querySelectorAll('[data-field-path]')].filter(e => {
    if (!e.querySelector('.ashby-application-form-question-title[class*="_required_"], [required]')) return false;
    if (e.querySelector('input[type=file]')) return !e.querySelector('.ashby-application-form-input-file-item-name');
    if (e.querySelector('[data-option]')) return !e.querySelector('[aria-pressed="true"]');
    if (e.querySelector('fieldset')) return !e.querySelector('input:checked');
    const v = [...e.querySelectorAll('select, textarea, input:not([type=radio]):not([type=checkbox]):not([type=hidden])')];
    return !v.length || v.some(x => !x.value.trim());
}).map(e => e.dataset.fieldPath)"""}
_OWNED_JS = "e => Object.keys(e).some(k => k.startsWith('__react'))"


def _shoot(page, shots: Path | None, name: str) -> str | None:
    if shots is None:
        return None
    path = Path(shots) / f"{name}.png"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(path), full_page=True, timeout=15_000)
    except _errors():
        return None
    return path.relative_to(ROOT).as_posix() if path.is_relative_to(ROOT) else str(path)


def _open(page, form: Form, lim: Limits) -> Result | None:
    """Load the form and wait until it can be typed into. None when it can."""
    refused = False
    try:
        goto(page, form.url)
    except Blocked:
        refused = True          # Cloudflare serves its challenge as a 403, and it may still clear
    except _errors():
        return Result("failed", note="the page didn't load")
    shown, button = page.locator(FORM[form.ats]).first, page.locator(BUTTON[form.ats]).first
    end, held = time.monotonic() + lim.load, None
    while True:
        now = time.monotonic()
        try:
            visible = shown.is_visible()
            check = challenge(page, widgets=not visible)
        except _errors():       # the challenge page is navigating on to the form
            visible, check = False, None
        if page.is_closed():
            return Result("failed", note="the tab was closed")
        if check:
            held = held or now
            if now - held >= lim.challenge:
                return Result("bot_check", note=f"{check} before filling")
        elif visible:
            break
        else:
            if held:            # cleared: the form gets its full time to load
                end, held = now + lim.load, None
            if now >= end:
                return Result("failed", note="the site refused the page" if refused else "no form on the page")
        _pause(page, lim)
    # Both sites draw the form before their scripts own it, and lose what's typed in between.
    _until(page, lambda: _has(button) and button.evaluate(_OWNED_JS), lim.ready, lim)
    return None


def _missing(form: Form, answers: dict) -> dict[str, str]:
    return {q.id: "required, no answer" for q in form.questions if q.required and _blank(answers.get(q.id))}


def _failure(problems: dict[str, str], **kw) -> Result:
    reasons: dict[str, list[str]] = {}
    for qid, why in problems.items():
        reasons.setdefault(why, []).append(qid)
    return Result("failed", tuple(problems), "; ".join(f"{w}: {', '.join(i)}" for w, i in reasons.items()), **kw)


def fill(page, form: Form, answers: dict, *, shots: Path | None = None, limits: Limits | None = None,
         root: Path = ROOT) -> Result:
    """Fill the form with `answers` ({question ID: value}, formats in elastic_match.forms) and check every field.
    None leaves a question blank. Uses this tab only; run_one owns the fresh-tab retry."""
    lim = _limits(limits)
    if form.ats not in FORM:
        return Result("failed", note=f"no filler for {form.ats}")
    if form.status != "open":
        return Result("failed", note="the posting is closed")
    if problems := _missing(form, answers):
        return _failure(problems)
    known = {q.id for q in form.questions}
    problems = {i: "answer without a question" for i, v in answers.items() if i not in known and not _blank(v)}
    wants: dict[str, list[str]] = {}
    for q in form.questions:
        if _blank(v := answers.get(q.id)):
            continue
        try:
            wants[q.id] = _wanted(q, v)
        except _FieldError as e:
            problems[q.id] = str(e)
        if q.type == "file" and not (root / v).is_file():
            problems[q.id] = "file not found"
    if problems:
        return _failure(problems)
    todo = sorted((q for q in form.questions if q.id in wants), key=lambda q: q.type != "file")   # files first:
    blanks = [q for q in form.questions if q.id not in wants]          # Ashby may fill other fields from the resume
    try:
        with _Traffic(page, form) as net:
            if stop := _open(page, form, lim):
                return replace(stop, page=page, screenshot=_shoot(page, shots, stop.status))
            if not net.uploader and any(q.type == "file" for q in todo):
                _until(page, lambda: net.uploader, lim.ready, lim)
                _pause(page, lim)                   # the page still has to read them
            for _ in range(2):                      # the second pass catches what the page changed behind us
                problems = _fill_pass(page, form, todo, wants, answers, lim, root)
                if form.ats == "ashby":
                    net.last = time.monotonic()     # a save may not have started yet
                    _until(page, lambda: net.quiet(lim.quiet), lim.save, lim)
                problems |= _check(page, form, todo, wants, blanks, problems)
                if not problems or page.is_closed():
                    break
            for i in page.locator(FORM[form.ats]).first.evaluate(_EMPTY_JS[form.ats]):
                problems.setdefault(i, "required, empty on the page")
            if problems and (check := challenge(page, widgets=False)):
                return Result("bot_check", note=f"{check} while filling", page=page,
                              screenshot=_shoot(page, shots, "bot_check"))
            shot = _shoot(page, shots, "failed" if problems else "filled")
        if problems:
            return _failure(problems, page=page, screenshot=shot)
        _FILLED.add(page)
        return Result("filled", page=page, screenshot=shot)
    except _errors():
        return Result("failed", note="the tab closed, crashed or navigated away while filling", page=page)


def _fill_pass(page, form, todo, wants, answers, lim, root) -> dict[str, str]:
    problems = {}
    for q in todo:
        try:
            spot = find(page, form, q.id)
            if spot is None:
                raise _FieldError("no field on the page")
            if matches(page, q, *spot, wants[q.id]):
                continue
            if (spot[0] == "file") != (q.type == "file"):
                raise _FieldError("a different kind of field")
            if q.type == "file":
                attach(page, form, q, spot[1], wants[q.id], root / answers[q.id], lim)
            else:
                put(page, q, *spot, wants[q.id], lim)
        except _FieldError as e:
            problems[q.id] = str(e)
        except _errors():
            problems[q.id] = "couldn't be filled"
    return problems


def _check(page, form, todo, wants, blanks, problems) -> dict[str, str]:
    """Read every field back. A question meant to stay blank must be blank too: Ashby may have filled it."""
    out = {}
    for q in todo:
        if q.id in problems:
            continue
        spot = find(page, form, q.id)
        if spot is None:
            out[q.id] = "no field on the page"
        elif not matches(page, q, *spot, wants[q.id]):
            out[q.id] = "page shows something else"
    for q in blanks:
        if (spot := find(page, form, q.id)) and not _blank(read(*spot)):
            if spot[0] in ("text", "search"):
                spot[1].fill("")
            if not _blank(read(*spot)):
                out[q.id] = "should be blank"
    return out


# --- submit -----------------------------------------------------------------------------------------

_FILLED: weakref.WeakSet = weakref.WeakSet()       # tabs whose form was filled and checked
_CLICKED: weakref.WeakSet = weakref.WeakSet()      # tabs whose submit button was clicked

_SEEN_JS = """const seen = e => !!e && e.checkVisibility();
    const text = s => [...document.querySelectorAll(s)].filter(seen).map(e => e.innerText.trim()).filter(Boolean);
    const off = b => !!b && (b.disabled || b.getAttribute('aria-disabled') === 'true' || b.hasAttribute('data-loading'));"""
_STATE_JS = {"greenhouse": "() => { " + _SEEN_JS + """
    return {done: /\\/confirmation\\/?$/.test(location.pathname) || text('.confirmation .confirmation__content').length > 0,
        code: seen(document.querySelector('#email-verification')), blocked: false, unsaved: false,
        busy: off(document.querySelector('#application-form .application--submit button[type="submit"]')),
        failure: text('#submit-error').join(' '),
        errors: [...document.querySelectorAll('#application-form .helper-text--error')]
            .filter(e => seen(e) && e.id !== 'submit-error' && e.innerText.trim())
            .map(e => ({id: e.id.replace(/-error$/, ''), text: e.innerText.trim()}))}; }""",
             "ashby": "() => { " + _SEEN_JS + """
    return {done: text('.ashby-application-form-success-container').length > 0, code: false,
        blocked: text('.ashby-application-form-blocked-application-container').length > 0,
        unsaved: /We.re updating your (application|form)/.test(document.body.innerText),
        busy: off(document.querySelector('.ashby-application-form-submit-button')),
        failure: text('.ashby-application-form-failure-container').join(' '),
        errors: text('.ashby-application-form-container [role="alert"] li').map(t => ({id: '', text: t}))}; }"""}
_VALUES_JS = """() => [...document.querySelectorAll('input:not([type=radio]):not([type=checkbox]), textarea')]
    .map(e => e.value).concat([...document.querySelectorAll(
        '.select__single-value, .file-upload__filename, .ashby-application-form-input-file-item-name')]
    .map(e => e.innerText)).map(v => (v || '').trim()).filter(v => v.length > 2)"""


def _scrub(page, text: str) -> str:
    """A page message without anything that was typed into the form."""
    for v in sorted(page.evaluate(_VALUES_JS), key=len, reverse=True):
        text = text.replace(v, "[...]")
    return _norm(re.sub(r"\S+@\S+|\+?\d[\d\s().-]{6,}\d", "[...]", text))[:300]


def _outcome(page, form: Form, lim: Limits, net: _Traffic, shots: Path | None, sent: int | None = None) -> Result:
    """Watch the page after the click until it says what happened. Never clicks. `sent` is set once a code was
    entered: the requests made before that. The code step still showing then means nothing until the site has
    answered a later one."""
    known = {q.id for q in form.questions}

    def result(status, note="", questions=(), shot="after-click" if sent is None else "after-code"):
        return Result(status, tuple(questions), note, _shoot(page, shots, shot), True, page)

    end, held, last = time.monotonic() + lim.outcome, None, None
    while True:
        if net.crashed or page.is_closed():
            return Result("unconfirmed", note="the tab closed or crashed after the click", clicked=True, page=page)
        now = time.monotonic()
        try:
            s = page.evaluate(_STATE_JS[form.ats])
            check = None if s["done"] else challenge(page)
        except _errors():       # between two pages
            s, check = None, None
        seen, steady = s, s is not None and s == last
        if s:
            if s["done"]:
                return result("submitted", shot="submitted")
            if s["code"]:
                if sent is None:
                    return result("needs_code", "not sent yet, the site emailed a security code to enter on the form")
                refused = any(e["id"] not in known for e in s["errors"]) or re.search(r"\bcode\b", s["failure"], re.I)
                if refused and steady and net.count > sent and not s["busy"] and not net.open:
                    return result("needs_code", "not sent yet, the form didn't take the security code")
                if refused:             # maybe still the message about the code before this one
                    s = s | {"errors": [e for e in s["errors"] if e["id"] in known], "failure": ""}
            if re.search("captcha", s["failure"], re.I):
                return result("bot_check", "the site's CAPTCHA check turned the application down")
            if s["blocked"]:
                return result("failed", "not sent, the employer's application limit blocked it")
        if check:
            held = held or now
            if now - held >= lim.challenge:
                return result("bot_check", f"{check} after the click")
        else:
            if held:            # cleared: the site now gets its full time to answer
                end, held = now + lim.outcome, None
            # An error counts once the page is idle and has shown it on two looks in a row.
            if steady and not s["busy"] and not net.open:
                if s["errors"]:
                    ids = [e["id"] or next((q.id for q in form.questions if _label(q.label) in _norm(e["text"])), "")
                           for e in s["errors"]]
                    note = _scrub(page, " | ".join(dict.fromkeys(e["text"] for e in s["errors"])))
                    return result("failed", f"not sent, the form shows: {note}", dict.fromkeys(filter(None, ids)))
                if s["unsaved"]:
                    return result("failed", "not sent, the page was still saving fields")
                if s["failure"]:
                    return result("unconfirmed", f"the page reports an error: {_scrub(page, s['failure'])}")
            if now >= end:
                return result("unconfirmed", "no confirmation in time")
        last = seen
        _pause(page, lim)


def _watch(page, form: Form, lim: Limits, net: _Traffic, shots: Path | None, sent: int | None = None) -> Result:
    """_outcome, with every surprise turned into `unconfirmed`: after a click there's no other safe answer."""
    try:
        return _outcome(page, form, lim, net, shots, *(() if sent is None else (sent,)))
    except Exception as e:  # noqa: BLE001 - whatever broke, the application may have been sent
        return Result("unconfirmed", note=f"{type(e).__name__} after the click", clicked=True, page=page)


def _click(button, lim: Limits) -> None:
    """One click on submit. An error here says nothing about whether it landed, so it's never repeated."""
    try:
        button.click(timeout=lim.field * 1000)
    except _errors():
        pass


def submit(page, form: Form, *, before_click, shots: Path | None = None, limits: Limits | None = None) -> Result:
    """Click submit on a form that `fill` just filled in this tab, once, and wait for a definite outcome.
    `before_click()` runs right before the click; if it returns something falsy, nothing is clicked."""
    lim = _limits(limits)
    if page in _CLICKED:
        return Result("unconfirmed", note="submit was already clicked in this tab", clicked=True, page=page)

    def stop(status, note):
        return Result(status, note=note, page=page, screenshot=_shoot(page, shots, status))

    button = page.locator(BUTTON[form.ats])
    try:
        # A visible check gets its time to clear; a Turnstile in the form keeps the button disabled until it passes.
        if not _until(page, lambda: not challenge(page), lim.challenge, lim):
            return stop("bot_check", f"{challenge(page) or 'bot check'} before the click")
        if not _until(page, lambda: button.count() == 1 and button.is_visible() and button.is_enabled(), lim.button, lim):
            if check := challenge(page):
                return stop("bot_check", f"{check} before the click")
            return stop("failed", "no submit button that can be clicked")
        button.click(trial=True, timeout=lim.field * 1000)      # scrolls to it and checks nothing covers it
    except _errors():
        return stop("failed", "the submit button couldn't be reached")
    with _Traffic(page, form) as net:
        if not before_click():
            return Result("failed", note="not clicked: before_click refused", page=page)
        _CLICKED.add(page)
        _click(button, lim)
        return _watch(page, form, lim, net, shots)


_CODE_BOXES = "#email-verification input:visible"


def enter_code(page, form: Form, code: str, *, shots: Path | None = None, limits: Limits | None = None) -> Result:
    """Type the code the site emailed into a tab that `submit` left at `needs_code`, submit it, and wait for a
    definite outcome. Clicks at most once, and only while the code step is showing. `needs_code` again means
    nothing was sent: the form turned the code down, or it couldn't be typed in."""
    lim = _limits(limits)
    if page not in _CLICKED or page.is_closed():
        return Result("unconfirmed", note="no open tab that is waiting for a code", clicked=True, page=page)

    def step():
        return page.evaluate(_STATE_JS[form.ats])

    def still(note):
        return Result("needs_code", note=f"not sent yet, {note}", clicked=True, page=page)

    button, sent = page.locator(BUTTON[form.ats]), 0
    with _Traffic(page, form) as net:
        try:
            if step()["code"]:
                boxes = page.locator(_CODE_BOXES)           # one box per character, or one for all of it
                n = boxes.count()
                if n not in (1, len(code)):
                    return still("the code doesn't fit the form")
                for i, part in enumerate(code if n > 1 else [code]):
                    boxes.nth(i).fill(part, timeout=lim.field * 1000)
                # The form may send a complete code by itself. Let that finish: clicking as well would send it twice.
                typed = "".join(boxes.nth(i).input_value(timeout=lim.field * 1000) for i in range(n)) if step()["code"] else code
                if typed.casefold() != code.casefold() and not net.count:
                    return still("the code couldn't be typed in")
                net.last = time.monotonic()
                _until(page, lambda: net.quiet(lim.quiet), lim.outcome, lim)
                s = step()
                answered = net.count and (s["errors"] or s["failure"])
                if s["code"] and not net.open and not answered:
                    if not _until(page, lambda: button.count() == 1 and button.is_enabled(), lim.button, lim):
                        return still("the submit button stayed off")
                    button.click(trial=True, timeout=lim.field * 1000)
                    sent = net.count
                    if step()["code"]:
                        _click(button, lim)
        except _errors():       # the page moved on, or got in the way: what it shows next decides
            pass
        return _watch(page, form, lim, net, shots, sent)


def resume_after_check(page, form: Form, *, shots: Path | None = None, limits: Limits | None = None) -> Result:
    """Look at a tab left open with a bot check or a code step. Still there: the same again, without waiting. Cleared after the
    click: the outcome, as in submit. Cleared before the click, nothing was sent: `filled` when the form in this
    tab is filled, so `submit` can go on here (a Turnstile cleared in one tab doesn't count in another), else
    `failed`, to be run again. Never clicks; the owner may have."""
    lim = _limits(limits)
    clicked = page in _CLICKED
    if page.is_closed():
        return Result("unconfirmed" if clicked else "failed", note="the tab was closed", clicked=clicked, page=page)
    try:
        done = page.evaluate(_STATE_JS[form.ats])["done"]
        if not done and (check := challenge(page)):
            return Result("bot_check", note=f"{check} still there", clicked=clicked, page=page)
    except _errors():
        done = False
    if not clicked and not done:
        if page in _FILLED:
            return Result("filled", note="the bot check is cleared; nothing was sent yet", page=page)
        return Result("failed", note="the bot check is cleared; nothing was sent, run it again", page=page)
    with _Traffic(page, form) as net:
        return _watch(page, form, lim, net, shots)


# --- one application ----------------------------------------------------------------------------------

def load(conn, app_id: int) -> tuple[Form | None, dict]:
    """The saved form and its answers: {question ID: value, or None when blank or missing}."""
    row = conn.execute("SELECT form FROM application_forms WHERE application_id = ?", (app_id,)).fetchone()
    answers = {r["question_id"]: None if r["value"] is None else json.loads(r["value"]) for r in conn.execute(
        "SELECT question_id, value FROM application_answers WHERE application_id = ?", (app_id,))}
    return (Form.from_dict(json.loads(row["form"])) if row else None), answers


def run_one(conn, app_id: int, session, *, do_submit: bool, before_click=None, limits: Limits | None = None,
            root: Path = ROOT) -> Result:
    """Fill application `app_id` in a new tab of `session` and, if `do_submit`, submit it. Reads SQLite, writes
    nothing to it. A bot check that stays before the click gets one fresh tab. The tab is closed once the
    application is submitted or failed, and left open otherwise."""
    if do_submit and before_click is None:
        raise ValueError("submitting needs before_click: it's what stops an application from going out twice")
    app = conn.execute("SELECT status FROM applications WHERE id = ?", (app_id,)).fetchone()
    form, answers = load(conn, app_id)
    if app is None or form is None:
        return Result("failed", note="no such application" if app is None else "the form hasn't been read")
    if do_submit and app["status"] in DONE:
        return Result("failed", note=f"already {app['status']}")
    if problems := _missing(form, answers):
        return _failure(problems)
    shots = root / "data" / "applications" / str(app_id)
    for attempt in (1, 2):
        page = session.context.new_page()
        r = fill(page, form, answers, shots=shots, limits=limits, root=root)
        if r.status == "filled" and do_submit:
            r = submit(page, form, before_click=before_click, shots=shots, limits=limits)
        if attempt == 2 or r.status != "bot_check" or r.clicked:
            break
        page.close()
    if r.status in ("submitted", "failed"):
        try:
            page.close()
        except _errors():       # it crashed
            pass
        r.page = None
    return r


@contextmanager
def open_session(*, headless: bool = False):
    """The applying browser, set by [autoapply] delegate_user_browser_authority. Session always opens a window, so a
    headless one is started here."""
    hide = bool(settings()["delegate_user_browser_authority"])
    if not headless:
        with Session("autoapply", hide=hide) as s:
            yield s
        return
    from types import SimpleNamespace

    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=HIDE_AUTOMATION_ARGS if hide else [])
        try:
            context = browser.new_context()
            if hide:
                context.add_init_script(WEBDRIVER_SCRIPT)
            yield SimpleNamespace(context=context)
        finally:
            browser.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m elastic_match.submit")
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fill", help="fill and check one application's form; submits nothing")
    f.add_argument("--app", type=int, required=True)
    f.add_argument("--headless", action="store_true")
    a = ap.parse_args(argv)
    conn = db.connect()
    try:
        with open_session(headless=a.headless) as s:
            r = run_one(conn, a.app, s, do_submit=False)
    finally:
        conn.close()
    print(json.dumps({"app_id": a.app, **r.as_dict()}))
    return 0 if r.status == "filled" else 1


if __name__ == "__main__":
    sys.exit(main())
