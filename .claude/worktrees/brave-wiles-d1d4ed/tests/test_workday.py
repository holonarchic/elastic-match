"""The workday source, offline: a fake HTTP session serves the CXS response shapes seen in the
2026-12 probe (spikes/workday_probe.py)."""
import json
from datetime import date

import pytest

from elastic_match import db, registry
from elastic_match.normalize import normalize
from elastic_match.search_map import Profile, load
from elastic_match.sources import Blocked, SchemaChanged, workday

P = load("tech-vancouver")
BASE = "https://acme.wd3.myworkdayjobs.com/wday/cxs/acme/External"


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "LOGS", tmp_path / "logs")
    monkeypatch.setattr(workday, "DELAY", 0)
    monkeypatch.setattr(workday, "search_texts", lambda profile: ["software engineer"])
    c = db.connect(tmp_path / "t.db")
    yield c
    c.close()


class Resp:
    def __init__(self, status, data):
        self.status_code, self._data = status, data
        self.text = data if isinstance(data, str) else json.dumps(data)

    def json(self):
        if isinstance(self._data, str):
            raise ValueError("not json")
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(str(self.status_code))


def item(title, loc, path, posted="Posted 3 Days Ago"):
    return {"title": title, "externalPath": path, "locationsText": loc, "postedOn": posted, "bulletFields": ["R1"]}


PAGE1 = [item("Software Engineer", "Vancouver, BC", "/job/Vancouver-BC/Software-Engineer_R100"),
         item("Account Executive", "Vancouver, BC", "/job/Vancouver-BC/Account-Executive_R101"),
         item("Software Developer", "Austin, TX", "/job/Austin-TX/Software-Developer_R102"),
         item("Data Engineer", "2 Locations", "/job/Toronto-ON/Data-Engineer_R103", "Posted 30+ Days Ago")] + [
         item("Store Associate", "Vancouver, BC", f"/job/Vancouver-BC/Store-Associate_R2{i:02}") for i in range(16)]
PAGE2 = [item("QA Engineer", "Burnaby, British Columbia", "/job/Burnaby/QA-Engineer_R104", "Posted Yesterday")]
DETAILS = {
    "/job/Vancouver-BC/Software-Engineer_R100": {"jobPostingInfo": {
        "title": "Software Engineer", "jobDescription": "<p>Build things. $100,000 - $120,000 CAD</p>",
        "location": "Vancouver, BC", "postedOn": "Posted 3 Days Ago", "startDate": "2026-12-06", "timeType": "Full time",
        "jobReqId": "R100", "remoteType": "Hybrid", "country": {"descriptor": "Canada"},
        "externalUrl": "https://acme.wd3.myworkdayjobs.com/External/job/Vancouver-BC/Software-Engineer_R100"}},
    "/job/Toronto-ON/Data-Engineer_R103": {"jobPostingInfo": {
        "title": "Data Engineer", "jobDescription": "<p>Pipelines</p>", "location": "Toronto, ON",
        "additionalLocations": ["Vancouver, BC"], "startDate": "2026-10-01", "timeType": "Full time",
        "externalUrl": "https://acme.wd3.myworkdayjobs.com/External/job/Toronto-ON/Data-Engineer_R103"}},
    "/job/Burnaby/QA-Engineer_R104": {"jobPostingInfo": {
        "title": "QA Engineer", "jobDescription": "<p>Test</p>", "location": "Burnaby, British Columbia",
        "postedOn": "Posted Yesterday", "externalUrl": "https://acme.wd3.myworkdayjobs.com/External/job/Burnaby/QA_R104"}},
}


