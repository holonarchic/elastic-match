"""Made-up jobs for a practice run (scripts/practice.py). Reads practice/jobs.json; no network."""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone

from elastic_match import db
from elastic_match.sources._browser import Tally

SOURCE, ACCESS = "practice", "code"
JOBS = db.ROOT / "practice" / "jobs.json"
SITE = "http://127.0.0.1:8771"      # the practice application form, on this computer only
PACE_S = 0.4                        # slow enough to watch


def fetch(profile, since, *, conn, run_id, pace_s: float = PACE_S) -> dict:
    t = Tally(conn, SOURCE)
    for job in json.loads(JOBS.read_text(encoding="utf-8")):
        time.sleep(pace_s)
        t.fetched += 1
        m = profile.include(job["title"], job["location"])
        if not m.keep:
            t.drop(m)
            continue
        url = f"{SITE}/practice/jobs/{job['id']}"
        posted = datetime.now(timezone.utc) - timedelta(days=job["days"])
        t.save(job["id"], {"company": job["company"], "title": job["title"], "url": url, "apply_url": url,
                           "ats": "greenhouse", "board_key": "practice", "location_raw": job["location"],
                           "posted_at": posted.isoformat(timespec="seconds"), "description_text": job["text"],
                           "scope": m.scope, "intents": list(m.intents),
                           "extra": {"locations": [job["location"]], "comp_text": job["pay"]}},
               run_id=run_id, profile=profile)
    return t.result()
