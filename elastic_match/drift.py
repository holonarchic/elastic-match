"""Drift checker: the brand source of truth vs. what the public sees (spec 5.4, M7).

    python -m elastic_match.drift [--file F] [--portfolio PATH|URL] [--github USER] [--resume PDF]
                            [--github-json FIXTURE] [--offline]

Targets:
- portfolio: developerFolio's src/portfolio.js (local file by default, or a URL to the raw file),
  parsed with regexes, no JS runtime;
- github: the user's public profile, repos and profile README via the unauthenticated REST API.
  The username comes from the brand's public `github` link unless --github is given. Pinned repos
  aren't exposed by the REST API without a token, so they're not checked. A rate limit marks the
  target incomplete instead of failing. --github-json reads a saved {"user", "repos", "readme"}
  fixture; --offline skips GitHub;
- resume (optional): a PDF's text via pypdf, skipped with a note when pypdf isn't installed.

Item kinds: missing (in the brand, not in the target), stale (same fact, older or different value),
contradictory (target says something the brand rules out), foreign (in the target, not in the brand
at all), exposed (target shows a field the brand marks private; the value is never printed).
Hidden portfolio sections (display: false) go to `info` and don't gate.

Exit code: 0 no drift, 1 drift found, 2 no drift found but a target couldn't be checked. Output is
compact JSON with no contact details; a copy is saved under data/presence/drift/.
"""
from __future__ import annotations

import argparse
import base64
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import requests

from elastic_match import brand as brand_mod
from elastic_match import db

OUT = db.DATA / "presence" / "drift"
PORTFOLIO = db.ROOT / "portfolio" / "developerFolio" / "src" / "portfolio.js"
API = "https://api.github.com"
UA = {"User-Agent": "elastic-match-drift", "Accept": "application/vnd.github+json"}
_MONTH = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
_STOP = set("a an and the of for to in on with by at from as is are was be into over across using via that this "
            "it its their our my i we".split())
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE = re.compile(r"(?<![\w-])(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}(?![\w-])")


# --- small text helpers ----------------------------------------------------------------------

def norm(s: str | None) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", (s or "").lower())).strip()


def norm_org(s: str | None) -> str:
    s = norm(re.sub(r"\(.*?\)", "", s or ""))
    return re.sub(r"\b(group|inc|ltd|llc|corp|corporation|co|company|systems|ventures)\b", "", s).strip()


def same_org(a: str, b: str) -> bool:
    x, y = norm_org(a).replace(" ", ""), norm_org(b).replace(" ", "")
    return bool(x and y) and (x == y or x in y or y in x)


def words(s: str) -> set[str]:
    return {w for w in norm(s).split() if w not in _STOP and len(w) > 1}


def overlap(a: str, b: str) -> float:
    """Share of a's content words found in b."""
    wa = words(a)
    return len(wa & words(b)) / len(wa) if wa else 0.0


def numbers(s: str) -> set[str]:
    return {n.replace(",", "") for n in re.findall(r"\d[\d,]*(?:\.\d+)?", s or "") if not re.fullmatch(r"(19|20)\d\d", n)}


def parse_date(s: str) -> str | None:
    s = s.strip().lower()
    m = re.search(r"([a-z]{3})[a-z]*\.?\s+((?:19|20)\d\d)", s)
    if m and m.group(1) in _MONTH:
        return f"{m.group(2)}-{_MONTH[m.group(1)]:02d}"
    m = re.search(r"\b((?:19|20)\d\d)(?:-(\d\d))?\b", s)
    if m:
        return m.group(1) + (f"-{m.group(2)}" if m.group(2) else "")
    return None


def parse_range(s: str | None) -> tuple[str | None, str | None, bool]:
    """'April 2025 – Present' -> ('2025-04', None, True)."""
    if not s:
        return None, None, False
    parts = re.split(r"\s+[–—-]\s+|\s*[–—]\s*|\s+to\s+", s.strip(), maxsplit=1)
    start = parse_date(parts[0])
    end_s = parts[1] if len(parts) > 1 else ""
    present = bool(re.search(r"present|current|now", end_s, re.I))
    return start, (None if present else parse_date(end_s) if end_s else None), present


