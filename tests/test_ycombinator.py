"""ycombinator source: Algolia paging (stop on a page with no new IDs) and HN headline role matching, offline."""
import copy

import pytest

from elastic_match import db
from elastic_match.search_map import Profile, load
from elastic_match.sources import Blocked, SchemaChanged
from elastic_match.sources import ycombinator as yc

P = load("tech-vancouver")


class Resp:
    def __init__(self, status, data=None, text=""):
        self.status_code, self._data, self.text = status, data, text
        self.ok = status < 400

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(str(self.status_code))


def hits(n, title="Acme (YC W21) Is Hiring a Chef"):
    """n stories, newest first; the role fails so no job pages are fetched."""
    return [{"objectID": str(1000 - i), "title": title, "created_at": "2026-12-10T00:00:00Z",
             "url": f"https://acme{i}.example/jobs"} for i in range(n)]


def algolia(stories, nb_pages=None):
    """A fake Algolia that pages like the real one: page p holds stories[p*hpp:(p+1)*hpp]."""
    calls = []

    def answer(params):
        calls.append(dict(params))
        hpp, p = int(params["hitsPerPage"]), int(params["page"])
        chunk = stories[p * hpp:(p + 1) * hpp]
        return Resp(200, {"hits": chunk, "nbPages": nb_pages if nb_pages is not None else -(-len(stories) // hpp)})
    return answer, calls


def session(algolia_answer, pages=None):
    pages = pages or {}

    class S:
        def get(self, url, params=None, **kw):
            if "algolia" in url:
                return algolia_answer(params)
            for k, v in pages.items():
                if k in url:
                    return v
            return Resp(404)
    return S


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "LOGS", tmp_path / "logs")
    monkeypatch.setattr(yc, "DELAY", 0)
    c = db.connect(tmp_path / "t.db")
    yield c
    c.close()


def run(conn, answer, profile=P, **pages):
    return yc.fetch(profile, "2026-12-01T00:00:00+00:00", conn=conn, run_id="r", session_factory=session(answer, pages))


def test_paging_ignores_a_wrong_nbpages_and_stops_on_an_empty_page(conn):
    answer, calls = algolia(hits(35), nb_pages=1)   # nbPages understates: the old loop stopped after page 0
    out = run(conn, answer)
    assert out["fetched"] == 35
    assert [c["page"] for c in calls] == ["0", "1", "2"]   # page 2 is empty: that is the stop
    assert out["notes"].endswith("3 Algolia pages")


def test_paging_stops_on_a_page_with_only_repeated_ids(conn):
    stories = hits(30)
    calls = []

    def answer(params):   # every page answers with the same 30 stories (wraparound)
        calls.append(params)
        return Resp(200, {"hits": stories, "nbPages": 50})
    out = run(conn, answer)
    assert out["fetched"] == 30
    assert len(calls) == 2


def test_paging_skips_ids_repeated_across_pages(conn):
    # a story posted mid-walk shifts the newest-first window: page 1 starts with the last story of page 0
    stories = hits(40)
    pages = {"0": stories[:30], "1": stories[29:40], "2": []}
    answer = lambda params: Resp(200, {"hits": pages[params["page"]], "nbPages": 2})  # noqa: E731
    out = run(conn, answer)
    assert out["fetched"] == 40


def test_hits_per_page_never_shrinks_under_a_cap(conn):
    # the old loop asked for min(30, cap - fetched) on later pages, which shifts Algolia's offsets
    answer, calls = algolia(hits(60))
    cfg = copy.deepcopy(P.cfg)
    cfg["sources"]["ycombinator"]["max_results"] = 40
    prof = Profile(cfg)
    out = run(conn, answer, profile=prof)
    assert {c["hitsPerPage"] for c in calls} == {"30"}
    assert out["fetched"] == 40
    assert [c["page"] for c in calls] == ["0", "1"]


def test_page_cap_is_noted(conn):
    answer, calls = algolia(hits(120))
    out = run(conn, answer)
    assert len(calls) == yc.MAX_PAGES and out["fetched"] == 90
    assert "page cap" in out["notes"]


def test_block_and_schema_still_stop(conn):
    with pytest.raises(Blocked):
        run(conn, lambda params: Resp(429))
    with pytest.raises(Blocked):
        run(conn, lambda params: Resp(403))
    with pytest.raises(SchemaChanged):
        run(conn, lambda params: Resp(200, {"nope": 1}))
    with pytest.raises(SchemaChanged):
        run(conn, lambda params: Resp(200, {"hits": [{"title": "x"}]}))


def test_headline_titles():
    p = yc.parse_hn_title
    assert p("QuestDB (YC S20) Is Hiring a Core Database Engineer")["title"] == "Core Database Engineer"
    assert p("Autostep (YC P26) Is Hiring – AI/Software Engineering Contractor")["title"] == \
        "AI/Software Engineering Contractor"
    assert p("Acme Is Hiring an Android Engineer")["title"] == "Android Engineer"
    assert p("Acme Is Hiring Android Engineers")["title"] == "Android Engineers"
    assert yc.match_text("ML, AI, product, & design engineers") == "ML, AI, product, & design engineer"
    assert yc.match_text("MTS to build AI agents") == "member of technical staff to build AI agents"
    assert P.match_title(yc.match_text("ML, AI, product, & design engineers"))
    assert P.match_title(yc.match_text("MTS to build AI agents"))
    assert not P.match_title(yc.match_text("Staff Product Manager"))


def test_plural_headline_is_kept_with_its_title_unchanged(conn):
    story = {"objectID": "7", "title": "Acme (YC W21) Is Hiring Backend Engineers", "created_at": "2026-12-10T00:00:00Z",
             "url": "https://acme.example/careers"}
    answer, _ = algolia([story])
    out = run(conn, answer, **{"acme.example": Resp(200, text="<html><main>Vancouver, BC. Python.</main></html>")})
    assert (out["fetched"], out["kept"]) == (1, 1)
    row = conn.execute("SELECT title, scope FROM posts WHERE source = 'ycombinator'").fetchone()
    assert (row["title"], row["scope"]) == ("Backend Engineers", "vancouver")


# --- decision 7: ATS-hosted posts go to the board registry ------------------------------------------

def test_ats_post_is_routed_to_the_registry_without_a_job_page(conn):
    stories = [
        {"objectID": "1", "title": "Zeit AI (YC S24) is hiring a product engineer (London)",
         "created_at": "2026-12-08T00:00:00Z", "url": "https://jobs.ashbyhq.com/Zeit-AI/abc-123"},
        {"objectID": "2", "title": "Weave (YC W25) is hiring ML, AI, product, & design engineers",
         "created_at": "2026-12-07T00:00:00Z", "url": "https://jobs.ashbyhq.com/weave-os"},
        {"objectID": "3", "title": "Hazel (YC W24) Is Hiring a Product Designer",   # role fails: not routed
         "created_at": "2026-12-06T00:00:00Z", "url": "https://jobs.ashbyhq.com/hazel"},
    ]
    answer, _ = algolia(stories)
    requested = []

    class S:
        def get(self, url, params=None, **kw):
            if "algolia" in url:
                return answer(params)
            requested.append(url)
            return Resp(200, text="<html><main>x</main></html>")
    out = yc.fetch(P, "2026-12-01T00:00:00+00:00", conn=conn, run_id="r", session_factory=S)
    assert requested == []                                   # no job page read for a routed post
    assert (out["routed_to_registry"], out["new_boards"], out["kept"]) == (2, 2, 0)
    assert out["dropped"] == {"role": 1, "location": 0}
    assert "2 routed to the board registry" in out["notes"]
    boards = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM boards")}
    assert set(boards) == {"ashby:zeit-ai", "ashby:weave-os"}
    assert boards["ashby:zeit-ai"]["company"] == "Zeit AI"
    assert boards["ashby:weave-os"]["discovered_from"] == '["ycombinator"]'
    assert conn.execute("SELECT count(*) FROM posts").fetchone()[0] == 0   # the board's own source stores it

    # seen again: the board is refreshed, not duplicated
    out = yc.fetch(P, "2026-12-01T00:00:00+00:00", conn=conn, run_id="r2", session_factory=S)
    assert (out["routed_to_registry"], out["new_boards"]) == (2, 0)
    assert conn.execute("SELECT count(*) FROM boards").fetchone()[0] == 2


def test_only_fetched_ats_are_routed(conn, monkeypatch):
    monkeypatch.setattr(yc, "routed_ats", lambda: {"greenhouse"})   # ashby not fetched: read the page directly
    story = {"objectID": "9", "title": "Acme Is Hiring a Backend Engineer", "created_at": "2026-12-08T00:00:00Z",
             "url": "https://jobs.ashbyhq.com/acme/1"}
    answer, _ = algolia([story])
    out = run(conn, answer, **{"ashbyhq": Resp(200, text="<html><main>Vancouver, BC</main></html>")})
    assert (out["routed_to_registry"], out["kept"]) == (0, 1)
    assert conn.execute("SELECT count(*) FROM boards").fetchone()[0] == 0


def test_routed_ats_are_passed_board_sources():
    assert {"ashby", "greenhouse", "lever"} <= yc.routed_ats() <= set(yc.registry.BOARD)


def test_short_page_drop_is_counted_as_blind(conn):
    stories = [
        {"objectID": "1", "title": "Acme Is Hiring a Backend Engineer", "created_at": "2026-12-08T00:00:00Z",
         "url": "https://jobs.dover.com/acme/1"},                    # JS shell: location unknown
        {"objectID": "2", "title": "Beta Is Hiring a Backend Engineer", "created_at": "2026-12-08T00:00:00Z",
         "url": "https://beta.example/jobs/1"},                       # full page, on-site in SF: a real drop
        {"objectID": "3", "title": "Gamma Is Hiring a Backend Engineer", "created_at": "2026-12-08T00:00:00Z"},
    ]
    answer, _ = algolia(stories)
    long_sf = "<html><main>" + "San Francisco, CA, US. In person, no remote option. " * 20 + "</main></html>"
    out = run(conn, answer, **{"dover.com": Resp(200, text="<html><main>Loading</main></html>"),
                               "beta.example": Resp(200, text=long_sf)})
    assert out["dropped"] == {"role": 0, "location": 3}
    assert out["blind_location"] == 2
    assert "2 dropped with location unknown" in out["notes"]
