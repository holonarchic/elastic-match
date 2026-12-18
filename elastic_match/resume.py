"""Resume generator (decision 31): a selection of brand IDs -> fixed modular template -> Typst -> PDF.

    python -m elastic_match.resume pull --post ID              # resume-tailor subagent: the post + what to return
    python -m elastic_match.resume save [--model M] < sel.json  # check, resolve, render, compile, record a variant
    python -m elastic_match.resume rebuild --variant ID        # recompile from the stored snapshot
    python -m elastic_match.resume base [--layout L] < sel.json   # an untailored base variant (no post)

Resumes are assembled, never written. The tailor (a subagent; code never calls a model, decision
11) returns a *selection*: brand IDs and their order, nothing else. Any other field is rejected,
so there is no place for model-written text:

    {"post_id": "...", "layout": "work-first",
     "experience":     [{"role": "role-bank", "bullets": ["role-bank.b2", "role-bank.b1"]}],
     "projects":       [{"project": "proj-x", "bullets": ["proj-x.b1"]}],
     "education":      [{"id": "edu-ms", "notes": []}],
     "skills":         ["kotlin", "android"],
     "certifications": [], "interests": [], "achievements": []}

Code copies every word on the page from brand.yaml: bullet and note text verbatim, employers,
titles, locations, dates, schools, skill names and the public contact fields. A role's
"Stack:" line lists the skills its chosen bullets show in the brand. The page follows the
SheetsResume layout (no summary): contact line; Work Experience; Education; Certifications,
Skills & Interests. Layouts are a fixed set of section orders; each section is one partial in
templates/resume/{template}/. A selection that runs past one page is rejected so the tailor
drops bullets (it never shortens them).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Literal

import jinja2
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from elastic_match import brand as brand_mod
from elastic_match import db
from elastic_match.rank import trim_description

SCHEMA_VERSION = 2
TEMPLATES = db.ROOT / "templates" / "resume"
OUT = db.DATA / "resumes"
LIMITS = {"bullets_per_item": 5, "experience_min": 1, "max_pages": 1}
LAYOUTS = {
    "work-first": ["experience", "projects", "education", "extras"],
    "education-first": ["education", "experience", "projects", "extras"],   # early career
}
_MONTHS = "Jan. Feb. Mar. Apr. May Jun. Jul. Aug. Sep. Oct. Nov. Dec.".split()
# skill categories -> the labelled lines of the last section, in print order
SKILL_LINES = [("Languages", ("language",)), ("Technologies", ("framework", "platform", "tool")),
               ("Skills", ("domain", "practice"))]


# --- the selection: IDs and order only -------------------------------------------------------

class _S(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Exp(_S):
    role: str
    bullets: list[str] = Field(default=[], max_length=LIMITS["bullets_per_item"])   # [] = title line only


class _Proj(_S):
    project: str
    bullets: list[str] = Field(min_length=1, max_length=LIMITS["bullets_per_item"])


class _Edu(_S):
    id: str
    notes: list[str] = []


class Selection(_S):
    post_id: str | None = None
    template: str = "sheets"
    layout: Literal["work-first", "education-first"] = "work-first"
    experience: list[_Exp] = Field(min_length=LIMITS["experience_min"])
    projects: list[_Proj] = []
    education: list[_Edu] = []
    skills: list[str] = []
    certifications: list[str] = []
    interests: list[str] = []
    achievements: list[str] = []


def _fmt(d: str | None) -> str | None:
    if not d:
        return None
    y, _, m = d.partition("-")
    return f"{_MONTHS[int(m) - 1]} {y}" if m else y


def _span(x) -> str:
    start = _fmt(x.start)
    end = "Present" if getattr(x, "current", False) else _fmt(x.end)
    return f"{start} – {end}" if start and end else (start or end or "")


def _link_text(url: str) -> str:
    return re.sub(r"^https?://(www\.)?", "", url).rstrip("/")


def _validation_problems(e: ValidationError) -> list[str]:
    out = []
    for err in e.errors():
        where = ".".join(str(x) for x in err["loc"]) or "selection"
        msg = "not allowed: the selection holds brand IDs only (decision 31)" if err["type"] == "extra_forbidden" \
            else err["msg"]
        out.append(f"{where}: {msg}")
    return out


def check(sel: dict, b: brand_mod.Brand) -> tuple[dict | None, list[str]]:
    """Validate a selection against the brand and resolve it to page data (all text from the brand).
    Returns (resume data, problems)."""
    try:
        s = Selection.model_validate(sel)
    except ValidationError as e:
        return None, _validation_problems(e)
    problems: list[str] = []
    roles = {r.id: r for r in b.roles}
    projects = {p.id: p for p in b.projects}
    edu = {e.id: e for e in b.education}
    skills = {x.id: x for x in b.skills}
    certs = {c.id: c for c in b.certifications}
    interests = {i.id: i for i in b.interests}
    ach = {a.id: a for a in b.achievements}
    if s.template not in templates():
        problems.append(f"template: unknown {s.template!r}; have {templates()}")

    def dupes(where: str, ids: list[str]) -> None:
        d = sorted({i for i in ids if ids.count(i) > 1})
        if d:
            problems.append(f"{where}: listed twice {d}")

    def pick(where: str, holder, ids: list[str]) -> list:
        """The holder's own bullets/notes by ID, in the selection's order."""
        own = {x.id: x for x in (getattr(holder, "bullets", None) or getattr(holder, "notes", None) or [])}
        bad = [i for i in ids if i not in own]
        if bad:
            problems.append(f"{where}: not bullets of {holder.id}: {bad}")
        dupes(where, ids)
        return [own[i] for i in ids if i in own]

    def known(where: str, ids: list[str], pool: dict) -> list:
        bad = [i for i in ids if i not in pool]
        if bad:
            problems.append(f"{where}: unknown ids {bad}")
        dupes(where, ids)
        return [pool[i] for i in ids if i in pool]

    dupes("experience", [e.role for e in s.experience])
    dupes("projects", [p.project for p in s.projects])
    dupes("education", [e.id for e in s.education])
    exp = []
    for n, e in enumerate(s.experience):
        if e.role not in roles:
            problems.append(f"experience[{n}]: unknown role id {e.role!r}")
            continue
        exp.append((roles[e.role], pick(f"experience[{n}] {e.role}", roles[e.role], e.bullets)))
    proj = []
    for n, p in enumerate(s.projects):
        if p.project not in projects:
            problems.append(f"projects[{n}]: unknown project id {p.project!r}")
            continue
        proj.append((projects[p.project], pick(f"projects[{n}] {p.project}", projects[p.project], p.bullets)))
    eds = []
    for n, e in enumerate(s.education):
        if e.id not in edu:
            problems.append(f"education[{n}]: unknown education id {e.id!r}")
            continue
        eds.append((edu[e.id], pick(f"education[{n}] {e.id}", edu[e.id], e.notes)))
    sk = known("skills", s.skills, skills)
    ce = known("certifications", s.certifications, certs)
    it = known("interests", s.interests, interests)
    ac = known("achievements", s.achievements, ach)
    if problems:
        return None, problems

    skill_order = [x.id for x in b.skills]

    def stack(bullets) -> list[str]:
        shown = {k for x in bullets for k in x.skills}
        return [skills[k].name for k in skill_order if k in shown]

    # consecutive roles at one employer print as one company block with a line per title (promotions)
    jobs: list[dict] = []
    for r, bl in exp:
        entry = {"title": r.title, "span": _span(r), "location": r.location,
                 "bullets": [x.text for x in bl], "stack": stack(bl)}
        if jobs and jobs[-1]["company"] == r.employer:
            jobs[-1]["titles"].append(entry)
            continue
        jobs.append({"company": r.employer, "titles": [entry]})
    for j in jobs:
        t = j["titles"]
        first, last = t[-1]["span"].split(" – ")[0], t[0]["span"].split(" – ")[-1]
        j["span"] = t[0]["span"] if len(t) == 1 else f"{first} – {last}"
        j["location"] = t[0]["location"]

    today = db.now()[:7]
    pub = b.identity.public
    lines = []
    if ce:
        lines.append(("Certifications", [c.name + (f" ({c.issuer})" if c.issuer else "") for c in ce]))
    for label, cats in SKILL_LINES:
        names = [x.name for x in sk if x.category in cats]
        if names:
            lines.append((label, names))
    if ac:
        lines.append(("Awards", [a.text for a in ac]))
    if it:
        lines.append(("Interests", [i.name for i in it]))
    parts = [p for p, ok in (("Certifications", ce), ("Skills", sk or ac), ("Interests", it)) if ok]
    extras_title = (", ".join(parts[:-1]) + " & " + parts[-1]) if len(parts) > 1 else (parts[0] if parts else "")
    data = {
        "name": b.identity.name,
        "contact": [x for x in (pub.email, pub.phone, pub.city) if x] + [_link_text(u) for u in pub.links.values()],
        "sections": [k for k in LAYOUTS[s.layout] if k != "projects" or proj],
        "experience": jobs,
        "projects": [{"name": p.name, "url": _link_text(p.url) if p.url and p.public else None,
                      "span": _span(p), "bullets": [x.text for x in bl], "stack": stack(bl)} for p, bl in proj],
        "education": [{"institution": e.institution,
                       "degree": e.degree + (f", {e.field}" if e.field else ""),
                       "location": e.location,
                       "date": (("Expected " if e.end and e.end > today else "") + _fmt(e.end)) if e.end
                       else _fmt(e.start) or "",
                       "notes": [x.text for x in nl]} for e, nl in eds],
        "extras_title": extras_title,
        "extras": lines,
        "selection": s.model_dump(exclude={"post_id", "template"}),   # the IDs, for the snapshot and analysis
    }
    if not data["extras"]:
        data["sections"] = [k for k in data["sections"] if k != "extras"]
    if not data["education"]:
        data["sections"] = [k for k in data["sections"] if k != "education"]
    return data, []


# --- rendering + compiling -------------------------------------------------------------------

_TYPST_SPECIAL = re.compile(r"([\\#*_`$@<>\[\]~/{}-])")   # quotes left alone: Typst makes them typographic


def typst_escape(v) -> str:
    """Escape a value for Typst markup so content prints literally and can't become markup or code
    (verified against the compiler: URLs, C#, $, //, -- and list/heading markers)."""
    if v is None:
        return ""
    s = _TYPST_SPECIAL.sub(r"\\\1", str(v))
    return re.sub(r"^([+=])", r"\\\1", s)


def render(data: dict, template: str) -> str:
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(TEMPLATES / template), finalize=typst_escape,
                             undefined=jinja2.StrictUndefined, trim_blocks=True, lstrip_blocks=True,
                             autoescape=False)
    return env.get_template("resume.typ.j2").render(**data)


