"""Presence generators and the public-change audit (spec 5.4, M7).

    python -m elastic_match.presence github-readme [--file F] [--all-skills]   # -> data/presence/github_readme/
    python -m elastic_match.presence linkedin [--file F]                       # -> data/presence/linkedin/
    python -m elastic_match.presence list [--status S] [--target T]
    python -m elastic_match.presence approve --id N [--by owner]
    python -m elastic_match.presence applied --id N                            # the owner applied it by hand
    python -m elastic_match.presence reject --id N

Generators read brand.yaml (or --file) and write review artifacts under data/presence/, never to a
live location. Each generation diffs against the previous non-rejected artifact of the same target
and records a `brand_changes` row with status `proposed`; nothing changed means no row.

Code never pushes, posts or calls a write API: the owner reviews the diff, approves it, pastes or
commits it by hand, then marks it applied (CLAUDE.md: human approval for public actions).

Truthfulness: every value in an artifact comes from a brand field; templates add only headings and
joining words. Private contact fields are never rendered, and a rendered artifact containing one is
refused. Changes generated from a draft brand (brand.draft.yaml) are recorded but can't be approved.
"""
from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import jinja2

from elastic_match import brand as brand_mod
from elastic_match import db

TEMPLATES = db.ROOT / "templates" / "presence"
OUT = db.DATA / "presence"
TARGETS = {"github_readme": ("github_readme.md.j2", "md"), "linkedin": ("linkedin.txt.j2", "txt")}
CLI_TARGETS = {"github-readme": "github_readme", "linkedin": "linkedin"}
STATUSES = ("proposed", "approved", "applied", "rejected")
_MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
_CATEGORY = {"language": "Languages", "framework": "Frameworks", "tool": "Tools", "platform": "Platforms",
             "domain": "Domains", "practice": "Practices"}
_LINK_LABEL = {"github": "GitHub", "linkedin": "LinkedIn", "portfolio": "Portfolio", "gitlab": "GitLab"}


# --- rendering (pure) ------------------------------------------------------------------------

def fmt_date(d: str | None) -> str | None:
    if not d:
        return None
    y, _, m = d.partition("-")
    return f"{_MONTHS[int(m) - 1]} {y}" if m else y


def span(x, warnings: list[str] | None = None) -> str:
    """'Apr 2025 – Present' etc. A non-current role without an end date is flagged, never shown as current."""
    start, end = fmt_date(x.start), fmt_date(x.end)
    current = getattr(x, "current", False)
    if current:
        end = "Present"
    elif not end and isinstance(x, brand_mod.Role):
        end = "[end date missing]"
        if warnings is not None:
            warnings.append(f"{x.id}: not current and no end date")
    if start and end:
        return f"{start} – {end}"
    return start or end or ""


def private_values(b: brand_mod.Brand) -> list[str]:
    """Private contact values that aren't also public. A city that's also public, or a role's location
    (a brand fact in its own right), isn't a leak."""
    pub, prv = b.identity.public, b.identity.private
    public = {v for v in (pub.email, pub.phone, pub.city, pub.address, *pub.links.values()) if v}
    public |= {r.location for r in b.roles if r.location}
    vals = [v for v in (prv.email, prv.phone, prv.city, prv.address, *prv.links.values()) if v]
    return [v for v in vals if v not in public and len(v.strip()) >= 3]


def leaks(text: str, b: brand_mod.Brand) -> list[str]:
    """Names of private fields whose value appears in text (names only: never echo the value)."""
    prv = b.identity.private
    fields = {"email": prv.email, "phone": prv.phone, "city": prv.city, "address": prv.address,
              **{f"links.{k}": v for k, v in prv.links.items()}}
    bad = set(private_values(b))
    low = text.lower()
    digits = re.sub(r"\D", "", text)
    out = []
    for name, v in fields.items():
        if not v or v not in bad:
            continue
        if v.lower() in low or (name == "phone" and len(re.sub(r"\D", "", v)) >= 7
                                and re.sub(r"\D", "", v) in digits):
            out.append(name)
    return out


