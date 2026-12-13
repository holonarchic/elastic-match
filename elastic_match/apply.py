"""Application tracking (spec 5.2, decision 23; status steps ported from careerindex).

    python -m elastic_match.apply queue --post ID [--resume VARIANT] [--hypothesis H --arm A] [--channel C] [--note N]
    python -m elastic_match.apply list [--status queued] [--limit 50]
    python -m elastic_match.apply submitted --app N [--at ISO]     # the owner submitted it (code never submits)
    python -m elastic_match.apply withdraw --app N | failed --app N [--note N]
    python -m elastic_match.apply outcome --app N --stage STAGE [--at ISO] [--note N] [--source email|manual]
    python -m elastic_match.apply silence [--days N]               # mark submitted apps with no reply as silence

Queueing needs the owner's approval (non-negotiable) and writes the `applications` row before
anything goes out, so the experiment record exists even if the submission fails. Outcomes are
append-only events. Every application has a funnel state derived from its events, matching
careerindex's lifecycle:

    queued (careerindex: favorited) -> submitted (applied) -> interviewing (callback/screen/interview)
    -> offer | rejected | ghosted (silence), plus withdrawn / failed.

first_response_at is set once, on the first reply (rejected, callback, screen, interview, offer);
`viewed` and `silence` aren't replies. Prints compact JSON; no post text.
"""
from __future__ import annotations

import argparse
import json
import sys

from elastic_match import db

OUTCOME_STAGES = ("viewed", "rejected", "callback", "screen", "interview", "offer", "silence")
REPLIES = ("rejected", "callback", "screen", "interview", "offer")
_STATE = {"callback": "interviewing", "screen": "interviewing", "interview": "interviewing",
          "offer": "offer", "rejected": "rejected", "silence": "ghosted"}
DEFAULT_SILENCE_DAYS = 30


def _app(conn, app_id: int):
    return conn.execute("SELECT * FROM applications WHERE id = ?", (app_id,)).fetchone()


def state(conn, app) -> str:
    """Funnel state from the application row and its outcome events (latest reply wins over silence)."""
    if app["status"] in ("queued", "withdrawn", "failed"):
        return app["status"]
    events = [r["stage"] for r in conn.execute("SELECT stage FROM outcomes WHERE application_id = ? ORDER BY at, id",
                                               (app["id"],))]
    replies = [e for e in events if e in REPLIES]
    if replies:
        last = replies[-1]
        # a later rejection ends an interview loop; an offer outranks everything
        return "offer" if "offer" in replies else _STATE[last]
    return "ghosted" if "silence" in events else "submitted"


def queue(conn, post_id: str, *, resume: str | None = None, hypothesis: str | None = None, arm: str | None = None,
          channel: str | None = None, note: str | None = None) -> dict:
    p = conn.execute("SELECT id, source, ats, stage FROM posts WHERE id = ?", (post_id,)).fetchone()
    if p is None:
        return {"status": "not_found", "post_id": post_id}
    have = conn.execute("SELECT id FROM applications WHERE post_id = ?", (post_id,)).fetchone()
    if have:
        return {"status": "exists", "app_id": have["id"]}
    if resume:
        v = conn.execute("SELECT post_id FROM variants WHERE id = ? AND kind = 'resume'", (resume,)).fetchone()
        if v is None:
            return {"status": "bad_variant", "variant_id": resume}
        if v["post_id"] not in (None, post_id):
            return {"status": "bad_variant", "variant_id": resume, "notes": "tailored for another post"}
    if hypothesis and not conn.execute("SELECT 1 FROM hypotheses WHERE id = ?", (hypothesis,)).fetchone():
        return {"status": "bad_hypothesis", "hypothesis_id": hypothesis}
    if bool(hypothesis) != bool(arm):
        return {"status": "bad_arm", "notes": "hypothesis and arm go together"}
    t = db.now()
    cur = conn.execute("INSERT INTO applications (post_id, resume_variant_id, hypothesis_id, arm, channel, status, "
                       "queued_at, note) VALUES (?,?,?,?,?,'queued',?,?)",
                       (post_id, resume, hypothesis, arm, channel or p["ats"] or p["source"], t, note))
    conn.execute("UPDATE posts SET stage = 'queued', updated_at = ? WHERE id = ?", (t, post_id))
    conn.commit()
    return {"status": "ok", "app_id": cur.lastrowid, "post_id": post_id}


def set_resume(conn, app_id: int, variant_id: str) -> dict:
    a = _app(conn, app_id)
    if a is None:
        return {"status": "not_found", "app_id": app_id}
    if a["status"] != "queued":
        return {"status": "bad_state", "state": a["status"], "notes": "the resume is fixed once submitted"}
    v = conn.execute("SELECT post_id FROM variants WHERE id = ? AND kind = 'resume'", (variant_id,)).fetchone()
    if v is None or v["post_id"] not in (None, a["post_id"]):
        return {"status": "bad_variant", "variant_id": variant_id}
    conn.execute("UPDATE applications SET resume_variant_id = ? WHERE id = ?", (variant_id, app_id))
    conn.commit()
    return {"status": "ok", "app_id": app_id, "variant_id": variant_id}


def _set_status(conn, app_id: int, new: str, allowed: tuple, at: str | None = None, note: str | None = None) -> dict:
    a = _app(conn, app_id)
    if a is None:
        return {"status": "not_found", "app_id": app_id}
    if a["status"] not in allowed:
        return {"status": "bad_state", "app_id": app_id, "state": a["status"]}
    extra = ", submitted_at = ?" if new == "submitted" else ""
    args = [new, *([at or db.now()] if new == "submitted" else []),
            (f"{a['note']}; {note}" if a["note"] else note) if note else a["note"], app_id]
    conn.execute(f"UPDATE applications SET status = ?{extra}, note = ? WHERE id = ?", args)
    conn.commit()
    return {"status": "ok", "app_id": app_id, "state": new}


