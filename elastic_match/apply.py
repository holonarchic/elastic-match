"""Application tracking (spec 5.2, decision 23; status steps ported from careerindex).

    python -m elastic_match.apply queue --post ID [--resume VARIANT] [--hypothesis H --arm A] [--channel C] [--note N]
    python -m elastic_match.apply autoqueue [--profile P]          # queue the best matches ([autoapply] autoqueue)
    python -m elastic_match.apply list [--status queued] [--limit 50]
    python -m elastic_match.apply submitted --app N [--at ISO] [--evidence PATH]   # the owner submitted it
    python -m elastic_match.apply unpark --app N                   # back in line, e.g. once its answer is in the bank
    python -m elastic_match.apply reopen --app N --not-sent        # owner only: the page said it wasn't sent, so send it again
    python -m elastic_match.apply withdraw --app N | failed --app N [--note N]
    python -m elastic_match.apply outcome --app N --stage STAGE [--at ISO] [--note N] [--source email|manual]
    python -m elastic_match.apply silence [--days N]               # mark submitted apps with no reply as silence

Queueing needs the owner's approval (a pick, or the [autoapply] switches) and writes the `applications`
row before anything goes out, so the experiment record exists even if the submission fails. Outcomes
are append-only events. Every application has a funnel state derived from its events, matching
careerindex's lifecycle:

    queued (careerindex: favorited) -> submitted (applied) -> interviewing (callback/screen/interview)
    -> offer | rejected | ghosted (silence), plus withdrawn / failed.

first_response_at is set once, on the first reply (rejected, callback, screen, interview, offer);
`viewed` and `silence` aren't replies. Prints compact JSON; no post text.

One queue, two origins (docs/autoapply-plan.md): `manual` is the owner's pick, `match` was auto-queued by
its LLM score. The place in line needs no column of its own (`_LINE`):
    1. promoted picks: `manual` with a match_score, i.e. auto-queued first and then picked by the owner
    2. other manual picks
    3. `match`, highest match_score first
Within 1 and 2 the oldest pick goes first; queued_at is when the owner picked it, so promoting resets it.

Statuses before a reply can come in:

    queued -> ready -> submitting -> submitted | unconfirmed
    queued, ready -> parked (with a reason) -> queued; queued, ready, parked -> closed (posting gone)

`submitting` is set before the click and only one caller can set it. From there, and from `unconfirmed`,
nothing leads back into the line by itself: `submitted`, `failed` or `withdraw` resolves it, or the owner
reopens one that the page said wasn't sent.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime

from elastic_match import db, rank

OUTCOME_STAGES = ("viewed", "rejected", "callback", "screen", "interview", "offer", "silence")
REPLIES = ("rejected", "callback", "screen", "interview", "offer")
_STATE = {"callback": "interviewing", "screen": "interviewing", "interview": "interviewing",
          "offer": "offer", "rejected": "rejected", "silence": "ghosted"}
DEFAULT_SILENCE_DAYS = 30

IN_LINE = ("queued", "ready")                    # what next_application may return
UNSENT = (*IN_LINE, "parked")                    # nothing has gone out and it can still be changed
IN_DOUBT = ("submitting", "unconfirmed")         # may have gone out: never retried automatically
PARKED_REASONS = ("missing_answer", "bot_check", "no_resume", "fill_failed")
AUTOAPPLY = {"enabled": False, "channels": [], "autoqueue": False, "min_score": 70, "daily_limit": 10,
             "per_employer": 2}                  # used for keys missing from [autoapply]
LOCAL_TZ = None                                  # None = the computer's time zone; the daily limit's day
_LINE = ("a.origin = 'manual' DESC, CASE WHEN a.origin = 'manual' THEN a.match_score IS NULL END, "
         "CASE WHEN a.origin = 'match' THEN a.match_score END DESC, a.queued_at, a.id")
_ADD_NOTE = "note = CASE WHEN ? IS NULL THEN note ELSE COALESCE(NULLIF(note, '') || '; ', '') || ? END"


def autoapply_settings() -> dict:
    return {**AUTOAPPLY, **db.settings().get("autoapply", {})}


def _marks(values) -> str:
    return ",".join("?" * len(values))


def _app(conn, app_id: int):
    return conn.execute("SELECT * FROM applications WHERE id = ?", (app_id,)).fetchone()


def state(conn, app) -> str:
    """Funnel state from the application row and its outcome events (latest reply wins over silence)."""
    if app["status"] != "submitted":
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
    """The owner's pick. Picking an auto-queued post that hasn't gone out yet promotes it: it becomes a manual
    pick at the front of the line, and any option given here replaces its own. A parked one stays parked
    (`state` in the result says so) and takes its place once unparked."""
    p = conn.execute("SELECT id, source, ats, stage FROM posts WHERE id = ?", (post_id,)).fetchone()
    if p is None:
        return {"status": "not_found", "post_id": post_id}
    have = conn.execute("SELECT id, origin, status FROM applications WHERE post_id = ?", (post_id,)).fetchone()
    if have and not (have["origin"] == "match" and have["status"] in UNSENT):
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
    if have:
        return _promote(conn, have["id"], post_id, resume, hypothesis, arm, channel, note)
    app_id = _insert(conn, p, origin="manual", resume=resume, hypothesis=hypothesis, arm=arm, channel=channel, note=note)
    conn.commit()
    if app_id is None:      # auto-queued by another process since the check above
        return queue(conn, post_id, resume=resume, hypothesis=hypothesis, arm=arm, channel=channel, note=note)
    return {"status": "ok", "app_id": app_id, "post_id": post_id}


def _insert(conn, post, *, origin: str, match_score: float | None = None, resume=None, hypothesis=None, arm=None,
            channel=None, note=None) -> int | None:
    """Write the application and move its post to `queued`. None if the post already has one. Doesn't commit."""
    t = db.now()
    cur = conn.execute("INSERT INTO applications (post_id, resume_variant_id, hypothesis_id, arm, channel, status, "
                       "queued_at, note, origin, match_score) VALUES (?,?,?,?,?,'queued',?,?,?,?) "
                       "ON CONFLICT (post_id) DO NOTHING",
                       (post["id"], resume, hypothesis, arm, channel or post["ats"] or post["source"], t, note,
                        origin, match_score))
    if not cur.rowcount:
        return None
    conn.execute("UPDATE posts SET stage = 'queued', updated_at = ? WHERE id = ?", (t, post["id"]))
    return cur.lastrowid


