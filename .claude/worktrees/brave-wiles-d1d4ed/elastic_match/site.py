"""Static portfolio generated from the brand source of truth (milestone M7, spec 5.4, Q9 open).

    python -m elastic_match.site build [--file F] [--out DIR]   # brand.yaml -> portfolio/fullio/dist
    python -m elastic_match.site serve [--file F] [--out DIR] [--port 8000] [--no-build]   # preview on 127.0.0.1

One page of plain HTML and CSS (templates/site/), no JS and no build toolchain, so the output
can go to GitHub Pages or any static host as-is. Building never publishes anything: deploying
is a public action and needs the owner's approval (CLAUDE.md).

Truthfulness and PII:
- every rendered fact comes from brand.yaml; templates hold only headings and labels;
- the templates get a whitelisted *public view* of the brand (`public_view`). The private
  contact block is never read, so it cannot be rendered by any template. The street address
  is left out even when it is public: a website is not a resume;
- only http(s) links are rendered; anything else in `links` is dropped;
- Jinja2 autoescaping is on, so brand text can't inject markup.

Every rendered fact carries a `data-fact="<id>"` attribute. dist/manifest.json lists the brand
version and those IDs (read back from the rendered HTML, so it is what the page shows, not what
we meant to show), for the drift checker and the brand_changes audit.

The unapproved draft (brand/brand.draft.yaml) is refused for the default output folder; build
it with --out to a preview folder instead.
"""
from __future__ import annotations

import argparse
import functools
import hashlib
import http.server
import json
import re
import shutil
import sys
from pathlib import Path

import jinja2

from elastic_match import brand as brand_mod
from elastic_match import db

TEMPLATES = db.ROOT / "templates" / "site"
DIST = db.ROOT / "portfolio" / "fullio" / "dist"
STATIC = ["style.css"]                 # copied from TEMPLATES as-is
MANIFEST = "manifest.json"
GENERATOR = "elastic_match.site"

_MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
_FACT = re.compile(r'data-fact="([^"]+)"')
_SAFE_URL = re.compile(r"^https?://[^\s<>\"']+$", re.I)
_LINK_LABELS = {"github": "GitHub", "gitlab": "GitLab", "linkedin": "LinkedIn", "stackoverflow": "Stack Overflow",
                "x": "X", "twitter": "Twitter", "youtube": "YouTube", "devto": "DEV", "website": "Website"}
_SKILL_GROUPS = {"language": "Languages", "framework": "Frameworks", "platform": "Platforms", "tool": "Tools",
                 "practice": "Practices", "domain": "Domains"}


# --- public view (pure) ----------------------------------------------------------------------

def _date(v: str | None) -> dict | None:
    """'2025-06' -> {'iso': '2025-06', 'text': 'Jun 2025'}; '2024' stays '2024'."""
    if not v:
        return None
    y, _, m = v.partition("-")
    return {"iso": v, "text": f"{_MONTHS[int(m) - 1]} {y}" if m else y}


def _span(x, current: bool = False) -> dict:
    """Dates as given. A role with current=True ends in 'Present'; elsewhere a missing end stays missing."""
    return {"start": _date(x.start), "end": _date(x.end), "current": current}


def _url(u: str | None) -> str | None:
    return u if u and _SAFE_URL.match(u.strip()) else None


def _bullets(items) -> list[dict]:
    return [{"id": b.id, "text": b.text} for b in items]


def public_view(b: brand_mod.Brand) -> dict:
    """The only data the templates ever see. Whitelisted fields; identity.private is never touched."""
    pub = b.identity.public
    links = [{"label": _LINK_LABELS.get(k.lower(), k.replace("_", " ").title()), "url": _url(v)}
             for k, v in pub.links.items()]
    contact = {"email": pub.email, "phone": pub.phone, "city": pub.city,
               "links": [x for x in links if x["url"]]}
    skills_by_id = {s.id: s for s in b.skills}
    groups: dict[str, list] = {}
    for s in b.skills:
        groups.setdefault(s.category, []).append({"id": s.id, "name": s.name})
    order = list(_SKILL_GROUPS)
    return {
        "name": b.identity.name,
        "headline": b.identity.headline,
        "contact": contact,
        "roles": [{"id": r.id, "title": r.title, "employer": r.employer, "location": r.location,
                   "dates": _span(r, r.current), "bullets": _bullets(r.bullets)} for r in b.roles],
        "projects": [{"id": p.id, "name": p.name, "url": _url(p.url) if p.public else None, "internal": not p.public,
                      "dates": _span(p), "bullets": _bullets(p.bullets),
                      "skills": [skills_by_id[k].name for k in dict.fromkeys(k for x in p.bullets for k in x.skills)]}
                     for p in b.projects],
        "skill_groups": [{"label": _SKILL_GROUPS[c], "skills": groups[c]}
                         for c in sorted(groups, key=order.index)],
        "education": [{"id": e.id, "institution": e.institution, "degree": e.degree, "field": e.field,
                       "dates": _span(e), "notes": _bullets(e.notes)} for e in b.education],
        "achievements": [{"id": a.id, "text": a.text, "date": _date(a.date)} for a in b.achievements],
    }


