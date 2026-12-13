"""The brand source of truth: brand/brand.yaml (spec 5.4, decisions 15 and 23).

    python -m elastic_match.brand check [--file F]     # validate; prints counts or the problems
    python -m elastic_match.brand approve              # owner-approved draft -> brand.yaml (old one kept in brand/history/)
    python -m elastic_match.brand inventory            # regenerate brand/inventory.md from brand.yaml
    python -m elastic_match.brand confirm --all | ID.. [--file F]   # owner confirms generated numbers as true

Every fact has an ID, so generated text can cite it and code can check the citation
(elastic_match.resume). Drafts are written to brand/brand.draft.yaml (by the `brand-builder` skill,
from references/) and reach brand.yaml only through `approve`, which the owner asks for:
nothing enters the source of truth unapproved.

The inventory is the compact text the post-ranker and resume tailor read instead of the YAML or
references/ (decision 15). It never includes the private contact fields.

Dates are "YYYY" or "YYYY-MM"; `end: null` means current. Unknown facts stay out, never guessed.

Generated numbers: when Claude fills an ambiguous bullet with a metric, the bullet lists that
number under `unconfirmed: ["60%"]`. A bullet with unconfirmed numbers can't be promoted by
`approve`. The owner reviews them and runs `confirm`, which drops the `unconfirmed` line, so the
number is then the owner's stated fact, and logs the confirmation to brand/history/confirmations.jsonl.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from elastic_match import db

DIR = db.ROOT / "brand"
BRAND = DIR / "brand.yaml"
DRAFT = DIR / "brand.draft.yaml"
INVENTORY = DIR / "inventory.md"
HISTORY = DIR / "history"

_ID = r"^[a-z0-9][a-z0-9._-]*$"
_DATE = re.compile(r"^\d{4}(-(0[1-9]|1[0-2]))?$")


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _date(v):
    if v is None:
        return v
    v = str(v)
    if not _DATE.match(v):
        raise ValueError(f"date {v!r} must be YYYY or YYYY-MM")
    return v


class Bullet(_M):
    id: str = Field(pattern=_ID)
    text: str = Field(min_length=1)
    skills: list[str] = []          # skill IDs this bullet shows
    unconfirmed: list[str] = []     # generated numbers the owner hasn't confirmed yet (blocks approve)

    @model_validator(mode="after")
    def _unconfirmed_in_text(self):
        missing = [n for n in self.unconfirmed if n not in self.text]
        if missing:
            raise ValueError(f"{self.id}: unconfirmed numbers not in the text: {missing}")
        return self


class _Dated(_M):
    start: str | None = None
    end: str | None = None          # None = current (roles) / unknown (others: leave out rather than guess)

    _check_dates = field_validator("start", "end", mode="before")(_date)

    @model_validator(mode="after")
    def _order(self):
        if self.start and self.end and self.end < self.start:
            raise ValueError(f"end {self.end} is before start {self.start}")
        return self


class Role(_Dated):
    id: str = Field(pattern=_ID)
    employer: str
    title: str
    location: str | None = None
    current: bool = False           # explicit, so a missing end date is never read as "present" by accident
    bullets: list[Bullet] = []


class Project(_Dated):
    id: str = Field(pattern=_ID)
    name: str
    url: str | None = None
    public: bool = True             # False = internal/employer work: describe, don't link
    bullets: list[Bullet] = []


class Skill(_M):
    id: str = Field(pattern=_ID)
    name: str
    category: Literal["language", "framework", "tool", "platform", "domain", "practice"]
    evidence: list[str] = []        # role/project IDs where it was used


class Education(_Dated):
    id: str = Field(pattern=_ID)
    institution: str
    degree: str
    field: str | None = None
    notes: list[Bullet] = []


class Achievement(_M):
    id: str = Field(pattern=_ID)
    text: str
    date: str | None = None

    _check_date = field_validator("date", mode="before")(_date)


class Contact(_M):
    email: str | None = None
    phone: str | None = None
    city: str | None = None
    address: str | None = None
    links: dict[str, str] = {}


class Identity(_M):
    name: str
    headline: str | None = None
    public: Contact = Contact()     # may appear on resumes and the portfolio (spec Q3)
    private: Contact = Contact()    # never leaves this machine; never in the inventory


class Brand(_M):
    version: int = 1
    identity: Identity
    roles: list[Role] = []
    projects: list[Project] = []
    skills: list[Skill] = []
    education: list[Education] = []
    achievements: list[Achievement] = []
    preferences: dict = {}

    @model_validator(mode="after")
    def _refs(self):
        ids = list(all_ids(self))
        dupes = sorted({i for i in ids if ids.count(i) > 1})
        if dupes:
            raise ValueError(f"duplicate ids: {dupes}")
        holders = {r.id for r in self.roles} | {p.id for p in self.projects}
        skills = {s.id for s in self.skills}
        bad = [f"{s.id} -> {e}" for s in self.skills for e in s.evidence if e not in holders]
        bad += [f"{b.id} -> {k}" for _, b in bullets(self) for k in b.skills if k not in skills]
        if bad:
            raise ValueError(f"unknown references: {bad}")
        for r in self.roles:
            if r.current and r.end:
                raise ValueError(f"{r.id}: current role with an end date")
        return self


def bullets(b: Brand):
    """(holder id, bullet) for every bullet in the brand."""
    for r in b.roles:
        yield from ((r.id, x) for x in r.bullets)
    for p in b.projects:
        yield from ((p.id, x) for x in p.bullets)
    for e in b.education:
        yield from ((e.id, x) for x in e.notes)


def all_ids(b: Brand):
    for group in (b.roles, b.projects, b.skills, b.education, b.achievements):
        yield from (x.id for x in group)
    yield from (x.id for _, x in bullets(b))


def load(path: Path | str | None = None) -> Brand:
    with open(path or BRAND, encoding="utf-8") as f:
        return Brand.model_validate(yaml.safe_load(f) or {})


def version(path: Path | str | None = None) -> str | None:
    p = Path(path or BRAND)
    return hashlib.sha1(p.read_bytes()).hexdigest()[:12] if p.exists() else None


def _span(x) -> str:
    end = "present" if getattr(x, "current", False) else (x.end or "?")
    return f"{x.start or '?'} – {end}" if (x.start or x.end or getattr(x, "current", False)) else ""


def inventory_text(b: Brand) -> str:
    """Compact, cite-able brand text for subagents. Public facts only."""
    skill_name = {s.id: s.name for s in b.skills}
    out = [f"# Brand inventory: {b.identity.name}", ""]
    if b.identity.headline:
        out += [b.identity.headline, ""]
    out.append("Cite facts by the [id] in brackets. Use nothing that isn't listed here.\n")

    def bl(items):
        for x in items:
            sk = f" (skills: {', '.join(skill_name[k] for k in x.skills)})" if x.skills else ""
            out.append(f"- [{x.id}] {x.text}{sk}")

    if b.roles:
        out.append("## Roles")
        for r in b.roles:
            out.append(f"### [{r.id}] {r.title}, {r.employer}" + (f", {r.location}" if r.location else "")
                       + (f" ({_span(r)})" if _span(r) else ""))
            bl(r.bullets)
        out.append("")
    if b.projects:
        out.append("## Projects")
        for p in b.projects:
            out.append(f"### [{p.id}] {p.name}" + (f" ({_span(p)})" if _span(p) else "")
                       + (f" {p.url}" if p.url and p.public else "") + ("" if p.public else " (internal)"))
            bl(p.bullets)
        out.append("")
    if b.skills:
        out.append("## Skills")
        by_cat: dict[str, list[str]] = {}
        for s in b.skills:
            by_cat.setdefault(s.category, []).append(f"[{s.id}] {s.name}")
        out += [f"- {c}: {', '.join(v)}" for c, v in by_cat.items()]
        out.append("")
    if b.education:
        out.append("## Education")
        for e in b.education:
            out.append(f"### [{e.id}] {e.degree}" + (f", {e.field}" if e.field else "") + f", {e.institution}"
                       + (f" ({_span(e)})" if _span(e) else ""))
            bl(e.notes)
        out.append("")
    if b.achievements:
        out.append("## Achievements")
        out += [f"- [{a.id}] {a.text}" + (f" ({a.date})" if a.date else "") for a in b.achievements]
        out.append("")
    if b.preferences:
        out += ["## Preferences", "```json", json.dumps(b.preferences, ensure_ascii=False, indent=1), "```", ""]
    return "\n".join(out)


def write_inventory(b: Brand | None = None) -> Path:
    b = b or load()
    INVENTORY.parent.mkdir(parents=True, exist_ok=True)
    INVENTORY.write_text(inventory_text(b), encoding="utf-8")
    return INVENTORY


def check(path: Path | str | None = None) -> dict:
    p = Path(path or BRAND)
    if not p.exists():
        return {"status": "missing", "file": p.name}
    try:
        b = load(p)
    except ValidationError as e:
        return {"status": "invalid", "file": p.name,
                "errors": [f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors()][:20]}
    except (ValueError, yaml.YAMLError) as e:
        return {"status": "invalid", "file": p.name, "errors": [str(e)[:300]]}
    return {"status": "ok", "file": p.name, "version": version(p), "roles": len(b.roles), "projects": len(b.projects),
            "skills": len(b.skills), "education": len(b.education), "achievements": len(b.achievements),
            "bullets": sum(1 for _ in bullets(b)), "unconfirmed": unconfirmed(b)}


def unconfirmed(b: Brand) -> dict[str, list[str]]:
    """Bullet ID -> generated numbers still waiting for the owner's confirmation."""
    return {x.id: x.unconfirmed for _, x in bullets(b) if x.unconfirmed}


