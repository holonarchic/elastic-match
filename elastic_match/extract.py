"""Posting extraction: the hand-off to and from `posting-extractor` subagents (decision 13, ELM-18).

    python -m elastic_match.extract pull [--source S] [--run-id ID] [--shard i/n] [--limit 20]
    python -m elastic_match.extract save [--source S] [--run-id ID] [--model M] < fields.json

Fetchers queue a post they couldn't parse with `db.save_raw_page`: its trimmed page text goes to
`raw_pages` and the post waits at stage `needs_extraction`. `pull` hands a batch of those to a
posting-extractor; `save` takes the fields it read back, checks them, and returns each post to
`fetched` so it joins normalize -> dedupe like any other post. This module never calls a model; elastic_match.score does.

Shards (post id mod n) are disjoint, so parallel extractors never share a post. Saved posts leave
the queue, so an extractor pulls again from the top of its shard after each save.

`save` input: a JSON array, one object per post:

    {"post_id": "...", "company": ..., "title": ..., "location_raw": ..., "workplace": "onsite|hybrid|remote|unknown",
     "remote_scope_text": ..., "comp_min": ..., "comp_max": ..., "currency": ..., "comp_period": ...,
     "posted_at": ..., "closing_at": ..., "years_min": ..., "apply_url": ..., "requirements": [...],
     "description_text": ...}
    {"post_id": "...", "not_a_job": true}        # the page isn't a single job posting

Checks (truthfulness, decision 13: what the text doesn't state stays null):
  - the title must appear in the page text, or the post fails;
  - every number (comp_min, comp_max, years_min) must appear in the page text, or that field is
    dropped and counted under `rejected_fields`;
  - fields the fetcher already stored are kept; extraction only fills the gaps.
A post that fails twice, or is `not_a_job`, goes to `dropped` with the reason in
`extra.extract_error`. A post that passes gets the profile's include rule (decision 8), as it
would have at fetch time: a miss on role or location also goes to `dropped`.
"""
from __future__ import annotations

import argparse
import json
import re
import sys

from elastic_match import db
from elastic_match.search_map import load
from elastic_match.sources._board_api import location_string

TEXT_LIMIT = 12000          # chars of page text handed to the extractor per post
MAX_ATTEMPTS = 2
STRING_FIELDS = ("company", "title", "location_raw", "apply_url", "description_text", "posted_at", "currency",
                 "comp_period")
EXTRA_FIELDS = ("remote_scope_text", "closing_at", "years_min", "requirements")
WORKPLACES = ("onsite", "hybrid", "remote")
PERIODS = ("year", "month", "week", "day", "hour")


def _shard(s: str | None) -> tuple[int, int]:
    i, n = (int(x) for x in (s or "0/1").split("/"))
    if not 0 <= i < n:
        raise ValueError(f"bad shard {s}")
    return i, n


def _extra(v) -> dict:
    try:
        out = json.loads(v) if v else {}
        return out if isinstance(out, dict) else {}
    except ValueError:
        return {}


# --- pull ------------------------------------------------------------------------------------

def pull(conn, source: str | None = None, run_id: str | None = None, limit: int = 20, shard: str | None = None,
         offset: int = 0) -> dict:
    """A batch for posting-extractor: id, url, what the fetcher already knows, and the trimmed page text.
    A post with no stored text (a browser-only source) comes with `text: null` and `needs_browser: true`."""
    i, n = _shard(shard)
    rows = conn.execute(
        "SELECT p.*, r.url AS raw_url, r.trimmed_text FROM posts p LEFT JOIN raw_pages r ON r.post_id = p.id "
        "WHERE p.stage = 'needs_extraction' AND (r.post_id IS NULL OR r.extracted_at IS NULL) "
        "AND (? IS NULL OR p.source = ?) AND (? IS NULL OR p.run_id = ?) ORDER BY p.id",
        (source, source, run_id, run_id)).fetchall()
    rows = [r for r in rows if int(r["id"], 16) % n == i][offset:offset + limit]
    posts = []
    for r in rows:
        known = {k: r[k] for k in ("company", "title", "location_raw", "workplace") if r[k]}
        text = r["trimmed_text"]
        posts.append({"post_id": r["id"], "source": r["source"], "url": r["raw_url"] or r["url"] or r["apply_url"],
                      "known": known, "text": text[:TEXT_LIMIT] if text else None,
                      **({"needs_browser": True} if not text else {})})
    left = sum(1 for r in conn.execute("SELECT id FROM posts WHERE stage = 'needs_extraction' AND (? IS NULL OR source = ?)",
                                       (source, source)) if int(r[0], 16) % n == i)
    return {"status": "ok", "shard": f"{i}/{n}", "posts": posts, "left_in_shard": left}


