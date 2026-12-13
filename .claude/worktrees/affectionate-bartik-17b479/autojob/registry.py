"""The company -> ATS board registry (decision 21), kept in the SQLite `boards` table.

    python -m autojob.registry refresh                  # re-read the tracker repos (config/sources.toml [tracker_repos])
    python -m autojob.registry add URL [--company NAME] # hand-add a board from any apply/board URL (always polled)
    python -m autojob.registry add URL --careers [--company NAME]  # a custom careers page (source-careers skill)
    python -m autojob.registry seed-careers             # load config/careers_pages.toml into the registry
    python -m autojob.registry stats [--profile P]      # counts by ATS and status, and how many a profile polls

Tracker repos are discovery only (decision 7): we keep each company's exact board token and a
sample of the location strings it has posted, then poll the primary board ourselves.

Which boards a profile polls is the profile's business, never this module's (decision 12):
`boards_for` keeps a board when the profile's location rule accepts any location the company
has posted, when it is pinned, when it has no location sample, or when it produced kept posts
for that profile last time. Prints counts only.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib

import requests

from autojob import db
from autojob.search_map import CONFIG

UA = {"User-Agent": "autojob/0.1"}
MAX_LOCATIONS = 40       # location sample kept per board
MISSING_AFTER = 3        # consecutive failures before a board is marked missing (not deleted)

# ATS -> regex capturing the board identifier from an apply URL (source-tracker-repos skill)
BOARD = {
    "greenhouse": re.compile(r"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/(?:embed/job_board\?for=)?([\w-]+)", re.I),
    "lever": re.compile(r"jobs\.lever\.co/([\w.-]+)", re.I),
    "ashby": re.compile(r"jobs\.ashbyhq\.com/([^/?#]+)", re.I),
    "workday": re.compile(r"([\w-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([\w-]+)", re.I),
    "smartrecruiters": re.compile(r"(?:jobs|careers)\.smartrecruiters\.com/([\w-]+)", re.I),
    "workable": re.compile(r"apply\.workable\.com/([\w-]+)", re.I),
    "icims": re.compile(r"([\w-]+)\.icims\.com", re.I),
    "rippling": re.compile(r"ats\.rippling\.com/([\w-]+)", re.I),
    "bamboohr": re.compile(r"([\w-]+)\.bamboohr\.com", re.I),
}
_NOT_BOARDS = {"embed", "api", "v1", "jobs", "www"}


def board_of(url: str | None) -> tuple[str, str] | None:
    """Apply or board URL -> (ats, board_key), or None for a custom career site."""
    for ats, pat in BOARD.items():
        m = pat.search(url or "")
        if m:
            key = "/".join(m.groups())
            if key.lower() in _NOT_BOARDS:
                return None
            return ats, key.lower() if ats in ("greenhouse", "lever", "ashby") else key
    return None


def _jl(v) -> list:
    try:
        out = json.loads(v) if v else []
        return out if isinstance(out, list) else []
    except ValueError:
        return []


def upsert_board(conn, ats: str, key: str, *, company: str | None = None, locations=(), source: str | None = None,
                 pinned: bool = False) -> bool:
    """Add a board or merge new discovery data into it. Returns True if it's new."""
    bid = f"{ats}:{key}"
    row = conn.execute("SELECT locations, discovered_from, company, pinned FROM boards WHERE id = ?", (bid,)).fetchone()
    locs = [loc for loc in dict.fromkeys(str(x).strip() for x in locations) if loc]
    if row is None:
        conn.execute("INSERT INTO boards (id, ats, board_key, company, locations, discovered_from, pinned, added_at) "
                     "VALUES (?,?,?,?,?,?,?,?)",
                     (bid, ats, key, company, json.dumps(locs[:MAX_LOCATIONS], ensure_ascii=False) if locs else None,
                      json.dumps([source] if source else []), int(pinned), db.now()))
        return True
    have = _jl(row["locations"])
    merged = list(dict.fromkeys(have + locs))[:MAX_LOCATIONS]
    srcs = sorted(set(_jl(row["discovered_from"])) | ({source} if source else set()))
    conn.execute("UPDATE boards SET company = COALESCE(company, ?), locations = ?, discovered_from = ?, pinned = ? "
                 "WHERE id = ?", (company, json.dumps(merged, ensure_ascii=False) if merged else None, json.dumps(srcs),
                                  int(pinned or row["pinned"]), bid))
    return False