def _promote(conn, app_id: int, post_id: str, resume, hypothesis, arm, channel, note) -> dict:
    """Keeps match_score, which is what marks a manual pick as promoted (`_LINE`)."""
    cur = conn.execute(
        "UPDATE applications SET origin = 'manual', queued_at = ?, hypothesis_id = COALESCE(?, hypothesis_id), "
        "arm = COALESCE(?, arm), channel = COALESCE(?, channel), resume_variant_id = COALESCE(?, resume_variant_id), "
        f"status = CASE WHEN status = 'ready' AND ? IS NOT NULL THEN 'queued' ELSE status END, {_ADD_NOTE} "
        f"WHERE id = ? AND origin = 'match' AND status IN ({_marks(UNSENT)})",
        (db.now(), hypothesis, arm, channel, resume, resume, note or None, note, app_id, *UNSENT))
    conn.commit()
    if not cur.rowcount:    # sent, or promoted by another process, since the check
        return {"status": "exists", "app_id": app_id}
    return {"status": "ok", "app_id": app_id, "post_id": post_id, "promoted": True, "state": _app(conn, app_id)["status"]}


# --- the line --------------------------------------------------------------------------------

def _local_day(ts: str) -> date:
    return datetime.fromisoformat(ts).astimezone(LOCAL_TZ).date()


def _sent_today(conn) -> int:
    """Submissions made today in local time. One in doubt counts, since it may have gone out."""
    today = _local_day(db.now())
    rows = conn.execute("SELECT COALESCE(submitted_at, attempted_at) at FROM applications "
                        "WHERE status IN ('submitted', 'submitting', 'unconfirmed')").fetchall()
    return sum(r["at"] is not None and _local_day(r["at"]) == today for r in rows)