def submitted(conn, app_id: int, at: str | None = None) -> dict:
    return _set_status(conn, app_id, "submitted", ("queued", "failed"), at)


def withdraw(conn, app_id: int, note: str | None = None) -> dict:
    return _set_status(conn, app_id, "withdrawn", ("queued", "submitted", "failed"), note=note)


def failed(conn, app_id: int, note: str | None = None) -> dict:
    return _set_status(conn, app_id, "failed", ("queued",), note=note)


def outcome(conn, app_id: int, stage: str, *, at: str | None = None, note: str | None = None,
            source: str = "manual") -> dict:
    if stage not in OUTCOME_STAGES:
        return {"status": "bad_stage", "stage": stage, "allowed": list(OUTCOME_STAGES)}
    a = _app(conn, app_id)
    if a is None:
        return {"status": "not_found", "app_id": app_id}
    if a["status"] != "submitted":
        return {"status": "bad_state", "app_id": app_id, "state": a["status"], "notes": "mark it submitted first"}
    at = at or db.now()
    conn.execute("INSERT INTO outcomes (application_id, stage, at, source, note) VALUES (?,?,?,?,?)",
                 (app_id, stage, at, source, note))
    if stage in REPLIES and not a["first_response_at"]:
        conn.execute("UPDATE applications SET first_response_at = ? WHERE id = ?", (at, app_id))
    conn.commit()
    return {"status": "ok", "app_id": app_id, "state": state(conn, _app(conn, app_id))}


def silence(conn, days: int | None = None) -> dict:
    """Submitted applications with no reply and no silence mark after `days` get a silence event (spec Q7)."""
    days = days or db.settings().get("apply", {}).get("silence_days", DEFAULT_SILENCE_DAYS)
    rows = conn.execute(
        "SELECT a.id FROM applications a WHERE a.status = 'submitted' AND a.first_response_at IS NULL "
        "AND julianday('now') - julianday(a.submitted_at) > ? "
        "AND NOT EXISTS (SELECT 1 FROM outcomes o WHERE o.application_id = a.id AND o.stage = 'silence')",
        (days,)).fetchall()
    t = db.now()
    conn.executemany("INSERT INTO outcomes (application_id, stage, at, source, note) VALUES (?, 'silence', ?, 'auto', ?)",
                     [(r["id"], t, f"no reply after {days} days") for r in rows])
    conn.commit()
    return {"status": "ok", "days": days, "marked": len(rows)}


def listing(conn, status: str | None = None, limit: int = 50) -> list[dict]:
    """The queue view: IDs, one-line summaries, links and files. No post text."""
    rows = conn.execute(
        "SELECT a.*, p.title, p.company, p.url, p.apply_url, v.pdf_path FROM applications a "
        "JOIN posts p ON p.id = a.post_id LEFT JOIN variants v ON v.id = a.resume_variant_id "
        "WHERE (? IS NULL OR a.status = ?) ORDER BY a.queued_at DESC LIMIT ?", (status, status, limit)).fetchall()
    out = []
    for r in rows:
        item = {"app_id": r["id"], "post_id": r["post_id"], "state": state(conn, r),
                "summary": f"{r['title']} @ {r['company']}", "apply": r["apply_url"] or r["url"],
                "resume": r["pdf_path"], "queued_at": r["queued_at"][:10]}
        if r["submitted_at"]:
            item["submitted_at"] = r["submitted_at"][:10]
        if r["arm"]:
            item["arm"] = f"{r['hypothesis_id']}:{r['arm']}"
        out.append(item)
    return out


def main(argv=None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="python -m elastic_match.apply")
    ap.add_argument("cmd", choices=["queue", "list", "resume", "submitted", "withdraw", "failed", "outcome", "silence"])
    ap.add_argument("--post")
    ap.add_argument("--app", type=int)
    ap.add_argument("--resume", dest="variant")
    ap.add_argument("--hypothesis")
    ap.add_argument("--arm")
    ap.add_argument("--channel")
    ap.add_argument("--stage")
    ap.add_argument("--status")
    ap.add_argument("--at")
    ap.add_argument("--note")
    ap.add_argument("--source", default="manual")
    ap.add_argument("--days", type=int)
    ap.add_argument("--limit", type=int, default=50)
    ap.add_argument("--db")
    a = ap.parse_args(argv)
    conn = db.connect(a.db)
    if a.cmd == "queue":
        out = queue(conn, a.post, resume=a.variant, hypothesis=a.hypothesis, arm=a.arm, channel=a.channel, note=a.note)
    elif a.cmd == "list":
        print(json.dumps(listing(conn, a.status, a.limit), ensure_ascii=False, indent=1))
        return 0
    elif a.cmd == "resume":
        out = set_resume(conn, a.app, a.variant)
    elif a.cmd == "submitted":
        out = submitted(conn, a.app, a.at)
    elif a.cmd == "withdraw":
        out = withdraw(conn, a.app, a.note)
    elif a.cmd == "failed":
        out = failed(conn, a.app, a.note)
    elif a.cmd == "outcome":
        out = outcome(conn, a.app, a.stage, at=a.at, note=a.note, source=a.source)
    else:
        out = silence(conn, a.days)
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out.get("status") == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