def templates() -> list[str]:
    return sorted(p.parent.name for p in TEMPLATES.glob("*/resume.typ.j2"))


def typst_bin() -> str | None:
    return db.settings().get("resume", {}).get("typst") or shutil.which("typst")


def _first_error(text: str) -> str:
    lines = [l for l in (text or "").splitlines() if l.strip()]
    return next((l for l in lines if "error" in l.lower()), lines[0] if lines else "typst failed")[:300]


def compile_pdf(typ: Path) -> tuple[str | None, str | None]:
    """(pdf path, error). Uses the `typst` Python package (bundled compiler) when installed, else the
    `typst` CLI. Typst has no shell escape and only reads files under the root we give it."""
    pdf = typ.with_suffix(".pdf")
    try:
        import typst as typst_py
    except ImportError:
        typst_py = None
    if typst_py is not None:
        try:
            typst_py.compile(str(typ), output=str(pdf), root=str(typ.parent))
        except Exception as e:   # the binding raises its own error types for compile errors
            return None, _first_error(str(e))
        return str(pdf), None
    exe = typst_bin()
    if not exe:
        return None, "no_compiler: pip install typst, or install the Typst CLI and/or set [resume] typst in config/settings.toml"
    p = subprocess.run([exe, "compile", "--root", str(typ.parent), str(typ), str(pdf)],
                       capture_output=True, text=True, timeout=120)
    if p.returncode != 0:
        return None, _first_error(p.stderr)
    return str(pdf), None