def context(b: brand_mod.Brand, *, all_skills: bool = False, max_projects: int = 6) -> tuple[dict, list[str]]:
    warnings: list[str] = []
    roles = [{"id": r.id, "title": r.title, "employer": r.employer, "location": r.location, "current": r.current,
              "span": span(r, warnings), "bullets": [x.text for x in r.bullets]} for r in b.roles]
    projects = [{"id": p.id, "name": p.name, "url": p.url if p.public else None, "span": span(p),
                 "bullets": [x.text.rstrip(".") for x in p.bullets]} for p in b.projects][:max_projects]
    education = [{"degree": e.degree, "field": e.field, "institution": e.institution, "span": span(e),
                  "notes": [x.text for x in e.notes]} for e in b.education]
    shown = [s for s in b.skills if all_skills or s.evidence]
    by_cat: dict[str, list[str]] = {}
    for s in shown:
        by_cat.setdefault(_CATEGORY[s.category], []).append(s.name)
    # top skills: most evidence first, brand order breaks ties
    top = [s.name for s in sorted(shown, key=lambda s: -len(s.evidence))][:10]
    pub = b.identity.public
    links = [(_LINK_LABEL.get(k, k.capitalize()), v) for k, v in pub.links.items()]
    if pub.email:
        links.append(("Email", pub.email))
    ctx = {"name": b.identity.name, "headline": b.identity.headline,
           "current": [r for r in roles if r["current"]], "previous": [r for r in roles if not r["current"]],
           "roles": roles, "projects": projects, "education": education,
           "skills": list(by_cat.items()), "skill_names": [s.name for s in shown],
           "top_skills": top, "links": links,
           "achievements": [a.text + (f" ({a.date})" if a.date else "") for a in b.achievements]}
    return ctx, warnings


def render(target: str, b: brand_mod.Brand, **kw) -> tuple[str, list[str]]:
    tpl, _ = TARGETS[target]
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(TEMPLATES), undefined=jinja2.StrictUndefined,
                             trim_blocks=True, lstrip_blocks=True, keep_trailing_newline=True)
    ctx, warnings = context(b, **kw)
    if target == "linkedin":
        ctx = {**ctx, "skills": ctx["skill_names"]}
    text = env.get_template(tpl).render(**ctx)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip() + "\n"
    return text, warnings


# --- the audit trail -------------------------------------------------------------------------

def _is_draft(path: Path) -> bool:
    return "draft" in path.name.lower()


def _previous(conn, target: str):
    """Latest non-rejected change of this target whose artifact still exists."""
    for row in conn.execute("SELECT * FROM brand_changes WHERE target=? AND status!='rejected' ORDER BY id DESC",
                            (target,)):
        p = db.ROOT / row["artifact_path"] if row["artifact_path"] else None
        if p and p.exists():
            return row, p.read_text(encoding="utf-8")
    return None, None


def generate(conn, target: str, file: str | Path | None = None, **kw) -> dict:
    path = Path(file or brand_mod.BRAND)
    res = brand_mod.check(path)
    if res["status"] != "ok":
        return res
    b = brand_mod.load(path)
    text, warnings = render(target, b, **kw)
    bad = leaks(text, b)
    if bad:
        return {"status": "refused", "target": target, "reason": "private fields in artifact", "fields": bad}
    version = ("draft:" if _is_draft(path) else "") + (brand_mod.version(path) or "")
    prev_row, prev_text = _previous(conn, target)
    if prev_text == text:
        return {"status": "unchanged", "target": target, "id": prev_row["id"], "brand_version": version,
                "warnings": warnings}
    _, ext = TARGETS[target]
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    out = OUT / target / f"{target}-{stamp}-{hashlib.sha1(text.encode()).hexdigest()[:8]}.{ext}"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    if prev_text is None:
        diff = text
    else:
        diff = "".join(difflib.unified_diff(prev_text.splitlines(True), text.splitlines(True),
                                            fromfile=f"change {prev_row['id']}", tofile="proposed"))
    try:
        rel = out.relative_to(db.ROOT).as_posix()
    except ValueError:
        rel = out.as_posix()
    cur = conn.execute("INSERT INTO brand_changes (target, brand_version, diff, artifact_path, status, proposed_at, note)"
                       " VALUES (?, ?, ?, ?, 'proposed', ?, ?)",
                       (target, version, diff, rel, db.now(), "generated from a draft brand" if _is_draft(path) else None))
    conn.commit()
    lines = diff.splitlines()
    return {"status": "proposed", "target": target, "id": cur.lastrowid, "artifact": rel, "brand_version": version,
            "first_version": prev_text is None, "previous_id": prev_row["id"] if prev_row else None,
            "added": sum(1 for x in lines if x.startswith("+") and not x.startswith("+++")) if prev_text else len(lines),
            "removed": sum(1 for x in lines if x.startswith("-") and not x.startswith("---")) if prev_text else 0,
            "draft": _is_draft(path), "warnings": warnings}