def date_differs(brand_d: str | None, other: str | None) -> bool:
    if not brand_d or not other:
        return False
    n = min(len(brand_d), len(other))
    return brand_d[:n] != other[:n]


def item(kind: str, what: str, desc: str, fact: str | None = None, **extra) -> dict:
    out = {"kind": kind, "what": what, "item": desc[:200]}
    if fact:
        out["fact"] = fact
    out.update(extra)
    return out


def redact(obj, brand: brand_mod.Brand):
    """Strip every contact value (public or private) and anything that looks like an email or phone."""
    vals = []
    for c in (brand.identity.public, brand.identity.private):
        vals += [v for v in (c.email, c.phone, c.address) if v]
    s = json.dumps(obj, ensure_ascii=False)
    s = _PHONE.sub("[redacted]", _EMAIL.sub("[redacted]", s))
    for v in sorted(set(vals), key=len, reverse=True):
        s = s.replace(json.dumps(v, ensure_ascii=False)[1:-1], "[redacted]")
    return json.loads(s)


# --- portfolio.js (regex parse) --------------------------------------------------------------

def _str(rx: str, text: str) -> str | None:
    m = re.search(r"\b" + rx + r'\s*:\s*(?:emoji\(\s*)?(["\'`])((?:\\.|(?!\1).)*)\1', text, re.S)
    return m.group(2) if m else None


def _block(name: str, text: str) -> str:
    """The object literal after `const name =` (brace-balanced, strings respected)."""
    m = re.search(r"\b(?:const|let|var)\s+" + re.escape(name) + r"\s*=\s*\{", text)
    if not m:
        return ""
    i, depth, quote = m.end() - 1, 0, None
    for j in range(i, len(text)):
        ch = text[j]
        if quote:
            if ch == "\\":
                continue
            if ch == quote and text[j - 1] != "\\":
                quote = None
        elif ch in "\"'`":
            quote = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[i:j + 1]
    return text[i:]


def _objects(block: str, key: str) -> list[str]:
    """Top-level object literals inside the array `key: [ ... ]` of a block."""
    m = re.search(r"\b" + key + r"\s*:\s*\[", block)
    if not m:
        return []
    out, depth, start, quote = [], 0, None, None
    for j in range(m.end(), len(block)):
        ch = block[j]
        if quote:
            if ch == quote and block[j - 1] != "\\":
                quote = None
            continue
        if ch in "\"'`":
            quote = ch
        elif ch == "{":
            if depth == 0:
                start = j
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0 and start is not None:
                out.append(block[start:j + 1])
        elif ch == "]" and depth == 0:
            break
    return out


def _list(block: str, key: str) -> list[str]:
    m = re.search(r"\b" + key + r"\s*:\s*\[(.*?)\]", block, re.S)
    if not m:
        return []
    return [x[1] for x in re.findall(r'(["\'`])((?:\\.|(?!\1).)*)\1', m.group(1), re.S)]


def _display(block: str) -> bool:
    m = re.search(r"\bdisplay\s*:\s*(true|false|\"true\"|\"false\")", block)
    return not m or "true" in m.group(1)