_PAGE = re.compile(rb"/Type\s*/Page(?![a-zA-Z])")


def page_count(pdf: str | Path) -> int | None:
    try:
        from pypdf import PdfReader
        return len(PdfReader(str(pdf)).pages)
    except ImportError:
        n = len(_PAGE.findall(Path(pdf).read_bytes()))
        return n or None


def _rel(p: Path | str | None) -> str | None:
    if not p:
        return None
    try:
        return Path(p).relative_to(db.ROOT).as_posix()
    except ValueError:
        return Path(p).as_posix()


# --- stages ----------------------------------------------------------------------------------

def pull(conn, post_id: str) -> dict:
    r = conn.execute("SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone()
    if r is None:
        return {"status": "not_found", "post_id": post_id}
    if not brand_mod.INVENTORY.exists() or brand_mod.version() is None:
        return {"status": "no_brand", "notes": "brand/brand.yaml and brand/inventory.md come first (brand-builder skill)"}
    return {"status": "ok", "post_id": post_id, "inventory": _rel(brand_mod.INVENTORY), "brand_version": brand_mod.version(),
            "templates": templates(), "layouts": list(LAYOUTS), "limits": LIMITS,
            "post": {"title": r["title"], "company": r["company"], "text": trim_description(r["description_text"])}}


def _build(out: Path, data: dict, template: str) -> tuple[Path, str | None, str | None, int | None]:
    out.mkdir(parents=True, exist_ok=True)
    typ = out / "resume.typ"
    typ.write_text(render(data, template), encoding="utf-8")
    pdf, err = compile_pdf(typ)
    return typ, pdf, err, page_count(pdf) if pdf else None


def save(conn, sel: dict, model: str | None = None, *, kind: str = "resume") -> dict:
    try:
        b = brand_mod.load()
    except FileNotFoundError:
        return {"status": "no_brand"}
    post_id = sel.get("post_id")
    if post_id and not conn.execute("SELECT 1 FROM posts WHERE id = ?", (post_id,)).fetchone():
        return {"status": "rejected", "problems": [f"unknown post_id {post_id}"]}
    data, problems = check(sel, b)
    if problems:
        return {"status": "rejected", "problems": problems}
    template = sel.get("template") or "sheets"
    blob = json.dumps(data, ensure_ascii=False, sort_keys=True)
    vid = hashlib.sha1(f"{kind}:{template}:{post_id}:{blob}".encode()).hexdigest()[:16]
    out = OUT / vid
    typ, pdf, err, pages = _build(out, data, template)
    if pages and pages > LIMITS["max_pages"]:
        shutil.rmtree(out, ignore_errors=True)
        return {"status": "rejected", "problems": [
            f"runs to {pages} pages (limit {LIMITS['max_pages']}): drop bullets, older roles' bullets first, "
            "or projects/notes; never shorten text"]}
    conn.execute("INSERT OR IGNORE INTO variants (id, kind, post_id, brand_version, template, schema_version, data, "
                 "file_path, pdf_path, model, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                 (vid, kind, post_id, brand_mod.version(), template, SCHEMA_VERSION, blob, _rel(typ), _rel(pdf),
                  model, db.now()))
    if pdf:
        conn.execute("UPDATE variants SET pdf_path = ? WHERE id = ?", (_rel(pdf), vid))
    conn.commit()
    res = {"status": "ok", "variant_id": vid, "typ": _rel(typ), "pdf": _rel(pdf), "pages": pages}
    if err:
        res["compile_error"] = err
    return res


