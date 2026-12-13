"""hn_whoishiring source (HN Algolia API), offline."""
from datetime import datetime, timezone

import pytest

from elastic_match import db
from elastic_match.search_map import load
from elastic_match.sources import Blocked, SchemaChanged
from elastic_match.sources import hn_whoishiring as hw

P = load("tech-vancouver")
SID = "50500000"
STORY = {"objectID": SID, "title": "Ask HN: Who is hiring? (December 2026)", "created_at": "2026-12-01T16:00:00Z",
         "created_at_i": 1796140800, "num_comments": 5}
PREV = {"objectID": "50300000", "title": "Ask HN: Who is hiring? (November 2026)",
        "created_at": "2026-11-02T16:00:00Z", "created_at_i": 1793635200}
HIRED = {"objectID": "50500001", "title": "Ask HN: Who wants to be hired? (December 2026)",
         "created_at_i": 1796140801}


def comment(cid, text, parent=SID, when="2026-12-02T10:00:00Z"):
    return {"objectID": cid, "parent_id": int(parent), "story_id": int(SID), "created_at": when,
            "comment_text": text}


C1 = comment("1", 'Acme | Software Engineer | Vancouver, BC | Onsite<p>We use Python &amp; Go.'
                  '<p>Apply: <a href="https:&#x2F;&#x2F;jobs.lever.co&#x2F;acme&#x2F;1" rel="nofollow">'
                  'https:&#x2F;&#x2F;jobs.lever.co&#x2F;acme&#x2F;1</a>')
C2 = comment("2", "Beta | Backend Developer | REMOTE (Canada)<p>Postgres.", when="2026-12-03T10:00:00Z")
REPLY = comment("3", "Is this role open to contractors?", parent="1")
SEEKER = comment("4", "Location: Pune, India<p>Remote: Yes<p>Willing to relocate: No<p>Technologies: React")
CHEF = comment("5", "Gamma | Chef | Vancouver, BC<p>x")


class Resp:
    def __init__(self, status, data=None):
        self.status_code, self._data = status, data

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(str(self.status_code))


def algolia(stories, pages, status=200):
    """A session serving the story list and `pages` (a list of hit lists) by `page` param."""
    class S:
        calls: list = []

        def get(self, url, params=None, **kw):
            S.calls.append(dict(params or {}))
            if status != 200:
                return Resp(status)
            if params["tags"].startswith("story"):
                return Resp(200, {"hits": stories, "nbPages": 1})
            n = int(params["page"])
            return Resp(200, {"hits": pages[n] if n < len(pages) else [], "nbPages": len(pages)})
    S.calls = []
    return S


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "LOGS", tmp_path / "logs")
    monkeypatch.setattr(hw, "DELAY", 0)
    c = db.connect(tmp_path / "t.db")
    yield c
    c.close()


def test_comment_text_keeps_paragraphs_and_links():
    text, hrefs = hw.comment_text(C1["comment_text"])
    assert text.split("\n") == ["Acme | Software Engineer | Vancouver, BC | Onsite", "We use Python & Go.",
                                "Apply: https://jobs.lever.co/acme/1"]
    assert hrefs == ["https://jobs.lever.co/acme/1"]


def test_parse_comment():
    p = hw.parse_comment(C1)
    assert (p["id"], p["url"], p["company"], p["title"]) == (
        "1", "https://news.ycombinator.com/item?id=1", "Acme", "Software Engineer")
    assert p["resolved_domain"] == "jobs.lever.co" and p["posted_at"] == "2026-12-02T10:00:00Z"
    skipped = {}
    assert hw.parse_comment(SEEKER, skipped) is None and skipped == {"seeker": 1}


def test_fetch_top_level_only_seekers_skipped(conn):
    S = algolia([HIRED, STORY, PREV], [[C1, C2, REPLY, SEEKER, CHEF]])
    out = hw.fetch(P, None, conn=conn, run_id="r", session_factory=S)
    assert (out["fetched"], out["kept"]) == (3, 2) and out["dropped"]["role"] == 1
    assert "1 seeker skipped" in out["notes"] and "(December 2026)" in out["notes"]
    ids = {r[0] for r in conn.execute("SELECT source_job_id FROM posts WHERE source = 'hn_whoishiring'")}
    assert ids == {"1", "2"}
    comment_calls = [c for c in S.calls if c["tags"].startswith("comment")]
    assert all(c["tags"] == f"comment,story_{SID}" for c in comment_calls)


def test_paging_fixed_size_stops_on_no_new_ids(conn, monkeypatch):
    monkeypatch.setattr(hw, "PAGE_SIZE", 2)
    pages = [[C1, C2], [C1, C2], [CHEF]]           # page 1 repeats page 0: stop there, never read page 2
    S = algolia([STORY], pages)
    out = hw.fetch(P, None, conn=conn, run_id="r", session_factory=S)
    comment_calls = [c for c in S.calls if c["tags"].startswith("comment")]
    assert [c["page"] for c in comment_calls] == ["0", "1"]
    assert {c["hitsPerPage"] for c in comment_calls} == {"2"}
    assert out["kept"] == 2


def test_since_filters_on_the_api_and_reads_previous_thread_at_month_change(conn):
    S = algolia([STORY, PREV], [[C2]])
    since = datetime.fromtimestamp(STORY["created_at_i"] - 86400, timezone.utc).isoformat()
    hw.fetch(P, since, conn=conn, run_id="r", session_factory=S)
    comment_calls = [c for c in S.calls if c["tags"].startswith("comment")]
    assert {c["tags"] for c in comment_calls} == {f"comment,story_{SID}", "comment,story_50300000"}
    assert all(c["numericFilters"] == f"created_at_i>{STORY['created_at_i'] - 86400}" for c in comment_calls)
    S2 = algolia([STORY, PREV], [[C2]])
    after = datetime.fromtimestamp(STORY["created_at_i"] + 60, timezone.utc).isoformat()
    hw.fetch(P, after, conn=conn, run_id="r", session_factory=S2)     # since after the newest thread: only it
    assert {c["tags"] for c in S2.calls if c["tags"].startswith("comment")} == {f"comment,story_{SID}"}


@pytest.mark.parametrize("status", [403, 429])
def test_blocked(conn, status):
    with pytest.raises(Blocked, match=str(status)):
        hw.fetch(P, None, conn=conn, run_id="r", session_factory=algolia([STORY], [], status=status))


def test_schema_changed(conn):
    with pytest.raises(SchemaChanged):
        hw.fetch(P, None, conn=conn, run_id="r", session_factory=algolia([HIRED], []))
    bad = {"objectID": "9", "parent_id": int(SID)}                       # no comment_text
    with pytest.raises(SchemaChanged):
        hw.fetch(P, None, conn=conn, run_id="r", session_factory=algolia([STORY], [[bad]]))