# --- checks ----------------------------------------------------------------------------------

_SEP = re.compile(r"(?<=\d)[,\s  '](?=\d{3}(?!\d))")


def _norm(s: str) -> str:
    return " ".join(re.sub(r"[^\w]+", " ", s.lower()).split())


def text_has(text: str, phrase: str) -> bool:
    """The phrase appears in the text, ignoring case, punctuation and spacing."""
    p = _norm(phrase)
    return bool(p) and f" {p} " in f" {_norm(text)} "


def number_in_text(text: str, v: float) -> bool:
    """v is written in the text: 120000 matches "120,000", "120 000", "120000" or "120k"; 45.5 matches "45.50"."""
    t = _SEP.sub("", text)
    nums = {float(m.group(1)) * (1000 if m.group(2) else 1)
            for m in re.finditer(r"(?<![\d.])(\d+(?:\.\d+)?)\s*([kK](?![a-zA-Z]))?", t)}
    return any(abs(x - v) < 0.005 for x in nums)


def _num(v):
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(str(v).replace(",", ""))
    except ValueError:
        return None
    return f if f >= 0 else None


def check(item: dict, text: str | None) -> tuple[dict, dict, list[str], str | None]:
    """One extractor item -> (post columns, extra fields, rejected field names, error or None). Pure."""
    cols: dict = {}
    extra: dict = {}
    rejected: list[str] = []
    for k in STRING_FIELDS:
        v = item.get(k)
        if isinstance(v, str) and v.strip():
            cols[k] = v.strip()
    if "comp_period" in cols:
        p = cols["comp_period"].lower()
        if p not in PERIODS:
            rejected.append("comp_period")
            del cols["comp_period"]
        else:
            cols["comp_period"] = p
    wp = str(item.get("workplace") or "").lower()
    if wp in WORKPLACES:
        cols["workplace"] = wp
    for k in ("comp_min", "comp_max"):
        v = _num(item.get(k))
        if v is None:
            if item.get(k) not in (None, ""):
                rejected.append(k)
        elif text is not None and not number_in_text(text, v):
            rejected.append(k)
        else:
            cols[k] = v
    if not ("comp_min" in cols or "comp_max" in cols):
        cols.pop("currency", None)
        cols.pop("comp_period", None)
    y = _num(item.get("years_min"))
    if y is not None and y == int(y) and y <= 40 and (text is None or number_in_text(text, y)):
        extra["years_min"] = int(y)
    elif item.get("years_min") not in (None, ""):
        rejected.append("years_min")
    for k in ("remote_scope_text", "closing_at"):
        v = item.get(k)
        if isinstance(v, str) and v.strip():
            extra[k] = v.strip()
    reqs = item.get("requirements")
    if isinstance(reqs, list):
        reqs = [str(x).strip()[:200] for x in reqs if str(x).strip()][:10]
        if reqs:
            extra["requirements"] = reqs
    if not cols.get("title"):
        return cols, extra, rejected, "no_title"
    if text is not None and not text_has(text, cols["title"]):
        return cols, extra, rejected, "title_not_in_text"
    return cols, extra, rejected, None


# --- save ------------------------------------------------------------------------------------

def _drop(conn, pid: str, extra: dict, reason: str) -> None:
    extra["extract_error"] = reason
    conn.execute("UPDATE posts SET stage = 'dropped', extra = ?, updated_at = ? WHERE id = ?",
                 (json.dumps(extra, ensure_ascii=False), db.now(), pid))
    conn.execute("UPDATE raw_pages SET extracted_at = ? WHERE post_id = ?", (db.now(), pid))