def confirm(ids: list[str] | None = None, path: Path | str | None = None) -> dict:
    """Owner confirms generated numbers as true: drop `unconfirmed` from these bullets (all if ids is None).

    Edits the file line by line so the owner's comments survive. Run only when the owner says so."""
    p = Path(path or DRAFT)
    res = check(p)
    if res["status"] != "ok":
        return res
    pending = res["unconfirmed"]
    targets = set(pending) if ids is None else set(ids)
    unknown = sorted(targets - set(pending))
    if unknown:
        return {"status": "invalid", "file": p.name, "errors": [f"no unconfirmed numbers on: {unknown}"]}
    lines, out, current = p.read_text(encoding="utf-8").splitlines(keepends=True), [], None
    skip_indent = None              # inside a block-style `unconfirmed:` list being removed
    for line in lines:
        indent = len(line) - len(line.lstrip())
        if skip_indent is not None:
            item = line.lstrip().startswith("- ") and indent >= skip_indent
            if line.strip() and (indent > skip_indent or item):
                continue
            skip_indent = None
        m = re.match(r"\s*-\s*id:\s*([^\s#]+)", line)
        if m:
            current = m.group(1).strip("'\"")
        k = re.match(r"(\s*)unconfirmed\s*:\s*(#.*)?$", line.rstrip("\r\n"))
        if current in targets and re.match(r"\s*unconfirmed\s*:", line):
            if k:                   # value continues on the next lines
                skip_indent = len(k.group(1))
            continue
        out.append(line)
    p.write_text("".join(out), encoding="utf-8")
    after = check(p)
    if after["status"] != "ok" or set(after["unconfirmed"]) & targets:
        p.write_text("".join(lines), encoding="utf-8")
        return {"status": "invalid", "file": p.name, "errors": ["could not remove the unconfirmed lines; file left as it was"]}
    HISTORY.mkdir(parents=True, exist_ok=True)
    with open(HISTORY / "confirmations.jsonl", "a", encoding="utf-8") as f:
        for i in sorted(targets):
            f.write(json.dumps({"at": db.now(), "file": p.name, "bullet": i, "numbers": pending[i]}) + "\n")
    return {**after, "confirmed": sorted(targets)}