def parse_portfolio(text: str) -> dict:
    g = _block("greeting", text)
    work = _block("workExperiences", text)
    edu = _block("educationInfo", text)
    skills = _block("skillsSection", text)
    proj = _block("bigProjects", text)
    ach = _block("achievementSection", text)
    social = _block("socialMediaLinks", text)
    contact = _block("contactInfo", text)
    return {
        "name": _str("username", g), "subtitle": _str("subTitle", g),
        "roles": [{"title": _str("role", o), "company": _str("company", o), "date": _str("date", o),
                   "bullets": _list(o, "descBullets")} for o in _objects(work, "experience")],
        "roles_visible": _display(work),
        "schools": [{"school": _str("schoolName", o), "degree": _str("subHeader", o), "date": _str("duration", o),
                     "bullets": _list(o, "descBullets")} for o in _objects(edu, "schools")],
        "skills": re.findall(r'skillName\s*:\s*"([^"]*)"', skills),
        "projects": [{"name": _str("projectName", o), "desc": _str("projectDesc", o),
                      "urls": re.findall(r'url\s*:\s*"([^"]+)"', o)} for o in _objects(proj, "projects")],
        "achievements": [{"title": _str("title", o), "subtitle": _str("subtitle", o)}
                         for o in _objects(ach, "achievementsCards")],
        "achievements_visible": _display(ach) if ach else False,
        "sections": {name: {"visible": _display(blk), "entries": len(_objects(blk, key)) or len(_list(blk, key))}
                     for name, key in (("blogSection", "blogs"), ("talkSection", "talks"),
                                       ("podcastSection", "podcast"))
                     if (blk := _block(name, text))},
        "links": {k: v for k, v in re.findall(r'(\w+)\s*:\s*"([^"]+)"', social)},
        "social_visible": _display(social),
        "phone": _str("number", contact), "email": _str("email_address", contact) or
                 (re.findall(r'gmail\s*:\s*"([^"]+)"', social) or [None])[0],
    }


_LEVEL = [("doctorate", r"\b(ph\.?d|doctor)"), ("master", r"\b(master|m\.?sc?|m\.?eng|mba|ms)\b"),
          ("bachelor", r"\b(bachelor|b\.?sc?|b\.?eng|b\.?a|bs|ba)\b"), ("diploma", r"\b(diploma|certificate)\b")]


def degree_level(s: str | None) -> str | None:
    s = (s or "").lower()
    for level, rx in _LEVEL:
        if re.search(rx, s):
            return level
    return None


def _brand_texts(b: brand_mod.Brand) -> list[str]:
    return [x.text for _, x in brand_mod.bullets(b)] + [a.text for a in b.achievements]


_ALIAS = {"gcp": "google cloud platform", "google cloud": "google cloud platform", "aws": "amazon web services",
          "js": "javascript", "ts": "typescript", "k8s": "kubernetes", "node": "node js", "nodejs": "node js",
          "postgres": "postgresql", "golang": "go", "c sharp": "c#", "net": "dotnet", "ml": "machine learning",
          "ai": "artificial intelligence"}


def _skill_parts(name: str) -> set[str]:
    """Comparable forms of a skill name: 'HTML5' ~ 'HTML/CSS/SCSS', 'GCP' ~ 'Google Cloud Platform'."""
    base = re.sub(r"\(.*?\)", "", name)
    parts = {norm(p) for p in re.split(r"[/,]| and ", base) if norm(p)} | {norm(base)}
    parts |= {re.sub(r"\d+$", "", p).strip() for p in parts}
    parts |= {_ALIAS[p] for p in parts if p in _ALIAS}
    return {p for p in parts if p}


def _check_dates(out, what, fact, label, brand_x, start, end, present):
    current = getattr(brand_x, "current", False)
    if date_differs(brand_x.start, start):
        out.append(item("stale", what, f"{label}: start {start} vs brand {brand_x.start}", fact))
    if present and not current:
        if isinstance(brand_x, brand_mod.Role) or brand_x.end:
            ended = f"ended {brand_x.end}" if brand_x.end else "isn't current (end date not recorded yet)"
            out.append(item("stale", what, f"{label}: shown as Present, brand says it {ended}", fact))
    elif end and current:
        out.append(item("stale", what, f"{label}: shown as ended {end}, brand says current", fact))
    elif date_differs(brand_x.end, end):
        out.append(item("stale", what, f"{label}: end {end} vs brand {brand_x.end}", fact))