_NEXT = {"approve": ("proposed",), "applied": ("approved",), "reject": ("proposed", "approved")}


def transition(conn, action: str, cid: int, by: str = "owner") -> dict:
    row = conn.execute("SELECT * FROM brand_changes WHERE id=?", (cid,)).fetchone()
    if not row:
        return {"status": "error", "error": f"no brand change {cid}"}
    if row["status"] not in _NEXT[action]:
        return {"status": "error", "id": cid, "error": f"can't {action} a change that is {row['status']}"}
    now = db.now()
    if action == "approve":
        if (row["brand_version"] or "").startswith("draft:"):
            return {"status": "error", "id": cid, "error": "generated from a draft brand; approve the brand first, then regenerate"}
        conn.execute("UPDATE brand_changes SET status='approved', approved_by=?, approved_at=? WHERE id=?", (by, now, cid))
    elif action == "applied":
        conn.execute("UPDATE brand_changes SET status='applied', applied_at=? WHERE id=?", (now, cid))
    else:
        conn.execute("UPDATE brand_changes SET status='rejected', note=COALESCE(note || '; ', '') || ? WHERE id=?",
                     (f"rejected {now}", cid))
    conn.commit()
    new = conn.execute("SELECT status FROM brand_changes WHERE id=?", (cid,)).fetchone()["status"]
    return {"status": "ok", "id": cid, "target": row["target"], "change": new}


def list_changes(conn, status: str | None = None, target: str | None = None) -> dict:
    q, args = "SELECT id, target, status, brand_version, artifact_path, proposed_at, approved_at, applied_at FROM brand_changes", []
    where = []
    if status:
        where.append("status=?"); args.append(status)
    if target:
        where.append("target=?"); args.append(target)
    if where:
        q += " WHERE " + " AND ".join(where)
    rows = [dict(r) for r in conn.execute(q + " ORDER BY id DESC LIMIT 50", args)]
    counts = {s: 0 for s in STATUSES}
    for r in conn.execute("SELECT status, COUNT(*) n FROM brand_changes GROUP BY status"):
        counts[r["status"]] = r["n"]
    return {"status": "ok", "counts": counts, "changes": rows}


def main(argv=None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="python -m elastic_match.presence")
    ap.add_argument("cmd", choices=[*CLI_TARGETS, "list", "approve", "applied", "reject"])
    ap.add_argument("--file")
    ap.add_argument("--id", type=int)
    ap.add_argument("--by", default="owner")
    ap.add_argument("--status", choices=STATUSES)
    ap.add_argument("--target", choices=list(TARGETS))
    ap.add_argument("--all-skills", action="store_true", help="list skills without evidence too")
    ap.add_argument("--db")
    a = ap.parse_args(argv)
    conn = db.connect(a.db)
    if a.cmd in CLI_TARGETS:
        out = generate(conn, CLI_TARGETS[a.cmd], a.file, all_skills=a.all_skills)
    elif a.cmd == "list":
        out = list_changes(conn, a.status, a.target)
    else:
        if a.id is None:
            ap.error(f"{a.cmd} needs --id")
        out = transition(conn, a.cmd, a.id, a.by)
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out.get("status") in ("ok", "proposed", "unchanged") else 1


if __name__ == "__main__":
    sys.exit(main())
