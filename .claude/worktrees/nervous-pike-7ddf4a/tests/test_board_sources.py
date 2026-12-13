"""elastic_match.registry and the greenhouse / lever / ashby sources, offline: a fake HTTP session serves
the response shapes seen in the 2026-11 probes."""
import json

import pytest

from elastic_match import db, registry
from elastic_match.normalize import normalize
from elastic_match.search_map import load
from elastic_match.sources import Blocked, SchemaChanged, _board_api, ashby, greenhouse, lever

P = load("tech-vancouver")


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "LOGS", tmp_path / "logs")
    monkeypatch.setattr(_board_api, "DELAY", 0)
    c = db.connect(tmp_path / "t.db")
    yield c
    c.close()


class Resp:
    def __init__(self, status, data):
        self.status_code, self._data = status, data

    def json(self):
        if isinstance(self._data, Exception):
            raise self._data
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(str(self.status_code))


def fake(routes: dict):
    """routes: url substring -> (status, json). Records every URL requested."""
    calls = []

    class Session:
        def get(self, url, headers=None, timeout=None):
            calls.append(url)
            for k, v in routes.items():
                if k in url:
                    return Resp(*v)
            return Resp(404, {})

    return Session, calls


GH_LIST = {"jobs": [
    {"id": 101, "title": "Android Developer", "location": {"name": "Vancouver, British Columbia, Canada"},
     "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/101?gh_src=x", "first_published": "2026-11-20T10:00:00-08:00",
     "company_name": "Acme"},
    {"id": 102, "title": "Account Executive", "location": {"name": "Vancouver, BC"}, "absolute_url": "https://x/102"},
    {"id": 103, "title": "Software Engineer", "location": {"name": "Remote - US"}, "absolute_url": "https://x/103"},
]}
GH_JOB = {"id": 101, "content": "&lt;p&gt;Build Android apps&lt;/p&gt;", "offices": [{"name": "Vancouver", "location": "Vancouver, BC"}],
          "pay_input_ranges": [{"min_cents": 12000000, "max_cents": 15000000, "currency_type": "CAD", "title": "Base"}]}
LEVER = [{"id": "abc-1", "text": "Data Engineer", "hostedUrl": "https://jobs.lever.co/bolt/abc-1",
          "applyUrl": "https://jobs.lever.co/bolt/abc-1/apply", "createdAt": 1763600000000,
          "categories": {"location": "Vancouver, British Columbia", "allLocations": ["Vancouver, British Columbia"]},
          "workplaceType": "hybrid", "descriptionPlain": "We move data.\nLots of it.",
          "lists": [{"text": "Requirements", "content": "<li>SQL</li><li>Python</li>"}],
          "salaryRange": {"min": 107800, "max": 135000, "currency": "CAD", "interval": "per-year-salary"}}]
ASHBY = {"jobs": [
    {"id": "u-1", "title": "Machine Learning Engineer", "location": "Remote (United States | Canada)",
     "secondaryLocations": [], "isRemote": True, "workplaceType": "Remote", "publishedAt": "2026-11-18T00:00:00.000+00:00",
     "jobUrl": "https://jobs.ashbyhq.com/coh/u-1", "applyUrl": "https://jobs.ashbyhq.com/coh/u-1/application",
     "descriptionHtml": "<p>Train models</p>", "isListed": True,
     "compensation": {"summaryComponents": [{"compensationType": "Salary", "interval": "1 YEAR", "currencyCode": "USD",
                                             "minValue": 150000, "maxValue": 200000}]}},
    {"id": "u-2", "title": "Software Engineer", "location": "Vancouver", "isListed": False, "jobUrl": "https://x/u-2"},
]}
ROUTES = {"greenhouse.io/v1/boards/acme/jobs/101": (200, GH_JOB), "greenhouse.io/v1/boards/acme/jobs": (200, GH_LIST),
          "lever.co/v0/postings/bolt": (200, LEVER), "ashbyhq.com/posting-api/job-board/coh": (200, ASHBY)}


def seed(conn, *boards):
    for ats, key, company, locs in boards:
        registry.upsert_board(conn, ats, key, company=company, locations=locs, source="test")
    conn.commit()


# --- registry -------------------------------------------------------------------------------

@pytest.mark.parametrize("url, board", [
    ("https://job-boards.greenhouse.io/Acme/jobs/123", ("greenhouse", "acme")),
    ("https://boards.greenhouse.io/embed/job_board?for=acme", ("greenhouse", "acme")),
    ("https://jobs.lever.co/bolt/abc-1/apply", ("lever", "bolt")),
    ("https://jobs.ashbyhq.com/cohere/u-1", ("ashby", "cohere")),
    ("https://acme.wd3.myworkdayjobs.com/en-US/External/job/1", ("workday", "acme/wd3/External")),
    ("https://careers.example.com/jobs/1", None),
])
def test_board_of(url, board):
    assert registry.board_of(url) == board