def check_portfolio(p: dict, b: brand_mod.Brand) -> dict:
    items, info = [], []
    vis = p["roles_visible"]
    sink = items if vis else info
    if p["name"] and norm(p["name"]) != norm(b.identity.name):
        items.append(item("contradictory", "identity", "name differs from brand"))
    texts = _brand_texts(b)
    matched = set()
    for r in p["roles"]:
        label = f"{r['title']} at {r['company']}"
        br = next((x for x in b.roles if same_org(x.employer, r["company"] or "")), None)
        if not br:
            sink.append(item("foreign", "role", f"{label} is not in the brand"))
            continue
        matched.add(br.id)
        if r["title"] and norm(re.sub(r"\(.*?\)", "", r["title"])) != norm(re.sub(r"\(.*?\)", "", br.title)):
            sink.append(item("stale", "role", f"{label}: title differs from brand '{br.title}'", br.id))
        _check_dates(sink, "role", br.id, label, br, *parse_range(r["date"]))
        role_texts = [x.text for x in br.bullets]
        for bl in r["bullets"]:
            best = max(role_texts, key=lambda t: overlap(bl, t), default="")
            if overlap(bl, best) < 0.5:
                sink.append(item("foreign", "bullet", f"{br.employer}: '{bl[:90]}' has no matching brand bullet", br.id))
            elif numbers(bl) - numbers(" ".join(role_texts)):
                sink.append(item("contradictory", "bullet",
                                 f"{br.employer}: numbers {sorted(numbers(bl) - numbers(' '.join(role_texts)))} "
                                 f"not in the brand bullets", best and next(x.id for x in br.bullets if x.text == best)))
    for br in b.roles:
        if br.id not in matched and p["roles"]:
            sink.append(item("missing", "role", f"{br.title} at {br.employer} is not on the portfolio", br.id))

    used_edu = set()
    for s in p["schools"]:
        level = degree_level(s["degree"])
        be = next((e for e in b.education if same_org(e.institution, s["school"] or "")
                   and degree_level(e.degree) == level), None)
        label = f"{s['degree']}, {s['school']}"
        if not be:
            items.append(item("foreign", "education", f"{label} is not in the brand"))
            continue
        used_edu.add(be.id)
        if be.field and norm(be.field) not in norm(s["degree"]):
            items.append(item("stale", "education", f"{label}: field differs from brand '{be.field}'", be.id))
        _check_dates(items, "education", be.id, label, be, *parse_range(s["date"]))
        for bl in s["bullets"]:
            if max((overlap(bl, t) for t in texts), default=0) < 0.5:
                items.append(item("foreign", "education", f"{be.institution}: '{bl[:90]}' is not in the brand", be.id))
    for e in b.education:
        if e.id not in used_edu and p["schools"]:
            items.append(item("missing", "education", f"{e.degree}, {e.institution} is not on the portfolio", e.id))

    if p["skills"]:
        brand_parts = {s.id: _skill_parts(s.name) for s in b.skills}
        all_parts = set().union(*brand_parts.values()) if brand_parts else set()
        shown = set()
        for name in p["skills"]:
            parts = _skill_parts(name)
            if parts & all_parts:
                shown |= parts
            else:
                items.append(item("foreign", "skill", f"skill '{name}' is not in the brand"))
        for s in b.skills:
            if s.evidence and not (brand_parts[s.id] & shown):
                items.append(item("missing", "skill", f"skill '{s.name}' is not on the portfolio", s.id))

    pnames = []
    for pr in p["projects"]:
        bp = next((x for x in b.projects if norm(x.name) == norm(pr["name"])), None)
        if not bp:
            items.append(item("foreign", "project", f"project '{pr['name']}' is not in the brand"))
            continue
        pnames.append(bp.id)
        if bp.url and bp.public and pr["urls"] and not any(u.rstrip("/") == bp.url.rstrip("/") for u in pr["urls"]):
            items.append(item("stale", "project", f"{bp.name}: link differs from brand", bp.id))
        if pr["desc"]:
            for n in sorted(numbers(pr["desc"]) - numbers(" ".join(x.text for x in bp.bullets))):
                items.append(item("contradictory", "project", f"{bp.name}: number {n} not in the brand bullets", bp.id))
    for bp in b.projects:
        if bp.public and bp.id not in pnames and p["projects"]:
            items.append(item("missing", "project", f"project '{bp.name}' is not on the portfolio", bp.id))

    ach_sink = items if p["achievements_visible"] else info
    for a in p["achievements"]:
        text = f"{a['title']} {a['subtitle'] or ''}"
        if max((overlap(text, t) for t in texts), default=0) < 0.5:
            ach_sink.append(item("foreign", "achievement", f"'{a['title']}' is not in the brand"
                                 + ("" if p["achievements_visible"] else " (section hidden)")))
    for name, sec in p["sections"].items():
        if sec["entries"]:
            (items if sec["visible"] else info).append(
                item("foreign", "section", f"{name}: {sec['entries']} {'entry' if sec['entries'] == 1 else 'entries'} not in the brand"
                     + ("" if sec["visible"] else " (section hidden)")))

    items += _contact_checks("portfolio", p.get("phone"), p.get("email"), p.get("links", {}),
                             b, visible=p.get("social_visible", True))
    return {"status": "checked", "items": items, "info": info}


