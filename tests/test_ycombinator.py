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