def fake(posts=(PAGE1, PAGE2), details=DETAILS, list_status=200):
    """A Workday tenant: POST .../jobs pages through `posts` (total only on the first page), GET serves details."""
    calls = []
    allp = [x for p in posts for x in p]

    class Session:
        def post(self, url, json=None, headers=None, timeout=None):
            calls.append(("POST", url, json["searchText"], json["offset"], json["limit"]))
            if list_status != 200:
                return Resp(list_status, {} if list_status != 403 else "<html>denied</html>")
            if json["limit"] > 20:
                return Resp(400, {"errorCode": "HTTP_400"})
            page = json["offset"] // 20                                  # every page but the last holds 20
            jp = list(posts[page]) if page < len(posts) else []
            return Resp(200, {"total": len(allp) if json["offset"] == 0 else 0, "jobPostings": jp, "facets": []})

        def get(self, url, headers=None, timeout=None):
            calls.append(("GET", url))
            path = url.split("/External", 1)[1]
            return Resp(200, details[path]) if path in details else Resp(404, {})

    return Session, calls


def seed(conn, *boards):
    for key, company, locs in boards:
        registry.upsert_board(conn, "workday", key, company=company, locations=locs, source="test")
    conn.commit()


def run(conn, Session, run_id="r1"):
    return workday.fetch(P, None, conn=conn, run_id=run_id, session_factory=Session)


# --- pure helpers ---------------------------------------------------------------------------

@pytest.mark.parametrize("text, want", [
    ("Posted Today", "2026-12-09"), ("Posted Yesterday", "2026-12-08"), ("Posted 3 Days Ago", "2026-12-06"),
    ("Posted 30+ Days Ago", None), ("", None), (None, None),
])
def test_posted_date(text, want):
    assert workday.posted_date(text, date(2026, 12, 9)) == want


def test_search_texts_come_from_the_profile():
    p = Profile({"name": "x", "intents": {"a": {"include": ["x"]}, "b": {"include": ["y"]}},
                 "sources": {"workday": {"mode": "native", "params": {"a": ["one", "two"], "b": ["two", "three"]}}}})
    assert workday.search_texts(p) == ["one", "two", "three"]


# --- fetcher --------------------------------------------------------------------------------

def test_fetch_filters_paginates_and_fetches_details_for_kept_posts(conn):
    seed(conn, ("acme/wd3/External", "Acme", ["Vancouver, BC"]),
         ("nyc/wd1/Ext", "NYC Co", ["New York, NY"]))               # location rule: not polled
    Session, calls = fake()
    out = run(conn, Session)
    assert out == {"fetched": 21, "kept": 3, "new": 3, "gone": None, "needs_extraction": 0,
                   "dropped": {"role": 17, "location": 1},
                   "notes": "1/1 boards ok, 0 missing, 0 bad shape, 0 errors, 0 partial; 1 search texts; 1 hosts, 6 at a time"}
    assert all("acme" in c[1] for c in calls)
    posts = [c for c in calls if c[0] == "POST"]
    assert posts[0][2:] == ("", 0, 20)                                # blank page: the board total
    assert [c[3] for c in posts[1:]] == [0, 20]                       # 2 pages > 1 text: a search series to the end
    assert {c[2] for c in posts[1:]} == {"software engineer"}
    gets = sorted(c[1].rsplit("/", 1)[-1] for c in calls if c[0] == "GET")
    assert gets == ["Data-Engineer_R103", "QA-Engineer_R104", "Software-Engineer_R100"]   # kept or multi-location only
    rows = {r["title"]: r for r in conn.execute("SELECT * FROM posts")}
    se = rows["Software Engineer"]
    assert (se["company"], se["ats"], se["board_key"], se["posted_at"], se["workplace"], se["scope"]) == (
        "Acme", "workday", "acme/wd3/External", "2026-12-06", "Hybrid", "vancouver")
    assert se["url"] == "https://acme.wd3.myworkdayjobs.com/External/job/Vancouver-BC/Software-Engineer_R100"
    assert se["source_job_id"] == "acme/wd3/External:Software-Engineer_R100"
    assert json.loads(se["extra"])["time_type"] == "Full time"
    de = rows["Data Engineer"]                                        # "2 Locations": judged on the detail
    assert json.loads(de["extra"])["locations"] == ["Toronto, ON", "Vancouver, BC"]
    assert json.loads(de["extra"])["posted_text"] == "Posted 30+ Days Ago" and de["posted_at"] == "2026-10-01"
    b = conn.execute("SELECT * FROM boards WHERE id = 'workday:acme/wd3/External'").fetchone()
    assert (b["status"], b["last_total"], json.loads(b["hits"])) == ("active", 21, {P.name: 3})
    assert normalize(conn, run_id="r1")["normalized"] == 3
    se = conn.execute("SELECT * FROM posts WHERE title = 'Software Engineer'").fetchone()
    assert (se["city"], se["country"], se["workplace"], se["description_text"]) == (
        "Vancouver", "CA", "hybrid", "Build things. $100,000 - $120,000 CAD")


