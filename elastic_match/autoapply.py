"""The unattended auto-apply run (docs/autoapply-plan.md): from the queue to submitted applications.

    python -m elastic_match.autoapply prepare [--app N ...]   # read forms, answer what code can; what's left for agents
    python -m elastic_match.autoapply settle --app N [N ...]  # after the agents: ready, or parked
    python -m elastic_match.autoapply run                     # fill and submit every ready application, in line order
    python -m elastic_match.autoapply retry                   # the owner's answers -> the bank; their applications back in line

Nothing here asks the owner anything. `prepare` and `settle` need a session, because agents tailor the
resume, match odd questions and write open answers; `run` is code only and can go on in the background
while a pick made meanwhile is prepared: the line is read again before every application.

`run` does nothing unless [autoapply] `enabled` is true, and only touches the listed `channels`. An
application that can't go out is parked with a reason and the run moves on. The one thing that can call
for the owner is a bot check that outlasts its retry: its tab stays open while the run continues, is
looked at between applications, and gets `owner_wait_s` at the end. Whatever happens after the click, an
application is never sent again: without a definite answer from the page it ends up `unconfirmed`.

Prints compact JSON: IDs, counts and reasons, never answers.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import traceback
from collections import Counter
from dataclasses import dataclass

from elastic_match import answers, apply, db

OWNER_WAIT_S = 300
POLL = 3.0


# --- before the browser ----------------------------------------------------------------------

def _line(conn, app_ids=None) -> list:
    """Queued applications in the channels that are on, in line order; or just the given ones."""
    rows = apply.line(conn, ("queued",))
    return [a for a in rows if not app_ids or a["id"] in app_ids]


def _settled(conn, app_id: int) -> dict:
    """Close the open questions and move the application to ready or parked."""
    r = answers.finish(conn, app_id)
    if r["status"] == "ready":
        return apply.ready(conn, app_id)
    if r["status"] == "closed":
        return apply.closed(conn, app_id)
    if r["status"] == "missing":
        no_resume = any(q.get("answer_id") == "resume" for q in r["questions"])
        return apply.park(conn, app_id, "no_resume" if no_resume else "missing_answer", note=f"{len(r['questions'])} missing")
    return r


def prepare(conn, app_ids=None, *, read=None) -> dict:
    """Read each queued application's form and settle what code can. `needs` lists what agents have to do:
    `tailor` (no resume yet: attach one, then prepare again), `matcher` and `writer` (then settle)."""
    needs: dict[str, list] = {"tailor": [], "matcher": [], "writer": []}
    states: Counter = Counter()
    problems = []
    for a in _line(conn, app_ids):
        if not a["resume_variant_id"]:
            needs["tailor"].append({"app_id": a["id"], "post_id": a["post_id"]})
            continue
        r = answers.resolve(conn, a["id"], read=read)
        if r["status"] == "ok" and any(r["left"].values()):
            for agent, n in r["left"].items():
                if n:
                    needs[agent].append(a["id"])
            continue
        if r["status"] in ("ok", "closed"):
            r = _settled(conn, a["id"])
        elif r["status"] in ("schema_changed", "unsupported"):
            problems.append({"app_id": a["id"], "status": r["status"]})
            r = apply.park(conn, a["id"], "fill_failed", note=r["status"])
        else:                       # blocked, no_brand: not this application's fault, so it stays in line
            problems.append({"app_id": a["id"], "status": r["status"]})
            continue
        states[r.get("state", r["status"])] += 1
    return {"status": "ok", **states, "needs": {k: v for k, v in needs.items() if v}, **({"problems": problems} if problems else {})}


def settle(conn, app_ids) -> dict:
    """After the agents. A question they left open is blank if optional; if required, the application is parked."""
    states: Counter = Counter()
    for a in _line(conn, app_ids):
        r = _settled(conn, a["id"])
        states[r.get("state", r["status"])] += 1
    return {"status": "ok", **states}


def retry(conn) -> dict:
    """Take in what the owner filled in, and put the applications that asked back in line."""
    r = answers.import_answers()
    back = [i for i in r.get("applications", []) if apply.unpark(conn, i)["status"] == "ok"]
    return {**{k: v for k, v in r.items() if k != "applications"}, "back_in_line": back}


# --- the run ---------------------------------------------------------------------------------

@dataclass
class _Held:
    app_id: int
    page: object


class Run:
    """One pass over the line. `filler` is elastic_match.submit (tests pass a stand-in)."""

    def __init__(self, conn, session, filler, *, owner_wait: float | None = None, sleep=time.sleep, clock=time.monotonic):
        self.conn, self.session, self.filler = conn, session, filler
        self.owner_wait = float(apply.autoapply_settings().get("owner_wait_s", OWNER_WAIT_S)) if owner_wait is None else owner_wait
        self.sleep, self.clock = sleep, clock
        self.held: list[_Held] = []
        self.called: set[int] = set()       # applications the owner has been called for: only once each
        self.done: dict[int, dict] = {}

    def status(self, app_id: int) -> str:
        return self.conn.execute("SELECT status FROM applications WHERE id = ?", (app_id,)).fetchone()[0]

    def go(self) -> dict:
        while True:
            self.look_at_held()
            a = apply.next_application(self.conn, ready_only=True)
            if a is None:
                if not self.held or not self.wait_for_owner():
                    break
                continue
            self.one(a["id"])
        for h in self.held:
            self.close(h.page)
        out = Counter(d["state"] for d in self.done.values())
        return {"status": "ok", **out, "applications": [{"app_id": i, **d} for i, d in self.done.items()]}

    def one(self, app_id: int) -> None:
        self.attempt(app_id, lambda claim: self.filler.run_one(self.conn, app_id, self.session, do_submit=True, before_click=claim))

    def attempt(self, app_id: int, send) -> None:
        """Run `send(claim)` and record what came of it. `claim` is the guard: it lets one click through, once."""
        try:
            r = send(lambda: apply.submitting(self.conn, app_id)["status"] == "ok")
        except Exception:  # noqa: BLE001 - one bad form never stops the run
            log = db.write_log(f"autoapply-{app_id}", "autoapply", traceback.format_exc())
            self.conn.rollback()
            if self.status(app_id) == "submitting":
                apply.unconfirmed(self.conn, app_id, note="error after the click")
            else:
                apply.park(self.conn, app_id, "fill_failed", note="error while filling")
            self.record(app_id, log=log)
            return
        self.take(app_id, r)

    def take(self, app_id: int, r) -> None:
        """Record a filler result. The row, not the result, says whether the click was claimed."""
        conn, now = self.conn, self.status(app_id)
        note = "; ".join(x for x in (r.note, f"questions: {', '.join(r.questions)}" if r.questions else "") if x)[:300]
        if r.status == "submitted":
            apply.submitted(conn, app_id, evidence=r.screenshot)
        elif r.clicked or now in apply.IN_DOUBT:
            if r.status == "failed" and r.clicked:          # the page said it wasn't sent
                apply.failed(conn, app_id, note=note)
            elif now == "submitting":
                apply.unconfirmed(conn, app_id, note=note)
            if r.status == "bot_check":
                self.hold(app_id, r)
            elif r.page is not None:
                self.close(r.page)
        elif r.status == "bot_check":
            apply.park(conn, app_id, "bot_check", note=note)
            self.hold(app_id, r)
        elif now == "ready":
            apply.park(conn, app_id, "fill_failed", note=note)
        # otherwise it was withdrawn or given another resume while it was being filled: leave it as it is
        self.record(app_id, **({"note": note} if note and r.status != "submitted" else {}))

    def record(self, app_id: int, **more) -> None:
        a = self.conn.execute("SELECT status, parked_reason FROM applications WHERE id = ?", (app_id,)).fetchone()
        self.done[app_id] = {"state": a["status"], **({"reason": a["parked_reason"]} if a["parked_reason"] else {}), **more}

    # --- bot checks that outlast their retry ---

    def hold(self, app_id: int, r) -> None:
        if r.page is None or app_id in self.called:
            self.close(r.page)
            return
        self.called.add(app_id)
        self.held.append(_Held(app_id, r.page))
        print(f"[autoapply] application {app_id}: a bot check needs you, in the open browser window", file=sys.stderr, flush=True)

    def look_at_held(self) -> bool:
        """Move on every held tab the owner has cleared. True if any was."""
        moved = False
        for h in list(self.held):
            form, _ = self.filler.load(self.conn, h.app_id)
            r = self.filler.resume_after_check(h.page, form)
            if r.status == "bot_check":
                continue
            self.held.remove(h)
            moved = True
            if r.clicked or self.status(h.app_id) in apply.IN_DOUBT:
                if r.status == "submitted":
                    apply.submitted(self.conn, h.app_id, evidence=r.screenshot)
                elif r.status == "failed" and r.clicked:
                    apply.failed(self.conn, h.app_id, note=r.note[:300])
                self.record(h.app_id)
            elif r.status == "submitted":           # the owner sent it themselves in the open tab
                apply.submitted(self.conn, h.app_id, evidence=r.screenshot)
                self.record(h.app_id)
            elif h.page.is_closed():                # the owner closed the tab: it stays parked
                continue
            elif apply.unpark(self.conn, h.app_id)["status"] == "ok":       # cleared before the click: nothing was sent
                apply.ready(self.conn, h.app_id)
                if r.status == "filled" and apply.room_today(self.conn):    # the check only counts in this tab, so go on here
                    shots = db.DATA / "applications" / str(h.app_id)
                    self.attempt(h.app_id, lambda claim, h=h, form=form: self.filler.submit(h.page, form, before_click=claim, shots=shots))
            self.close(h.page)
        return moved

    def wait_for_owner(self) -> bool:
        """At the end of the line: a last wait for the held tabs. False once the time is up or none is left."""
        end = self.clock() + self.owner_wait
        while self.held and self.clock() < end:
            if self.look_at_held() or apply.next_application(self.conn, ready_only=True) is not None:
                return True
            self.sleep(POLL)
        return False

    @staticmethod
    def close(page) -> None:
        try:
            if page is not None:
                page.close()
        except Exception:  # noqa: BLE001 - the tab is already gone
            pass


def run(conn) -> dict:
    cfg = apply.autoapply_settings()
    if not cfg["enabled"]:
        return {"status": "off"}
    if apply.next_application(conn, ready_only=True) is None:
        out = {"status": "ok", "applications": []}
    else:
        from elastic_match import submit
        with submit.open_session() as session:
            out = Run(conn, session, submit).go()
    parked = conn.execute("SELECT COUNT(*) FROM applications WHERE status = 'parked' AND parked_reason = 'missing_answer'").fetchone()[0]
    if parked:
        asked = answers.owner_answers(conn)
        out["owner"] = {"parked_for_answers": parked, "questions": asked["questions"], "file": asked["file"]}
    waiting = len(_line(conn))
    return out | ({"not_prepared": waiting} if waiting else {})


def main(argv=None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="python -m elastic_match.autoapply")
    ap.add_argument("cmd", choices=["prepare", "settle", "run", "retry"])
    ap.add_argument("--app", type=int, nargs="+")
    ap.add_argument("--db")
    a = ap.parse_args(argv)
    if a.cmd == "settle" and not a.app:
        ap.error("settle needs --app")
    conn = db.connect(a.db)
    out = {"prepare": lambda: prepare(conn, a.app), "settle": lambda: settle(conn, a.app), "run": lambda: run(conn),
           "retry": lambda: retry(conn)}[a.cmd]()
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out["status"] in ("ok", "off", "partial") else 1


if __name__ == "__main__":
    sys.exit(main())
