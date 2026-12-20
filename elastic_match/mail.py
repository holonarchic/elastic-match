"""Sort the jobs mailbox's new messages against the applications (decision 35).

    python -m elastic_match.mail sort < messages.json     # [{"id", "sender", "subject", "date"}, ...]

Only an agent session can read the mailbox, so it passes in what a search lists: no message text. Code settles
the one kind it can be sure of, the site's "we've received your application for {title} at {company}", which
turns an `unconfirmed` application into `submitted`. The rest comes back as message IDs:

    read      may be about an application (`app_ids`; empty when it's from an application site but names none).
              Read it, then record what it says: apply outcome --app N --stage S --at DATE --source email --note mail:ID
    other     matches nothing we applied to

"Thank you for applying" is never taken as a confirmation: rejections start the same way. A message already
recorded as an outcome (its note) is skipped. Prints IDs and states, never addresses or subjects.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from datetime import datetime, timedelta, timezone

from elastic_match import apply, db

SITES = {"greenhouse": ("greenhouse-mail.io", "greenhouse.io"), "ashby": ("ashbyhq.com",)}
SKEW = timedelta(minutes=2)                     # between the mail server's clock and ours
_RECEIVED = re.compile(r"\breceived your application\b")
_CODE = re.compile(r"\bsecurity code\b")
_FIELDS = ("id", "sender", "subject", "date")


def _words(s: str | None) -> str:
    """Lower-case words with single spaces, padded, so that `in` matches whole words only."""
    plain = "".join(c for c in unicodedata.normalize("NFKD", s or "") if not unicodedata.combining(c))
    return f" {' '.join(re.findall(r'[a-z0-9+#]+', plain.casefold()))} "


def _domain(sender: str) -> str:
    return sender.rsplit("@", 1)[-1].strip(" >").casefold()


def _when(s: str) -> datetime:
    d = datetime.fromisoformat(s)
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _site(domain: str) -> str | None:
    return next((ats for ats, ends in SITES.items() if any(domain == e or domain.endswith("." + e) for e in ends)), None)


def _candidates(apps, subject: str, domain: str) -> tuple[list, bool]:
    """(the applications a message may be about, whether its subject names the job). The longest title that
    fits wins: "Engineer II" isn't also "Engineer"."""
    own = domain.split(".")
    here = [a for a in apps if _words(a["company"]).strip()
            and (_words(a["company"]) in subject or _words(a["company"]).replace(" ", "") in own)]
    titled = [a for a in here if _words(a["title"]).strip() and _words(a["title"]) in subject]
    if titled:
        most = max(len(_words(a["title"])) for a in titled)
        return [a for a in titled if len(_words(a["title"])) == most], True
    return here, False


def sort(conn, messages) -> dict:
    if not isinstance(messages, list) or any(not isinstance(m, dict) or any(not isinstance(m.get(k), str) for k in _FIELDS)
                                             for m in messages):
        return {"status": "bad_input", "notes": f"a JSON list of objects with {', '.join(_FIELDS)}"}
    try:
        when = {m["id"]: _when(m["date"]) for m in messages}
    except ValueError:
        return {"status": "bad_input", "notes": "dates must be ISO 8601"}
    apps = conn.execute("SELECT a.id, a.status, a.channel, a.attempted_at, a.submitted_at, p.company, p.title "
                        "FROM applications a JOIN posts p ON p.id = a.post_id ORDER BY a.id").fetchall()
    done = {r[0] for r in conn.execute("SELECT note FROM outcomes WHERE note LIKE 'mail:%'")}
    confirmed, read, other = [], [], []
    for m in sorted(messages, key=lambda m: when[m["id"]]):
        subject, domain = _words(m["subject"]), _domain(m["sender"])
        site = _site(domain)
        if f"mail:{m['id']}" in done or (site and _CODE.search(subject)):
            continue
        found, titled = _candidates(apps, subject, domain)
        a = found[0] if len(found) == 1 and titled else None
        if a and site == a["channel"] and _RECEIVED.search(subject) and a["status"] in (*apply.IN_DOUBT, "submitted"):
            sent = a["attempted_at"] or a["submitted_at"]
            if sent and when[m["id"]] >= _when(sent) - SKEW:
                changed = a["status"] != "submitted" and \
                    apply.submitted(conn, a["id"], evidence=f"mail:{m['id']}")["status"] == "ok"
                confirmed.append({"app_id": a["id"], "changed": changed})
                continue
        if found or site:
            read.append({"id": m["id"], "app_ids": [x["id"] for x in found]})
        else:
            other.append(m["id"])
    return {"status": "ok", "confirmed": confirmed, "read": read, "other": other}


def main(argv=None) -> int:
    sys.stdin.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="python -m elastic_match.mail")
    ap.add_argument("cmd", choices=["sort"])
    ap.add_argument("--db")
    ap.add_argument("--input", help="read the JSON from this file instead of stdin")
    a = ap.parse_args(argv)
    db.use_input(a.input)
    try:
        messages = json.load(sys.stdin)
    except ValueError:
        messages = None
    out = sort(db.connect(a.db), messages)
    print(json.dumps(out))
    return 0 if out["status"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