# --- rendering ----------------------------------------------------------------------------------

def _env() -> jinja2.Environment:
    return jinja2.Environment(loader=jinja2.FileSystemLoader(TEMPLATES), autoescape=True,
                              undefined=jinja2.StrictUndefined, trim_blocks=True, lstrip_blocks=True)


def render(b: brand_mod.Brand, brand_version: str | None) -> str:
    return _env().get_template("index.html.j2").render(site=public_view(b), brand_version=brand_version,
                                                       generator=GENERATOR)


def _prepare(out: Path) -> None:
    """Never wipe a folder we didn't build: only an empty one or a previous build (has manifest.json)."""
    if out.exists():
        if any(out.iterdir()) and not (out / MANIFEST).exists():
            raise SystemExit(f"refusing to overwrite {out}: not empty and not a previous site build")
        shutil.rmtree(out)
    out.mkdir(parents=True)


def build(file: Path | str | None = None, out: Path | str | None = None) -> dict:
    src = Path(file or brand_mod.BRAND)
    dest = Path(out or DIST)
    if src.resolve() == brand_mod.DRAFT.resolve() and dest.resolve() == DIST.resolve():
        return {"status": "refused", "reason": "brand.draft.yaml is unapproved; build it with --out to a preview folder"}
    res = brand_mod.check(src)
    if res["status"] != "ok":
        return res
    b = brand_mod.load(src)
    ver = brand_mod.version(src)
    html = render(b, ver)
    _prepare(dest)
    (dest / "index.html").write_text(html, encoding="utf-8", newline="\n")
    for name in STATIC:
        shutil.copyfile(TEMPLATES / name, dest / name)
    (dest / ".nojekyll").write_text("", encoding="utf-8")      # GitHub Pages: serve files as-is
    facts = list(dict.fromkeys(_FACT.findall(html)))
    files = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
             for p in sorted(dest.iterdir()) if p.is_file()}
    manifest = {"generator": GENERATOR, "brand_file": src.name, "brand_version": ver, "brand_schema": b.version,
                "facts": facts,
                "contact_fields": [k for k in ("email", "phone", "city") if getattr(b.identity.public, k)]
                + [f"links.{k}" for k, v in b.identity.public.links.items() if _url(v)],
                "files": files}
    (dest / MANIFEST).write_text(json.dumps(manifest, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return {"status": "ok", "out": str(dest), "brand_version": ver, "facts": len(facts),
            "files": len(files) + 1}


def serve(out: Path | str | None = None, port: int = 8000) -> None:
    root = Path(out or DIST)
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(root))
    with http.server.ThreadingHTTPServer(("127.0.0.1", port), handler) as httpd:
        print(json.dumps({"status": "serving", "url": f"http://127.0.0.1:{port}/", "dir": str(root)}), flush=True)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass


def main(argv=None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="python -m elastic_match.site")
    ap.add_argument("cmd", choices=["build", "serve"])
    ap.add_argument("--file", help="brand YAML (default brand/brand.yaml)")
    ap.add_argument("--out", help="output folder (default portfolio/fullio/dist)")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--no-build", action="store_true", help="serve: preview the existing build as-is")
    a = ap.parse_args(argv)
    if a.cmd == "serve" and a.no_build:
        serve(a.out, a.port)
        return 0
    res = build(a.file, a.out)
    print(json.dumps(res, ensure_ascii=False), flush=True)
    if res.get("status") != "ok":
        return 1
    if a.cmd == "serve":
        serve(a.out, a.port)
    return 0


if __name__ == "__main__":
    sys.exit(main())
