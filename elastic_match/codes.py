"""Security codes a site emails while an application waits in its open tab (decision 34).

    python -m elastic_match.codes waiting [--wait S]     # applications waiting for a code; --wait blocks until there is one
    python -m elastic_match.codes give --app N --code C  # hand the code to the run that holds the tab

Only an agent session (or the owner) can read the mailbox, and only the run can type into the tab, so the two
meet in `application_codes`: the run asks, whoever reads the mail gives, the run takes it. A code is deleted as
it's taken, and the run clears the table when it starts and ends. Codes are never printed or logged.

`since` is when submit was clicked: the right email is newer. `tries` counts codes the form has turned down.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time

from elastic_match import db

POLL = 2.0
_CODE = re.compile(r"[A-Za-z0-9]{4,12}")


def ask(conn, app_id: int, tries: int = 0) -> None:
    conn.execute("INSERT OR REPLACE INTO application_codes (application_id, asked_at, tries, code) VALUES (?, ?, ?, NULL)",
                 (app_id, db.now(), tries))
    conn.commit()


def waiting(conn) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT c.application_id app_id, p.company, p.title, a.channel, a.attempted_at since, c.tries "
        "FROM application_codes c JOIN applications a ON a.id = c.application_id JOIN posts p ON p.id = a.post_id "
        "WHERE c.code IS NULL ORDER BY c.asked_at, c.application_id").fetchall()]


def give(conn, app_id: int, code: str) -> dict:
    """The first code given counts; another is refused until the form has turned that one down."""
    code = "".join(code.split())
    if not _CODE.fullmatch(code):
        return {"status": "bad_code", "app_id": app_id, "notes": "4 to 12 letters and digits"}
    cur = conn.execute("UPDATE application_codes SET code = ? WHERE application_id = ? AND code IS NULL", (code, app_id))
    conn.commit()
    return {"status": "ok" if cur.rowcount else "not_waiting", "app_id": app_id}


def take(conn, app_id: int) -> str | None:
    """The code given for this application, if any. It and the request are gone afterwards."""
    r = conn.execute("SELECT code FROM application_codes WHERE application_id = ? AND code IS NOT NULL", (app_id,)).fetchone()
    if r is None:
        return None
    drop(conn, app_id)
    return r["code"]


def drop(conn, app_id: int | None = None) -> None:
    """Forget one application's request, or all of them."""
    conn.execute("DELETE FROM application_codes WHERE ? IS NULL OR application_id = ?", (app_id, app_id))
    conn.commit()


def main(argv=None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="python -m elastic_match.codes")
    sub = ap.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("waiting")
    w.add_argument("--wait", type=float, default=0, metavar="S")
    g = sub.add_parser("give")
    g.add_argument("--app", type=int, required=True)
    g.add_argument("--code", required=True)
    for p in (w, g):
        p.add_argument("--db")
    a = ap.parse_args(argv)
    conn = db.connect(a.db)
    if a.cmd == "give":
        out = give(conn, a.app, a.code)
    else:
        end = time.monotonic() + a.wait
        while not (found := waiting(conn)) and time.monotonic() < end:
            time.sleep(min(POLL, max(0.0, end - time.monotonic())))
        out = {"status": "ok", "waiting": found}
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out["status"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