def _contact_checks(target, phone, email, links, b, visible=True) -> list[dict]:
    """Compare contact fields by name only; values are never put in the output."""
    out = []
    pub, prv = b.identity.public, b.identity.private
    digits = lambda s: re.sub(r"\D", "", s or "")
    if phone:
        if prv.phone and digits(prv.phone)[-7:] == digits(phone)[-7:] and digits(prv.phone) != digits(pub.phone):
            out.append(item("exposed", "contact", f"{target} shows the phone number the brand marks private"))
        elif not pub.phone:
            out.append(item("contradictory", "contact", f"{target} shows a phone number; the brand has no public phone"))
    if email:
        if prv.email and email.lower() == prv.email.lower() and email.lower() != (pub.email or "").lower():
            out.append(item("exposed", "contact", f"{target} shows the email the brand marks private"))
        elif pub.email and email.lower() != pub.email.lower():
            out.append(item("stale", "contact", f"{target} email differs from the brand's public email"))
    for k, v in (links or {}).items():
        bv = pub.links.get(k)
        if bv and v.startswith("http") and v.rstrip("/").lower() != bv.rstrip("/").lower():
            out.append(item("stale", "link", f"{target} {k} link differs from the brand"))
    return out


# --- GitHub (public REST API) ----------------------------------------------------------------

def github_user(b: brand_mod.Brand) -> str | None:
    url = b.identity.public.links.get("github") or ""
    m = re.search(r"github\.com/([A-Za-z0-9-]+)", url)
    return m.group(1) if m else None


class RateLimited(Exception):
    pass


def fetch_github(user: str, session=None, timeout=15) -> dict:
    s = session or requests.Session()

    def get(path, ok404=False):
        r = s.get(API + path, headers=UA, timeout=timeout)
        if r.status_code in (403, 429) and (r.headers.get("X-RateLimit-Remaining") == "0" or r.status_code == 429):
            reset = r.headers.get("X-RateLimit-Reset")
            when = datetime.fromtimestamp(int(reset), timezone.utc).isoformat(timespec="minutes") if reset else "later"
            raise RateLimited(f"GitHub API rate limit reached; retry after {when}")
        if r.status_code == 404 and ok404:
            return None
        r.raise_for_status()
        return r.json()

    data = {"user": get(f"/users/{user}"), "repos": get(f"/users/{user}/repos?per_page=100&type=owner&sort=updated")}
    rd = get(f"/repos/{user}/{user}/readme", ok404=True)
    data["readme"] = base64.b64decode(rd["content"]).decode("utf-8", "replace") if rd and rd.get("content") else None
    return data