def _employer(company: str | None) -> str:
    return " ".join((company or "").split()).casefold()


def room_today(conn) -> bool:
    """Whether the daily limit still allows a submission."""
    return _sent_today(conn) < autoapply_settings()["daily_limit"]


def autoqueue(conn, profile: str | None = None) -> dict:
    """Queue the best-scored posts, up to what is left of the daily limit. Only LLM scores for the current
    brand count. Returns counts and IDs.

    Room = daily_limit - sent today - in line (queued or ready, either origin, in a channel that is on; a
    post in a channel that is off waits for the owner and never uses the run's limit, and a parked one
    isn't in line). An employer's open applications are its `match` ones that are unsent, in doubt, or
    submitted with neither a reply nor a `silence` mark, so an employer that never answers frees up after
    silence_days. Posts with no company share one allowance."""
    cfg = autoapply_settings()
    if not cfg["autoqueue"]:
        return {"status": "off"}
    version = rank.brand_version()
    if version is None:
        return {"status": "no_brand"}
    channels = cfg["channels"]
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")     # two runs at once must not both fill the same room
    try:
        in_line = conn.execute(f"SELECT COUNT(*) FROM applications WHERE status IN ({_marks(IN_LINE)}) "
                               f"AND channel IN ({_marks(channels)})", (*IN_LINE, *channels)).fetchone()[0]
        room = max(0, cfg["daily_limit"] - _sent_today(conn) - in_line)
        still_open = (*UNSENT, *IN_DOUBT)
        per: dict[str, int] = {}
        for r in conn.execute("SELECT p.company FROM applications a JOIN posts p ON p.id = a.post_id "
                              f"WHERE a.origin = 'match' AND (a.status IN ({_marks(still_open)}) "
                              "OR (a.status = 'submitted' AND a.first_response_at IS NULL AND NOT EXISTS "
                              "(SELECT 1 FROM outcomes o WHERE o.application_id = a.id AND o.stage = 'silence')))", still_open):
            per[_employer(r["company"])] = per.get(_employer(r["company"]), 0) + 1
        rows = conn.execute(
            "SELECT p.id, p.source, p.ats, p.company, f.score FROM posts p JOIN fit_scores f ON f.post_id = p.id "
            "AND f.profile = COALESCE(p.profile, '') AND f.brand_version = ? "
            "WHERE p.stage = 'scored' AND p.hard_pass = 1 AND f.score >= ? AND (? IS NULL OR p.profile = ?) "
            f"AND p.ats IN ({_marks(channels)}) AND NOT EXISTS (SELECT 1 FROM applications a WHERE a.post_id = p.id) "
            "ORDER BY f.score DESC, p.posted_at DESC, p.id",
            (version, cfg["min_score"], profile, profile, *channels)).fetchall()
        ids: list[int] = []
        over_employer = over_daily = 0
        for r in rows:
            who = _employer(r["company"])
            if per.get(who, 0) >= cfg["per_employer"]:
                over_employer += 1
            elif len(ids) >= room:
                over_daily += 1
            else:
                ids.append(_insert(conn, r, origin="match", match_score=r["score"]))
                per[who] = per.get(who, 0) + 1
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return {"status": "ok", "eligible": len(rows), "queued": len(ids), "over_employer_limit": over_employer,
            "over_daily_limit": over_daily, "app_ids": ids}


def line(conn, statuses: tuple = IN_LINE) -> list:
    """Applications with these statuses in the channels that are on, in line order."""
    channels = autoapply_settings()["channels"]
    return conn.execute(f"SELECT a.* FROM applications a WHERE a.status IN ({_marks(statuses)}) "
                        f"AND a.channel IN ({_marks(channels)}) ORDER BY {_LINE}", (*statuses, *channels)).fetchall()


def next_application(conn, *, ready_only: bool = False):
    """The application to process now (sqlite3.Row), or None when the line is empty, auto-apply is off or the
    daily limit is used up. Read fresh on every call, so a pick made during a run goes next. It claims
    nothing: the same row comes back until its status changes, and `submitting` is the claim. `ready_only`
    skips those whose answers aren't settled yet, so one being prepared doesn't hold up the rest."""
    cfg = autoapply_settings()
    if not cfg["enabled"] or not room_today(conn):
        return None
    return next(iter(line(conn, ("ready",) if ready_only else IN_LINE)), None)