def test_boards_for_uses_the_profile_location_rule(conn):
    seed(conn, ("greenhouse", "van", "Van Co", ["Vancouver, BC"]),
         ("greenhouse", "nyc", "NYC Co", ["New York, NY", "Remote - US"]),
         ("lever", "unknown", "Unknown Co", []),                      # no sample: polled
         ("workday", "big/wd1/ext", "Big Co", ["Vancouver, BC"]))   # no fetcher for this ATS
    registry.upsert_board(conn, "ashby", "pinned", company="Pinned Co", locations=["Paris, France"], source="manual",
                          pinned=True)
    got = {b["id"] for b in registry.boards_for(conn, P, _board_api.FETCHABLE)}
    assert got == {"greenhouse:van", "lever:unknown", "ashby:pinned"}
    registry.record_poll(conn, "greenhouse:nyc", P.name, ok=True, total=5, kept=1)   # yielded posts once: keep polling
    assert "greenhouse:nyc" in {b["id"] for b in registry.boards_for(conn, P, ("greenhouse",))}


def test_upsert_board_merges_locations_and_sources(conn):
    assert registry.upsert_board(conn, "lever", "bolt", company="Bolt", locations=["Vancouver, BC"], source="a")
    assert not registry.upsert_board(conn, "lever", "bolt", company="Other", locations=["Vancouver, BC", "Remote"], source="b")
    r = conn.execute("SELECT * FROM boards").fetchone()
    assert (r["company"], json.loads(r["locations"]), json.loads(r["discovered_from"])) == (
        "Bolt", ["Vancouver, BC", "Remote"], ["a", "b"])


def test_refresh_parses_tracker_listings(conn):
    listings = [{"company_name": "Acme", "url": "https://job-boards.greenhouse.io/acme/jobs/1", "locations": ["Vancouver, BC"]},
                {"company_name": "Acme", "url": "https://job-boards.greenhouse.io/acme/jobs/2", "locations": ["Remote"]},
                {"company_name": "Own Site", "url": "https://own.example/jobs/1", "locations": []}]
    Session, _ = fake({"listings.json": (200, listings)})
    out = registry.refresh(conn, ["https://raw.githubusercontent.com/o/repo/dev/listings.json"], session=Session())
    assert out == {"stage": "registry_refresh", "listings": 3, "boards": 1, "new_boards": 1, "custom_sites": 1,
                   "case_duplicates_merged": 0}
    assert json.loads(conn.execute("SELECT locations FROM boards").fetchone()[0]) == ["Vancouver, BC", "Remote"]


def test_missing_after_repeated_404s(conn):
    seed(conn, ("greenhouse", "gone", "Gone", []))
    for _ in range(registry.MISSING_AFTER):
        registry.record_poll(conn, "greenhouse:gone", P.name, ok=False, missing=True)
    assert conn.execute("SELECT status FROM boards").fetchone()[0] == "missing"
    assert registry.boards_for(conn, P, _board_api.FETCHABLE) == []


# --- fetchers -------------------------------------------------------------------------------

def run(mod, conn, Session, run_id="r1"):
    return mod.fetch(P, None, conn=conn, run_id=run_id, session_factory=Session)


def test_each_ats_is_its_own_source(conn):
    seed(conn, ("greenhouse", "acme", "Acme", []), ("lever", "bolt", "Bolt", []), ("ashby", "coh", "Coh", []))
    Session, calls = fake(ROUTES)
    gh = run(greenhouse, conn, Session)
    assert gh == {"fetched": 3, "kept": 1, "new": 1, "gone": None, "needs_extraction": 0, "dropped": {"role": 1, "location": 1},
                  "notes": "1/1 boards ok, 0 missing, 0 bad shape, 0 errors"}
    assert not any("lever" in u or "ashby" in u for u in calls)          # greenhouse polls only its own boards
    assert sum("jobs/101" in u for u in calls) == 1                     # details only for the kept post
    assert run(lever, conn, Session)["kept"] == 1
    assert run(ashby, conn, Session)["fetched"] == 1                    # unlisted post skipped
    assert normalize(conn, run_id="r1")["normalized"] == 3
    rows = {r["source"]: r for r in conn.execute("SELECT * FROM posts")}
    gh, lv, ab = rows["greenhouse"], rows["lever"], rows["ashby"]
    assert (gh["ats"], gh["company"], gh["url"], gh["description_text"], gh["comp_min"], gh["currency"], gh["posted_at"]) == (
        "greenhouse", "Acme", "https://job-boards.greenhouse.io/acme/jobs/101", "Build Android apps", 120000, "CAD",
        "2026-11-20T18:00:00+00:00")
    assert (gh["city"], gh["region"], gh["country"], gh["scope"]) == ("Vancouver", "BC", "CA", "vancouver")
    assert (lv["workplace"], lv["comp_period"], lv["apply_url"]) == ("hybrid", "year", "https://jobs.lever.co/bolt/abc-1/apply")
    assert lv["description_text"] == "We move data.\nLots of it.\n\nRequirements\n\n- SQL\n- Python"
    assert (ab["workplace"], ab["remote_scope"], ab["comp_max"], ab["currency"]) == ("remote", '["CA", "US"]', 200000, "USD")
    b = {r["id"]: r for r in conn.execute("SELECT * FROM boards")}
    assert (b["greenhouse:acme"]["last_total"], json.loads(b["greenhouse:acme"]["hits"])) == (3, {P.name: 1})