def test_refetch_skips_known_details(conn):
    seed(conn, ("acme/wd3/External", "Acme", []))
    Session, calls = fake()
    run(conn, Session)
    calls.clear()
    out = run(conn, Session, run_id="r2")
    assert (out["kept"], out["new"]) == (3, 0)
    assert not any(c[0] == "GET" for c in calls)                      # multi-location post reuses stored locations


def test_gone_counts_vanished_posts(conn):
    seed(conn, ("acme/wd3/External", "Acme", []))
    Session, _ = fake()
    out = run(conn, Session, run_id="r1")
    db.record_fetch_run(conn, {"source": "workday", "profile": P.name, "run_id": "r1", "at": db.now(), "status": "ok", **out})
    Session, _ = fake(posts=(PAGE1,))                                 # the QA post closed
    out = run(conn, Session, run_id="r2")
    assert (out["kept"], out["gone"]) == (2, 1)


def test_page_cap_marks_board_partial(conn, monkeypatch):
    monkeypatch.setattr(workday, "MAX_PAGES", 1)
    seed(conn, ("acme/wd3/External", "Acme", []))
    Session, _ = fake()
    out = run(conn, Session)
    assert "1 partial" in out["notes"] and out["fetched"] == 20


def test_missing_board_counts_toward_missing(conn):
    seed(conn, ("acme/wd3/External", "Acme", []))
    Session, _ = fake(list_status=422)
    for _ in range(registry.MISSING_AFTER):
        out = run(conn, Session)
    assert "1 missing" in out["notes"]
    assert conn.execute("SELECT status FROM boards").fetchone()[0] == "missing"


def test_blocked_stops_the_run(conn):
    seed(conn, ("acme/wd3/External", "Acme", []))
    Session, _ = fake(list_status=429)
    with pytest.raises(Blocked):
        run(conn, Session)


def test_schema_change(conn):
    seed(conn, *[(f"t{i}/wd1/S", f"T{i}", []) for i in range(3)])

    class Session:
        def post(self, url, json=None, headers=None, timeout=None):
            return Resp(200, {"results": []})

    with pytest.raises(SchemaChanged):
        run(conn, Session)


def test_small_board_is_walked_whole(conn, monkeypatch):
    monkeypatch.setattr(workday, "search_texts", lambda profile: ["a", "b", "c"])   # 2 pages <= 3 texts
    seed(conn, ("acme/wd3/External", "Acme", []))
    Session, calls = fake()
    out = run(conn, Session)
    posts = [c for c in calls if c[0] == "POST"]
    assert [(c[2], c[3]) for c in posts] == [("", 0), ("", 20)] and out["kept"] == 3


def test_search_series_stops_at_the_relevance_tail(conn):
    filler = [item("Store Associate", "Vancouver, BC", f"/job/x/Store_R3{i:02}") for i in range(20)]
    seed(conn, ("acme/wd3/External", "Acme", []))
    Session, calls = fake(posts=(PAGE1, filler, PAGE2))           # page 2 has no role match: page 3 never asked
    out = run(conn, Session)
    assert [c[3] for c in calls if c[0] == "POST"][1:] == [0, 20]
    assert "1 partial" in out["notes"] and out["kept"] == 2