def check_github(data: dict, b: brand_mod.Brand, applied_readme: str | None = None) -> dict:
    items, info = [], []
    u = data.get("user") or {}
    repos = [r for r in data.get("repos") or [] if not r.get("fork") and not r.get("archived")]
    if u.get("name") and norm(u["name"]) != norm(b.identity.name):
        items.append(item("contradictory", "profile", "profile name differs from brand"))
    if b.identity.headline:
        if not u.get("bio"):
            items.append(item("missing", "profile", "profile bio is empty (brand has a headline)"))
        elif overlap(b.identity.headline, u["bio"]) < 0.5:
            items.append(item("stale", "profile", f"bio '{u['bio'][:80]}' doesn't match brand headline"))
    current = [r for r in b.roles if r.current]
    company = (u.get("company") or "").strip().lstrip("@").strip()
    if company:
        if not any(same_org(r.employer, company) for r in current):
            past = next((r for r in b.roles if same_org(r.employer, company)), None)
            items.append(item("stale" if past else "foreign", "profile",
                              f"profile company '{company}' is " + ("a past employer" if past else "not a current brand employer"),
                              past.id if past else None))
    elif current:
        items.append(item("missing", "profile", f"profile company empty; brand role at {current[0].employer} is current",
                          current[0].id))
    blog = (u.get("blog") or "").rstrip("/").lower()
    port = (b.identity.public.links.get("portfolio") or "").rstrip("/").lower()
    if port and blog and blog.replace("https://", "").replace("http://", "") != port.replace("https://", "").replace("http://", ""):
        items.append(item("stale", "link", "profile website differs from the brand portfolio link"))
    names = {r["name"].lower(): r for r in data.get("repos") or []}
    project_repos = set()
    for p in b.projects:
        m = re.search(r"github\.com/[^/]+/([^/#?]+)", p.url or "")
        if not (p.public and m):
            continue
        r = names.get(m.group(1).lower().removesuffix(".git"))
        project_repos.add(m.group(1).lower().removesuffix(".git"))
        if not r:
            items.append(item("missing", "repo", f"{p.name}: repo not found among public repos", p.id))
        elif not r.get("description"):
            items.append(item("missing", "repo", f"{p.name}: repo has no description", p.id))
    nodesc = [r["name"] for r in repos if not r.get("description") and r["name"].lower() not in project_repos]
    if nodesc:
        items.append(item("missing", "repo", f"{len(nodesc)} public repos have no description: "
                          + ", ".join(nodesc[:8]) + (" ..." if len(nodesc) > 8 else ""), n=len(nodesc)))
    if data.get("readme") is None:
        items.append(item("missing", "readme", "no profile README (run `python -m elastic_match.presence github-readme`)"))
    elif applied_readme is not None and data["readme"].strip() != applied_readme.strip():
        items.append(item("stale", "readme", "profile README differs from the last applied github_readme change"))
    if u.get("email"):
        items += _contact_checks("github", None, u["email"], {}, b)
    info.append(item("note", "pinned", "pinned repos need GraphQL with a token; not checked"))
    info.append(item("note", "repos", f"{len(repos)} public non-fork repos"))
    return {"status": "checked", "items": items, "info": info}


def applied_readme(conn) -> str | None:
    row = conn.execute("SELECT artifact_path FROM brand_changes WHERE target='github_readme' AND status='applied'"
                       " ORDER BY id DESC LIMIT 1").fetchone()
    if row and row["artifact_path"] and (db.ROOT / row["artifact_path"]).exists():
        return (db.ROOT / row["artifact_path"]).read_text(encoding="utf-8")
    return None


# --- resume PDF ------------------------------------------------------------------------------

def pdf_text(path: str | Path) -> str | None:
    try:
        import pypdf
    except ImportError:
        return None
    return "\n".join(pg.extract_text() or "" for pg in pypdf.PdfReader(str(path)).pages)


_RANGE = re.compile(r"((?:[A-Za-z]{3,9}\.?\s+)?(?:19|20)\d\d)\s*[–—-]+\s*((?:[A-Za-z]{3,9}\.?\s+)?(?:19|20)\d\d|Present|Current|Now)",
                    re.I)


def check_resume(text: str, b: brand_mod.Brand) -> dict:
    items = []
    flat = re.sub(r"\s+", " ", text)
    low = flat.lower()
    for r in b.roles:
        key = norm_org(r.employer)
        pos = low.find(key) if key else -1
        if pos < 0:
            items.append(item("missing", "role", f"{r.title} at {r.employer} is not on the resume", r.id))
            continue
        window = flat[max(0, pos - 120):pos + 200]
        m = _RANGE.search(flat[pos:pos + 200]) or _RANGE.search(window)
        if m:
            _check_dates(items, "role", r.id, f"{r.title} at {r.employer}", r, *parse_range(f"{m.group(1)} – {m.group(2)}"))
    for e in b.education:
        if norm_org(e.institution) not in low:
            items.append(item("missing", "education", f"{e.degree}, {e.institution} is not on the resume", e.id))
    return {"status": "checked", "items": items, "info": []}