def test_refetch_skips_known_details_and_keeps_stage(conn):
    seed(conn, ("greenhouse", "acme", "Acme", []))
    Session, calls = fake(ROUTES)
    run(greenhouse, conn, Session)
    normalize(conn)
    calls.clear()
    out = run(greenhouse, conn, Session, run_id="r2")
    assert (out["kept"], out["new"]) == (1, 0) and not any("jobs/101" in u for u in calls)
    assert conn.execute("SELECT stage, last_run_id FROM posts").fetchone()[:] == ("normalized", "r2")


def test_gone_counts_posts_that_vanished_from_boards_that_answered(conn):
    from elastic_match import status
    seed(conn, ("greenhouse", "acme", "Acme", []), ("greenhouse", "down", "Down", []))
    two = {"jobs": GH_LIST["jobs"] + [{"id": 104, "title": "iOS Developer", "location": {"name": "Vancouver, BC"},
                                       "absolute_url": "https://x/104"}]}
    down = {"jobs": [{"id": 201, "title": "Android Developer", "location": {"name": "Vancouver, BC"},
                      "absolute_url": "https://x/201"}]}
    day1, _ = fake({**ROUTES, "greenhouse.io/v1/boards/acme/jobs": (200, two), "greenhouse.io/v1/boards/down/jobs": (200, down)})
    out = run(greenhouse, conn, day1, run_id="r1")
    assert (out["kept"], out["gone"]) == (3, None)                     # nothing earlier to compare with
    db.record_fetch_run(conn, {"source": "greenhouse", "profile": P.name, "run_id": "r1", "at": db.now(),
                               "status": "ok", **out})
    day2, _ = fake({**ROUTES, "greenhouse.io/v1/boards/down/jobs": (500, {})})   # 104 closed; "down" errors
    out = run(greenhouse, conn, day2, run_id="r2")
    assert (out["kept"], out["new"], out["gone"]) == (1, 0, 1)        # 201 isn't gone: its board didn't answer
    db.record_fetch_run(conn, {"source": "greenhouse", "profile": P.name, "run_id": "r2", "at": db.now(),
                               "status": "ok", **out})
    ch = status.churn(conn, P.name)
    (day, d), = ch["by_day"]["greenhouse"].items()
    assert d == {"runs": 2, "kept": 1, "new": 0, "baseline": 3, "gone": 1}   # run() fetches with since=None
    assert status.run_report(conn, "r2")["fetch"][0]["gone"] == 1


def test_missing_boards(conn):
    seed(conn, ("greenhouse", "nope", "N", []), ("lever", "gone", "G", []))
    Session, _ = fake({**ROUTES, "lever.co/v0/postings/gone": (200, {"ok": False, "error": "Document not found"})})
    assert run(greenhouse, conn, Session)["notes"] == "0/1 boards ok, 1 missing, 0 bad shape, 0 errors"
    assert run(lever, conn, Session)["notes"] == "0/1 boards ok, 1 missing, 0 bad shape, 0 errors"
    assert conn.execute("SELECT fail_count FROM boards WHERE id = 'greenhouse:nope'").fetchone()[0] == 1


def test_block_on_one_ats_leaves_the_others_running(conn):
    seed(conn, ("greenhouse", "acme", "Acme", []), ("lever", "bolt", "Bolt", []))
    Session, _ = fake({"greenhouse.io": (429, {}), **{k: v for k, v in ROUTES.items() if "lever" in k}})
    with pytest.raises(Blocked):
        run(greenhouse, conn, Session)
    assert run(lever, conn, Session)["kept"] == 1


def test_schema_changed_when_most_boards_look_wrong(conn):
    seed(conn, *[("greenhouse", f"b{i}", "B", []) for i in range(3)])
    Session, _ = fake({"greenhouse.io": (200, {"unexpected": []})})
    with pytest.raises(SchemaChanged):
        run(greenhouse, conn, Session)