def test_stub_items_are_skipped_not_fatal(conn):
    seed(conn, ("acme/wd3/External", "Acme", []))
    Session, _ = fake(posts=(PAGE1, PAGE2 + [{"bulletFields": ["R999"]}]))   # seen live on a search page
    out = run(conn, Session)
    assert out["kept"] == 3 and "1/1 boards ok" in out["notes"]


def test_hosts_run_in_parallel_but_one_host_runs_in_turn(conn, monkeypatch):
    """ELM-25: boards on different hosts overlap; boards on one host never do."""
    import threading
    import time
    seed(conn, *[(f"t{i}/wd1/S", f"T{i}", []) for i in range(4)], ("t0/wd1/Other", "T0", []))
    lock, active, peak = threading.Lock(), {}, {"all": 0, "host": 0}

    class Session:
        def post(self, url, json=None, headers=None, timeout=None):
            host = url.split("/")[2]
            with lock:
                active[host] = active.get(host, 0) + 1
                peak["all"] = max(peak["all"], sum(active.values()))
                peak["host"] = max(peak["host"], active[host])
            time.sleep(0.05)
            with lock:
                active[host] -= 1
            return Resp(200, {"total": 1, "jobPostings": [item("Store Associate", "Vancouver, BC", "/job/x_R1")]})

    out = run(conn, Session)
    assert out["notes"].startswith("5/5 boards ok") and "4 hosts" in out["notes"]
    assert peak["all"] > 1 and peak["host"] == 1


def test_block_on_one_host_stops_the_source(conn, monkeypatch):
    monkeypatch.setattr(workday, "WORKERS", 1)
    seed(conn, ("a/wd1/S", "A", []), ("b/wd1/S", "B", []))
    Session, calls = fake(list_status=403)
    with pytest.raises(Blocked):
        run(conn, Session)
    assert len({c[1].split("/")[2] for c in calls}) == 1           # the second host was never asked


def test_case_only_duplicate_boards_merge(conn):
    """ELM-25: the same Workday board listed twice with different letter case is polled once."""
    seed(conn, ("danaher/wd1/DanaherJobs", "Danaher", ["Vancouver, BC"]))
    registry.record_poll(conn, "workday:danaher/wd1/DanaherJobs", "tech-vancouver", ok=True, total=5, kept=1)
    conn.execute("INSERT INTO boards (id, ats, board_key, company, locations, discovered_from, pinned, added_at) "
                 "VALUES ('workday:danaher/wd1/danaherjobs', 'workday', 'danaher/wd1/danaherjobs', NULL, "
                 "'[\"Toronto, ON\"]', '[\"careers\"]', 1, '2020-01-01')")
    assert registry.merge_case_duplicates(conn) == 1
    rows = conn.execute("SELECT * FROM boards WHERE ats = 'workday'").fetchall()
    assert [r["board_key"] for r in rows] == ["danaher/wd1/DanaherJobs"]            # the polled spelling stays
    r = rows[0]
    assert json.loads(r["locations"]) == ["Vancouver, BC", "Toronto, ON"] and r["pinned"] == 1
    assert set(json.loads(r["discovered_from"])) == {"test", "careers"}
    # a later sighting in another case merges into the same row instead of adding one
    assert not registry.upsert_board(conn, "workday", "DANAHER/wd1/danaherJOBS", locations=["Burnaby, BC"], source="x")
    assert conn.execute("SELECT COUNT(*) FROM boards WHERE ats = 'workday'").fetchone()[0] == 1
    assert registry.upsert_board(conn, "greenhouse", "Acme") and registry.upsert_board(conn, "greenhouse", "acme")