def approve() -> dict:
    """Promote the owner-approved draft. Run only when the owner says the draft is approved."""
    res = check(DRAFT)
    if res["status"] != "ok":
        return res
    if res["unconfirmed"]:
        return {"status": "unconfirmed", "file": DRAFT.name, "unconfirmed": res["unconfirmed"],
                "hint": "the owner confirms these numbers with `python -m elastic_match.brand confirm` first"}
    if BRAND.exists():
        HISTORY.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
        shutil.copy2(BRAND, HISTORY / f"brand-{stamp}.yaml")
    shutil.move(DRAFT, BRAND)
    write_inventory()
    return {**check(BRAND), "inventory": INVENTORY.relative_to(db.ROOT).as_posix()}


def main(argv=None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="python -m elastic_match.brand")
    ap.add_argument("cmd", choices=["check", "approve", "inventory", "confirm"])
    ap.add_argument("ids", nargs="*", help="confirm: bullet IDs whose generated numbers the owner confirms")
    ap.add_argument("--all", action="store_true", help="confirm: every bullet with unconfirmed numbers")
    ap.add_argument("--file")
    a = ap.parse_args(argv)
    if a.cmd == "check":
        out = check(a.file)
    elif a.cmd == "confirm":
        if not a.all and not a.ids:
            ap.error("confirm needs bullet IDs or --all")
        out = confirm(None if a.all else a.ids, a.file)
    elif a.cmd == "approve":
        out = approve()
    else:
        res = check()
        out = res if res["status"] != "ok" else {**res, "inventory": write_inventory().relative_to(db.ROOT).as_posix()}
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out.get("status") == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