def rebuild(conn, variant_id: str) -> dict:
    """Recompile from the stored snapshot."""
    v = conn.execute("SELECT * FROM variants WHERE id = ?", (variant_id,)).fetchone()
    if v is None:
        return {"status": "not_found", "variant_id": variant_id}
    if v["schema_version"] != SCHEMA_VERSION:
        return {"status": "legacy", "variant_id": variant_id, "schema_version": v["schema_version"]}
    typ, pdf, err, pages = _build(OUT / variant_id, json.loads(v["data"]), v["template"])
    conn.execute("UPDATE variants SET file_path = ?, pdf_path = COALESCE(?, pdf_path) WHERE id = ?",
                 (_rel(typ), _rel(pdf), variant_id))
    conn.commit()
    res = {"status": "ok", "variant_id": variant_id, "typ": _rel(typ), "pdf": _rel(pdf), "pages": pages}
    if err:
        res["compile_error"] = err
    return res


def main(argv=None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stdin.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="python -m elastic_match.resume")
    ap.add_argument("cmd", choices=["pull", "save", "rebuild", "base"])
    ap.add_argument("--post")
    ap.add_argument("--variant")
    ap.add_argument("--template")
    ap.add_argument("--layout", choices=list(LAYOUTS))
    ap.add_argument("--model")
    ap.add_argument("--db")
    a = ap.parse_args(argv)
    conn = db.connect(a.db)
    if a.cmd == "pull":
        out = pull(conn, a.post)
    elif a.cmd == "rebuild":
        out = rebuild(conn, a.variant)
    else:
        sel = json.load(sys.stdin)
        if a.cmd == "base":
            sel["post_id"] = None
        if a.template:
            sel["template"] = a.template
        if a.layout:
            sel["layout"] = a.layout
        out = save(conn, sel, a.model)
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out.get("status") == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