# --- status changes --------------------------------------------------------------------------

def set_resume(conn, app_id: int, variant_id: str) -> dict:
    """Attach a resume to an application that hasn't gone out. A `ready` one goes back to `queued`: it was
    checked with the old resume, and `submitting` then refuses a form filled with that one."""
    a = _app(conn, app_id)
    if a is None:
        return {"status": "not_found", "app_id": app_id}
    v = conn.execute("SELECT post_id FROM variants WHERE id = ? AND kind = 'resume'", (variant_id,)).fetchone()
    if a["status"] in UNSENT and (v is None or v["post_id"] not in (None, a["post_id"])):
        return {"status": "bad_variant", "variant_id": variant_id}
    cur = conn.execute("UPDATE applications SET resume_variant_id = ?, status = CASE status WHEN 'ready' THEN 'queued' "
                       f"ELSE status END WHERE id = ? AND status IN ({_marks(UNSENT)})", (variant_id, app_id, *UNSENT))
    conn.commit()
    if not cur.rowcount:
        return {"status": "bad_state", "state": _app(conn, app_id)["status"], "notes": "the resume is fixed once submitted"}
    return {"status": "ok", "app_id": app_id, "variant_id": variant_id}


def _set_status(conn, app_id: int, new: str, allowed: tuple, *, note: str | None = None, reason: str | None = None,
                sets: str = "", args: tuple = ()) -> dict:
    """One conditional UPDATE, so of two callers making the same move only one gets `ok`. `sets`/`args` add
    columns. parked_reason is cleared by every move except parking."""
    cur = conn.execute(f"UPDATE applications SET status = ?, parked_reason = ?, {_ADD_NOTE}{sets} "
                       f"WHERE id = ? AND status IN ({_marks(allowed)})",
                       (new, reason, note or None, note, *args, app_id, *allowed))
    conn.commit()
    if cur.rowcount:
        return {"status": "ok", "app_id": app_id, "state": new}
    a = _app(conn, app_id)
    if a is None:
        return {"status": "not_found", "app_id": app_id}
    return {"status": "bad_state", "app_id": app_id, "state": a["status"]}


def ready(conn, app_id: int) -> dict:
    """Its resume and every answer are settled."""
    return _set_status(conn, app_id, "ready", ("queued",))


def park(conn, app_id: int, reason: str, note: str | None = None) -> dict:
    """Set aside until the owner unparks it. Refused once `submitting`: it may have gone out."""
    if reason not in PARKED_REASONS:
        return {"status": "bad_reason", "reason": reason, "allowed": list(PARKED_REASONS)}
    return _set_status(conn, app_id, "parked", IN_LINE, reason=reason, note=note)


def unpark(conn, app_id: int) -> dict:
    return _set_status(conn, app_id, "queued", ("parked",))


def reopen(conn, app_id: int, note: str | None = None) -> dict:
    """The owner's call, never the run's: the page said it wasn't sent, so it may go out again. Back to `queued`,
    where its resume can be replaced. The saved form is dropped, so it can't become `ready` on its old answers."""
    r = _set_status(conn, app_id, "queued", ("unconfirmed", "failed"), note=note or "reopened by the owner: not sent",
                    sets=", attempted_at = NULL")
    if r["status"] == "ok":
        conn.execute("DELETE FROM application_forms WHERE application_id = ?", (app_id,))
        conn.commit()
    return r


def submitting(conn, app_id: int) -> dict:
    """The guard against applying twice: call it right before the click, and click only on `ok`. Committed on
    return, so a crash after it leaves the row `submitting`, which is never picked up again."""
    return _set_status(conn, app_id, "submitting", ("ready",), sets=", attempted_at = ?", args=(db.now(),))