def refresh(conn, urls: list[str] | None = None, session=None) -> dict:
    """Re-read the tracker repo listings and merge every parsed board into the registry."""
    if urls is None:
        with open(CONFIG / "sources.toml", "rb") as f:
            urls = tomllib.load(f).get("tracker_repos", {}).get("urls", [])
    http = session or requests.Session()
    seen = new = custom = 0
    per_board: dict[tuple, dict] = {}
    for url in urls:
        r = http.get(url, headers=UA, timeout=120)
        r.raise_for_status()
        name = url.split("/")[4] if url.count("/") >= 4 else url
        for item in r.json():
            seen += 1
            b = board_of(item.get("url"))
            if b is None:
                custom += 1
                continue
            e = per_board.setdefault(b, {"company": (item.get("company_name") or "").strip() or None,
                                         "locations": [], "source": name})
            e["locations"].extend(item.get("locations") or [])
    for (ats, key), e in per_board.items():
        new += upsert_board(conn, ats, key, company=e["company"], locations=e["locations"], source=e["source"])
    conn.commit()
    return {"stage": "registry_refresh", "listings": seen, "boards": len(per_board), "new_boards": new,
            "custom_sites": custom}


def boards_for(conn, profile, ats: tuple[str, ...]) -> list:
    """Boards of these ATSs that this profile polls (see module docstring)."""
    ph = ",".join("?" * len(ats))
    out = []
    for b in conn.execute(f"SELECT * FROM boards WHERE ats IN ({ph}) AND status != 'missing' ORDER BY id", ats):
        locs = _jl(b["locations"])
        hits = json.loads(b["hits"]) if b["hits"] else {}
        if b["pinned"] or not locs or hits.get(profile.name, 0) > 0 or any(profile.location_ok(loc) for loc in locs):
            out.append(b)
    return out


def record_poll(conn, board_id: str, profile_name: str, *, ok: bool, total: int | None = None,
                kept: int | None = None, missing: bool = False) -> None:
    """Board health after one poll: ok (with counts), or a failure (missing = the ATS says no such board)."""
    t = db.now()
    if ok:
        row = conn.execute("SELECT hits FROM boards WHERE id = ?", (board_id,)).fetchone()
        hits = json.loads(row["hits"]) if row and row["hits"] else {}
        hits[profile_name] = kept or 0
        conn.execute("UPDATE boards SET status = ?, fail_count = 0, last_total = ?, hits = ?, last_checked_at = ?, "
                     "last_ok_at = ? WHERE id = ?", ("empty" if not total else "active", total, json.dumps(hits), t, t,
                                                     board_id))
    else:
        conn.execute("UPDATE boards SET fail_count = fail_count + 1, last_checked_at = ?, status = CASE "
                     "WHEN ? AND fail_count + 1 >= ? THEN 'missing' ELSE status END WHERE id = ?",
                     (t, int(missing), MISSING_AFTER, board_id))


def stats(conn, profile=None) -> dict:
    out = {"by_ats_status": {}}
    for r in conn.execute("SELECT ats, status, COUNT(*) n FROM boards GROUP BY ats, status"):
        out["by_ats_status"].setdefault(r["ats"], {})[r["status"]] = r["n"]
    if profile is not None:
        from autojob.sources._board_api import FETCHABLE
        out["profile"] = profile.name
        out["polled_by_profile"] = {ats: len(boards_for(conn, profile, (ats,))) for ats in FETCHABLE}
    return out


def main(argv=None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="python -m autojob.registry")
    ap.add_argument("cmd", choices=["refresh", "add", "stats", "seed-careers"])
    ap.add_argument("url", nargs="?")
    ap.add_argument("--company")
    ap.add_argument("--careers", action="store_true", help="add a URL no ATS pattern matches as a careers page")
    ap.add_argument("--profile")
    ap.add_argument("--db")
    a = ap.parse_args(argv)
    conn = db.connect(a.db)
    if a.cmd == "refresh":
        print(json.dumps(refresh(conn)))
    elif a.cmd == "add":
        b = board_of(a.url)
        if b is None and a.careers:
            from autojob.sources import careers
            new = careers.add_page(conn, a.url, company=a.company)
            conn.commit()
            print(json.dumps({"status": "ok", "board": f"careers:{careers.normalize_url(a.url)}", "new": new}))
            return 0
        if b is None:
            print(json.dumps({"status": "error", "notes": "no known ATS board in that URL (custom career site? add it with --careers)"}))
            return 2
        new = upsert_board(conn, *b, company=a.company, source="manual", pinned=True)
        conn.commit()
        print(json.dumps({"status": "ok", "board": f"{b[0]}:{b[1]}", "new": new}))
    elif a.cmd == "seed-careers":
        from autojob.sources import careers
        print(json.dumps(careers.seed(conn)))
    else:
        from autojob.search_map import load
        print(json.dumps(stats(conn, load(a.profile))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
