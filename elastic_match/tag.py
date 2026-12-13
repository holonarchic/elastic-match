"""Rule tags for canonical posts (decision 8: tags, never filters at fetch).

    python -m elastic_match.tag [--run-id ID] [--source S] [--db PATH]

Works on posts at stage `deduped` and moves them to `tagged`. Writes `post_tags` rows:

    seniority   intern | junior | mid | senior | staff | principal | lead | manager | director | unknown
                from title words, which are common to most fields (domain-agnostic)
    years_min   smallest "N years" asked in an experience context in the description (noisy; confidence 0.6)
    role        each enabled profile intent the title matches
    scope       the profile's location scope for the post

Role and scope come from the post's own profile, so the code knows no job type or place.
Rules only; an LLM pass for posts the rules can't read is a later fallback (spec 5.1).
Prints counts only.
"""
from __future__ import annotations

import argparse
import json
import re
import sys

from elastic_match import db
from elastic_match.search_map import load

# Order matters: the first rule that matches sets the tag ("Senior Manager" -> manager).
_SENIORITY = [
    ("intern", re.compile(r"\b(intern|internship|co-?op|apprentice|student)\b", re.I)),
    ("director", re.compile(r"\b(director|vp|vice president|head of|chief)\b", re.I)),
    ("manager", re.compile(r"\b(manager|mgr)\b", re.I)),
    ("principal", re.compile(r"\b(principal|distinguished)\b", re.I)),
    ("staff", re.compile(r"\bstaff\b", re.I)),
    ("lead", re.compile(r"\b(lead|leader)\b", re.I)),
    ("senior", re.compile(r"\b(senior|sr\.?)(?!\w)|(?-i:\b(III|IV|V)\b)|\blevel (3|4|5)\b", re.I)),
    ("mid", re.compile(r"\b(intermediate|mid|mid-level)\b|(?-i:\bII\b)|\blevel 2\b", re.I)),
    ("junior", re.compile(r"\b(junior|jr\.?|entry|new grad|graduate|associate)(?!\w)|(?-i:\bI\b)|\blevel 1\b", re.I)),
]

_YEARS = re.compile(r"(?:(?:minimum|at least)\s+(?:of\s+)?)?(\d{1,2})\s*\+?\s*(?:(?:-|–|to)\s*(\d{1,2})\s*\+?\s*)?years?",
                    re.I)
_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "ten": 10}
_WORD_YEARS = re.compile(r"\b(" + "|".join(_WORDS) + r")\s*\+?\s*(?:\(\d+\)\s*)?years?", re.I)
_EXP_CTX = re.compile(r"experience|professional|industry|working|building|developing|engineering", re.I)


def seniority(title: str | None) -> str:
    for tag, pat in _SENIORITY:
        if pat.search(title or ""):
            return tag
    return "unknown"


def years_min(text: str | None) -> int | None:
    """Smallest 'N years' figure that appears in an experience context (1-15)."""
    if not text:
        return None
    found = []
    for m in _YEARS.finditer(text):
        if _EXP_CTX.search(text[m.end(): m.end() + 60]) and 1 <= int(m.group(1)) <= 15:
            found.append(int(m.group(1)))
    for m in _WORD_YEARS.finditer(text):
        if _EXP_CTX.search(text[m.end(): m.end() + 60]):
            found.append(_WORDS[m.group(1).lower()])
    return min(found) if found else None


def tags_for(row, profile) -> list[tuple[str, str, str, float]]:
    """(kind, value, method, confidence) for one post. Pure."""
    s = seniority(row["title"])
    out = [("seniority", s, "rule", 0.9 if s != "unknown" else 0.3)]
    y = years_min(row["description_text"])
    if y is not None:
        out.append(("years_min", str(y), "rule", 0.6))
    out += [("role", i, "rule", 0.9) for i in profile.match_title(row["title"] or "")]
    out.append(("scope", profile.location_scope(row["location_raw"] or ""), "rule", 0.9))
    return out


def tag(conn, run_id: str | None = None, source: str | None = None) -> dict:
    rows = conn.execute("SELECT * FROM posts WHERE stage = 'deduped' AND (? IS NULL OR run_id = ?) "
                        "AND (? IS NULL OR source = ?)", (run_id, run_id, source, source)).fetchall()
    counts: dict[str, int] = {}
    t = db.now()
    for r in rows:
        p = load(r["profile"])
        tags = tags_for(r, p)
        conn.execute("DELETE FROM post_tags WHERE post_id = ? AND method = 'rule'", (r["id"],))
        conn.executemany("INSERT OR REPLACE INTO post_tags (post_id, kind, value, method, confidence) VALUES (?,?,?,?,?)",
                         [(r["id"], *x) for x in tags])
        conn.execute("UPDATE posts SET stage = 'tagged', updated_at = ? WHERE id = ?", (t, r["id"]))
        s = next(v for k, v, _, _ in tags if k == "seniority")
        counts[s] = counts.get(s, 0) + 1
    if rows:
        db.record_stage(conn, run_id=run_id, source=source, stage="tag", n_in=len(rows), n_out=len(rows),
                        notes=json.dumps({"seniority": counts}))
    conn.commit()
    return {"stage": "tag", "run_id": run_id, "source": source, "tagged": len(rows), "seniority": counts}


def get_tags(conn, post_id: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for k, v in conn.execute("SELECT kind, value FROM post_tags WHERE post_id = ? ORDER BY kind, value", (post_id,)):
        out.setdefault(k, []).append(v)
    return out


def main(argv=None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="python -m elastic_match.tag")
    ap.add_argument("--run-id")
    ap.add_argument("--source")
    ap.add_argument("--db")
    a = ap.parse_args(argv)
    print(json.dumps(tag(db.connect(a.db), a.run_id, a.source)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