def save(conn, items: list, source: str | None = None, run_id: str | None = None, model: str | None = None) -> dict:
    c = {"saved": 0, "kept": 0, "dropped": 0, "failed": 0, "not_a_job": 0, "rejected_fields": 0}
    failed_ids: list = []
    profiles: dict = {}
    for item in items if isinstance(items, list) else []:
        pid = item.get("post_id") if isinstance(item, dict) else None
        row = conn.execute("SELECT p.*, r.trimmed_text FROM posts p LEFT JOIN raw_pages r ON r.post_id = p.id "
                           "WHERE p.id = ?", (pid,)).fetchone() if isinstance(pid, str) else None
        if row is None or row["stage"] != "needs_extraction" or (source and row["source"] != source):
            c["failed"] += 1
            failed_ids.append(pid)
            continue
        extra = _extra(row["extra"])
        if item.get("not_a_job"):
            _drop(conn, pid, extra, "not_a_job")
            c["not_a_job"] += 1
            continue
        text = row["trimmed_text"]
        cols, more, rejected, err = check(item, text)
        c["rejected_fields"] += len(rejected)
        if err:
            extra["extract_attempts"] = extra.get("extract_attempts", 0) + 1
            if extra["extract_attempts"] >= MAX_ATTEMPTS:
                _drop(conn, pid, extra, err)
                c["dropped"] += 1
            else:
                conn.execute("UPDATE posts SET extra = ?, updated_at = ? WHERE id = ?",
                             (json.dumps(extra, ensure_ascii=False), db.now(), pid))
            c["failed"] += 1
            failed_ids.append(pid)
            continue
        cols = {k: v for k, v in cols.items() if row[k] in (None, "")}      # fetched values win; fill the gaps
        extra |= more | {"extracted_by": model or "unknown"}
        extra.pop("extract_attempts", None)
        title = row["title"] or cols.get("title")
        loc_raw = row["location_raw"] or cols.get("location_raw") or ""
        remote = (row["workplace"] or cols.get("workplace") or "").lower() == "remote"
        loc = location_string([loc_raw, extra.get("remote_scope_text", "") if remote else ""], remote)
        name = row["profile"]
        if name not in profiles:
            try:
                profiles[name] = load(name) if name else None
            except FileNotFoundError:
                profiles[name] = None
        prof = profiles[name]
        stage = "fetched"
        if prof is not None:
            m = prof.include(title, loc)
            if not m.keep:
                extra["extract_error"] = f"include:{m.reason}"
                stage = "dropped"
            else:
                cols["scope"], cols["intents"] = m.scope, json.dumps(list(m.intents))
        if loc and not row["location_raw"]:
            cols["location_raw"] = loc
        cols["extra"] = json.dumps(extra, ensure_ascii=False)
        if cols.get("description_text") and not row["content_hash"]:
            cols["content_hash"] = db.content_hash(cols["description_text"])
        conn.execute(f"UPDATE posts SET {', '.join(f'{k} = ?' for k in cols)}, stage = ?, updated_at = ? WHERE id = ?",
                     (*cols.values(), stage, db.now(), pid))
        conn.execute("UPDATE raw_pages SET extracted_at = ? WHERE post_id = ?", (db.now(), pid))
        c["saved"] += 1
        c["kept" if stage == "fetched" else "dropped"] += 1
    n_in = len(items) if isinstance(items, list) else 0
    db.record_stage(conn, run_id=run_id, source=source, stage="extract", n_in=n_in, n_out=c["kept"],
                    n_failed=c["failed"], notes=json.dumps({"model": model, **c}))
    conn.commit()
    return {"status": "ok", **c, "failed_ids": failed_ids}


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stdin):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="python -m elastic_match.extract")
    ap.add_argument("cmd", choices=["pull", "save"])
    ap.add_argument("--source")
    ap.add_argument("--run-id")
    ap.add_argument("--shard")
    ap.add_argument("--limit", type=int, default=20)
    ap.add_argument("--offset", type=int, default=0, help="skip this many posts in the shard (prefer --shard)")
    ap.add_argument("--model")
    ap.add_argument("--db")
    ap.add_argument("--input", help="read the JSON from this file instead of stdin")
    a = ap.parse_args(argv)
    db.use_input(a.input)
    conn = db.connect(a.db)
    if a.cmd == "pull":
        print(json.dumps(pull(conn, a.source, a.run_id, a.limit, a.shard, a.offset), ensure_ascii=False, indent=1))
        return 0
    try:
        items = json.loads(sys.stdin.read() or "[]")
    except ValueError as e:
        print(json.dumps({"status": "error", "notes": f"stdin is not JSON: {e}"}))
        return 2
    print(json.dumps(save(conn, items, a.source, a.run_id, a.model)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
