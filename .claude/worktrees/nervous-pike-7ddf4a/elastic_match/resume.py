"""Resume engine (decision 23, ported from careerindex): selection -> checked -> Typst -> PDF.

    python -m elastic_match.resume pull --post ID              # resume-tailor subagent: the post + what to return
    python -m elastic_match.resume save [--model M] < sel.json  # check, resolve, render, compile, record a variant
    python -m elastic_match.resume rebuild --variant ID        # recompile from the stored snapshot
    python -m elastic_match.resume base [--template T] < sel.json   # an untailored base variant (no post)

The tailor (a subagent; code never calls a model, decision 11) does not write a resume. It
returns a *selection* that cites brand IDs:

    {"post_id": "...", "template": "classic",
     "summary": {"text": "...", "facts": ["role-bank.b1", ...]},
     "experience": [{"role": "role-bank", "bullets": [{"text": "...", "facts": ["role-bank.b1"]}]}],
     "projects":   [{"project": "proj-x", "bullets": [{"text": "...", "facts": ["proj-x.b1"]}]}],
     "skills": ["kotlin", ...], "education": ["edu-ms"], "achievements": ["ach-hack"]}

Truthfulness is enforced in code, not trusted (CLAUDE.md non-negotiable):
- employers, titles, locations, dates, schools, degrees and skill names are copied from
  brand.yaml by ID; the model can't write them;
- every bullet cites bullets of the role/project it sits under;
- every number in a bullet or the summary must appear in the facts it cites;
- a bullet that names a brand skill must cite a fact showing that skill.
Rejected selections come back with the problems so the tailor can fix and resend (careerindex
retried twice; the tailor does the same).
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

import jinja2

from elastic_match import brand as brand_mod
from elastic_match import db
from elastic_match.rank import trim_description

SCHEMA_VERSION = 1
TEMPLATES = db.ROOT / "templates" / "resume"
OUT = db.DATA / "resumes"
LIMITS = {"summary_chars": 400, "bullet_chars": 180, "bullets_per_item": 5, "experience_min": 1}
_NUM = re.compile(r"\d+(?:[.,]\d+)*")
_MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


# --- truthfulness check + resolution (pure) --------------------------------------------------

def _numbers(text: str) -> set[str]:
    return {n.replace(",", "") for n in _NUM.findall(text or "")}


def _mentions(text: str, name: str) -> bool:
    return re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", text, re.I) is not None


def _fmt(d: str | None) -> str | None:
    if not d:
        return None
    y, _, m = d.partition("-")
    return f"{_MONTHS[int(m) - 1]} {y}" if m else y


def check(sel: dict, b: brand_mod.Brand) -> tuple[dict | None, list[str]]:
    """Validate a selection against the brand. Returns (resolved resume data, problems)."""
    problems: list[str] = []
    roles = {r.id: r for r in b.roles}
    projects = {p.id: p for p in b.projects}
    skills = {s.id: s for s in b.skills}
    edu = {e.id: e for e in b.education}
    ach = {a.id: a for a in b.achievements}
    facts: dict[str, tuple[str, set[str]]] = {}   # bullet id -> (text, skill ids)
    for holder, x in brand_mod.bullets(b):
        facts[x.id] = (x.text, set(x.skills))
    for a in b.achievements:
        facts[a.id] = (a.text, set())
    holder_of = {x.id: h for h, x in brand_mod.bullets(b)}

    def cited(where: str, text: str, ids: list, owner: str | None) -> None:
        if not ids:
            problems.append(f"{where}: cites no facts")
            return
        unknown = [i for i in ids if i not in facts]
        if unknown:
            problems.append(f"{where}: unknown fact ids {unknown}")
            return
        if owner:
            foreign = [i for i in ids if holder_of.get(i) != owner]
            if foreign:
                problems.append(f"{where}: cites facts from another role/project {foreign}")
        src = " ".join(facts[i][0] for i in ids)
        extra = _numbers(text) - _numbers(src)
        if extra:
            problems.append(f"{where}: numbers not in the cited facts {sorted(extra)}")
        shown = set().union(*(facts[i][1] for i in ids))
        for s in b.skills:
            if _mentions(text, s.name) and s.id not in shown and not _mentions(src, s.name):
                problems.append(f"{where}: names {s.name} but no cited fact shows it")

    def section(key: str, idkey: str, pool: dict, kind: str) -> list[dict]:
        out = []
        for n, item in enumerate(sel.get(key) or []):
            hid = item.get(idkey)
            if hid not in pool:
                problems.append(f"{key}[{n}]: unknown {kind} id {hid!r}")
                continue
            bl = item.get("bullets") or []
            if not bl or len(bl) > LIMITS["bullets_per_item"]:
                problems.append(f"{key}[{n}] {hid}: needs 1-{LIMITS['bullets_per_item']} bullets, got {len(bl)}")
            texts = []
            for m, x in enumerate(bl):
                t = (x.get("text") or "").strip()
                if not t or len(t) > LIMITS["bullet_chars"]:
                    problems.append(f"{hid} bullet {m}: empty or over {LIMITS['bullet_chars']} characters")
                cited(f"{hid} bullet {m}", t, x.get("facts") or [], hid)
                texts.append(t)
            out.append({"id": hid, "bullets": texts})
        return out

    summary = sel.get("summary") or {}
    s_text = (summary.get("text") or "").strip()
    if not s_text or len(s_text) > LIMITS["summary_chars"]:
        problems.append(f"summary: empty or over {LIMITS['summary_chars']} characters")
    cited("summary", s_text, summary.get("facts") or [], None)
    exp = section("experience", "role", roles, "role")
    if len(exp) < LIMITS["experience_min"]:
        problems.append("experience: at least one role is required")
    proj = section("projects", "project", projects, "project")
    for key, pool in (("skills", skills), ("education", edu), ("achievements", ach)):
        bad = [i for i in sel.get(key) or [] if i not in pool]
        if bad:
            problems.append(f"{key}: unknown ids {bad}")
    if problems:
        return None, problems

    def dates(x):
        end = "Present" if getattr(x, "current", False) else _fmt(x.end)
        start = _fmt(x.start)
        span = f"{start} – {end}" if start and end else (start or end or "")
        return {"start": start, "end": end, "span": span}

    by_cat: dict[str, list[str]] = {}
    for i in sel.get("skills") or []:
        by_cat.setdefault(skills[i].category, []).append(skills[i].name)
    pub = b.identity.public
    data = {
        "name": b.identity.name,
        "headline": b.identity.headline,
        "contact": [x for x in (pub.email, pub.phone, pub.city, *pub.links.values()) if x],
        "summary": s_text,
        "experience": [{"company": roles[e["id"]].employer, "role": roles[e["id"]].title,
                        "location": roles[e["id"]].location, **dates(roles[e["id"]]), "bullets": e["bullets"]}
                       for e in exp],
        "projects": [{"name": projects[p["id"]].name,
                      "url": projects[p["id"]].url if projects[p["id"]].public else None,
                      **dates(projects[p["id"]]), "bullets": p["bullets"]} for p in proj],
        "skills": by_cat,
        "education": [{"institution": edu[i].institution, "degree": edu[i].degree, "field": edu[i].field,
                       "year": _fmt(edu[i].end) or _fmt(edu[i].start)} for i in sel.get("education") or []],
        "achievements": [ach[i].text for i in sel.get("achievements") or []],
        "cites": {"summary": summary.get("facts"), "experience": sel.get("experience"), "projects": sel.get("projects")},
    }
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
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(TEMPLATES), finalize=typst_escape,
                             undefined=jinja2.StrictUndefined, trim_blocks=True, lstrip_blocks=True,
                             autoescape=False)
    return env.get_template(f"{template}.typ.j2").render(**data)


def templates() -> list[str]:
    return sorted(p.name.removesuffix(".typ.j2") for p in TEMPLATES.glob("*.typ.j2"))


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
            "templates": templates(), "limits": LIMITS,
            "post": {"title": r["title"], "company": r["company"], "text": trim_description(r["description_text"])}}


def save(conn, sel: dict, model: str | None = None, *, kind: str = "resume") -> dict:
    try:
        b = brand_mod.load()
    except FileNotFoundError:
        return {"status": "no_brand"}
    post_id = sel.get("post_id")
    if post_id and not conn.execute("SELECT 1 FROM posts WHERE id = ?", (post_id,)).fetchone():
        return {"status": "rejected", "problems": [f"unknown post_id {post_id}"]}
    template = sel.get("template") or "classic"
    if template not in templates():
        return {"status": "rejected", "problems": [f"unknown template {template!r}; have {templates()}"]}
    data, problems = check(sel, b)
    if problems:
        return {"status": "rejected", "problems": problems}
    blob = json.dumps(data, ensure_ascii=False, sort_keys=True)
    vid = hashlib.sha1(f"{kind}:{template}:{post_id}:{blob}".encode()).hexdigest()[:16]
    out = OUT / vid
    out.mkdir(parents=True, exist_ok=True)
    typ = out / "resume.typ"
    typ.write_text(render(data, template), encoding="utf-8")
    pdf, err = compile_pdf(typ)
    conn.execute("INSERT OR IGNORE INTO variants (id, kind, post_id, brand_version, template, schema_version, data, "
                 "file_path, pdf_path, model, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                 (vid, kind, post_id, brand_mod.version(), template, SCHEMA_VERSION, blob, _rel(typ), _rel(pdf),
                  model, db.now()))
    if pdf:
        conn.execute("UPDATE variants SET pdf_path = ? WHERE id = ?", (_rel(pdf), vid))
    conn.commit()
    res = {"status": "ok", "variant_id": vid, "typ": _rel(typ), "pdf": _rel(pdf)}
    if err:
        res["compile_error"] = err
    return res


def rebuild(conn, variant_id: str) -> dict:
    """Recompile from the stored snapshot (careerindex's recompile-from-snapshot)."""
    v = conn.execute("SELECT * FROM variants WHERE id = ?", (variant_id,)).fetchone()
    if v is None:
        return {"status": "not_found", "variant_id": variant_id}
    if v["schema_version"] != SCHEMA_VERSION:
        return {"status": "legacy", "variant_id": variant_id, "schema_version": v["schema_version"]}
    typ = OUT / variant_id / "resume.typ"
    typ.parent.mkdir(parents=True, exist_ok=True)
    typ.write_text(render(json.loads(v["data"]), v["template"]), encoding="utf-8")
    pdf, err = compile_pdf(typ)
    conn.execute("UPDATE variants SET file_path = ?, pdf_path = COALESCE(?, pdf_path) WHERE id = ?",
                 (_rel(typ), _rel(pdf), variant_id))
    conn.commit()
    res = {"status": "ok", "variant_id": variant_id, "typ": _rel(typ), "pdf": _rel(pdf)}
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
        out = save(conn, sel, a.model)
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out.get("status") == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