# --- run -------------------------------------------------------------------------------------

def _read_portfolio(src: str | Path) -> str:
    s = str(src)
    if s.startswith(("http://", "https://")):
        r = requests.get(s, headers={"User-Agent": UA["User-Agent"]}, timeout=20)
        r.raise_for_status()
        return r.text
    return Path(s).read_text(encoding="utf-8")


def run(brand_file=None, portfolio=None, github=None, resume=None, github_json=None, offline=False,
        session=None, conn=None) -> dict:
    path = Path(brand_file or brand_mod.BRAND)
    res = brand_mod.check(path)
    if res["status"] != "ok":
        return {"status": "error", "brand": res}
    b = brand_mod.load(path)
    targets: dict[str, dict] = {}
    try:
        targets["portfolio"] = check_portfolio(parse_portfolio(_read_portfolio(portfolio or PORTFOLIO)), b)
    except (OSError, requests.RequestException) as e:
        targets["portfolio"] = {"status": "skipped", "note": f"couldn't read portfolio: {type(e).__name__}"}
    user = github or github_user(b)
    if github_json:
        data = json.loads(Path(github_json).read_text(encoding="utf-8"))
        targets["github"] = check_github(data, b, applied_readme(conn) if conn else None)
    elif offline:
        targets["github"] = {"status": "skipped", "note": "offline"}
    elif not user:
        targets["github"] = {"status": "skipped", "note": "no github link in the brand's public links; pass --github"}
    else:
        try:
            targets["github"] = check_github(fetch_github(user, session), b, applied_readme(conn) if conn else None)
        except RateLimited as e:
            targets["github"] = {"status": "incomplete", "note": str(e)}
        except requests.RequestException as e:
            targets["github"] = {"status": "incomplete", "note": f"GitHub API error: {type(e).__name__}"}
    if resume:
        text = pdf_text(resume)
        targets["resume"] = ({"status": "skipped", "note": "pypdf not installed"} if text is None
                             else check_resume(text, b))
    counts = {k: len(v.get("items", [])) for k, v in targets.items()}
    incomplete = [k for k, v in targets.items() if v["status"] == "incomplete"]
    drift = sum(counts.values())
    out = {"status": "drift" if drift else ("incomplete" if incomplete else "clean"),
           "brand": path.name, "brand_kind": "draft" if "draft" in path.name.lower() else
           ("approved" if path.resolve() == brand_mod.BRAND.resolve() else "file"),
           "brand_version": brand_mod.version(path), "counts": counts,
           "by_kind": {}, "targets": targets}
    for v in targets.values():
        for it in v.get("items", []):
            out["by_kind"][it["kind"]] = out["by_kind"].get(it["kind"], 0) + 1
    return redact(out, b)


def save(out: dict) -> str:
    OUT.mkdir(parents=True, exist_ok=True)
    p = OUT / f"drift-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}.json"
    p.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    try:
        return p.relative_to(db.ROOT).as_posix()
    except ValueError:
        return p.as_posix()


def exit_code(out: dict) -> int:
    return {"clean": 0, "drift": 1, "incomplete": 2}.get(out.get("status"), 1)


def main(argv=None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="python -m elastic_match.drift")
    ap.add_argument("--file")
    ap.add_argument("--portfolio")
    ap.add_argument("--github")
    ap.add_argument("--resume")
    ap.add_argument("--github-json")
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--db")
    a = ap.parse_args(argv)
    conn = db.connect(a.db)
    out = run(a.file, a.portfolio, a.github, a.resume, a.github_json, a.offline, conn=conn)
    if out.get("status") != "error":
        out["saved"] = save(out)
    print(json.dumps(out, ensure_ascii=False))
    return exit_code(out)


if __name__ == "__main__":
    sys.exit(main())