def submitted(conn, app_id: int, at: str | None = None, evidence: str | None = None) -> dict:
    """It went out: confirmed by the run, or marked by the owner. With no `at`, one that was in doubt is dated
    to its attempt, so confirming it days later doesn't distort the reply time or that day's limit."""
    return _set_status(conn, app_id, "submitted", (*UNSENT, *IN_DOUBT, "failed"),
                       sets=f", submitted_at = COALESCE(?, CASE WHEN status IN ({_marks(IN_DOUBT)}) THEN attempted_at END, ?), "
                            "evidence = COALESCE(?, evidence)", args=(at, *IN_DOUBT, db.now(), evidence))


def unconfirmed(conn, app_id: int, note: str | None = None) -> dict:
    """Clicked, but no confirmation appeared."""
    return _set_status(conn, app_id, "unconfirmed", ("submitting",), note=note)


def closed(conn, app_id: int) -> dict:
    """The posting is gone."""
    return _set_status(conn, app_id, "closed", UNSENT)


def withdraw(conn, app_id: int, note: str | None = None) -> dict:
    return _set_status(conn, app_id, "withdrawn", (*UNSENT, *IN_DOUBT, "submitted", "failed"), note=note)


def failed(conn, app_id: int, note: str | None = None) -> dict:
    """It didn't go out. For one in doubt this is the owner's call, or the run's only when the page itself said
    the form wasn't sent."""
    return _set_status(conn, app_id, "failed", (*UNSENT, *IN_DOUBT), note=note)


# --- after submission ------------------------------------------------------------------------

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
                "resume": r["pdf_path"], "queued_at": r["queued_at"][:10], "origin": r["origin"]}
        for k in ("match_score", "parked_reason"):
            if r[k] is not None:
                item[k] = r[k]
        if r["submitted_at"]:
            item["submitted_at"] = r["submitted_at"][:10]
        if r["arm"]:
            item["arm"] = f"{r['hypothesis_id']}:{r['arm']}"
        out.append(item)
    return out


def main(argv=None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="python -m elastic_match.apply")
    ap.add_argument("cmd", choices=["queue", "autoqueue", "list", "resume", "unpark", "reopen", "submitted", "withdraw", "failed", "outcome",
                                    "silence"])
    ap.add_argument("--post")
    ap.add_argument("--app", type=int)
    ap.add_argument("--resume", dest="variant")
    ap.add_argument("--hypothesis")
    ap.add_argument("--arm")
    ap.add_argument("--channel")
    ap.add_argument("--stage")
    ap.add_argument("--status")
    ap.add_argument("--at")
    ap.add_argument("--evidence")
    ap.add_argument("--profile")
    ap.add_argument("--note")
    ap.add_argument("--source", default="manual")
    ap.add_argument("--days", type=int)
    ap.add_argument("--limit", type=int, default=50)
    ap.add_argument("--not-sent", action="store_true", help="reopen: the page itself said it wasn't sent")
    ap.add_argument("--db")
    a = ap.parse_args(argv)
    if a.cmd == "reopen" and not a.not_sent:
        ap.error("reopen needs --not-sent: only for an application the page said wasn't sent")
    conn = db.connect(a.db)
    if a.cmd == "queue":
        out = queue(conn, a.post, resume=a.variant, hypothesis=a.hypothesis, arm=a.arm, channel=a.channel, note=a.note)
    elif a.cmd == "autoqueue":
        out = autoqueue(conn, a.profile)
    elif a.cmd == "list":
        print(json.dumps(listing(conn, a.status, a.limit), ensure_ascii=False, indent=1))
        return 0
    elif a.cmd == "resume":
        out = set_resume(conn, a.app, a.variant)
    elif a.cmd == "submitted":
        out = submitted(conn, a.app, a.at, a.evidence)
    elif a.cmd == "unpark":
        out = unpark(conn, a.app)
    elif a.cmd == "reopen":
        out = reopen(conn, a.app, a.note)
    elif a.cmd == "withdraw":
        out = withdraw(conn, a.app, a.note)
    elif a.cmd == "failed":
        out = failed(conn, a.app, a.note)
    elif a.cmd == "outcome":
        out = outcome(conn, a.app, a.stage, at=a.at, note=a.note, source=a.source)
    else:
        out = silence(conn, a.days)
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out.get("status") in ("ok", "off") else 1


if __name__ == "__main__":
    sys.exit(main())
