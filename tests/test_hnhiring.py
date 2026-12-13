"""hnhiring source: relative dates and the block seen in the 2026-12-13 probe, offline."""
from datetime import datetime, timedelta, timezone

import pytest

from elastic_match import db
from elastic_match.search_map import load
from elastic_match.sources import Blocked
from elastic_match.sources import hnhiring

P = load("tech-vancouver")
ANCHOR = datetime(2026, 5, 4, 12, tzinfo=timezone.utc)
# Trimmed shape of what hnhiring.com served every path on 2026-12-13 (HTTP 403, BunnyCDN "Bunny Shield").
BUNNY_SHIELD = ('<html><head><title>Establishing a secure connection ...</title>'
                '<script src="/.bunny-shield/assets/shield-challenge.js"></script></head>'
                '<body>Please enable JavaScript to continue.</body></html>')


@pytest.mark.parametrize("text,want", [
    ("an hour ago", "2026-05-04"), ("about an hour ago", "2026-05-04"), ("a minute ago", "2026-05-04"),
    ("a day ago", "2026-05-03"), ("a week ago", "2026-04-27"), ("about a month ago", "2026-04-04"),
    ("about 1 year ago", "2025-05-04"), ("over 2 years ago", "2024-05-04"), ("a year ago", "2025-05-04"),
    ("3 days ago", "2026-05-01"), ("just now", "2026-05-04"),
])
def test_relative_time_words_and_years(text, want):
    assert hnhiring.parse_relative_time(text, ANCHOR) == want


class Resp:
    def __init__(self, status, text=""):
        self.status_code, self.text = status, text

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(str(self.status_code))


class Session:
    def __init__(self, routes):
        self.routes, self.urls = routes, []

    def get(self, url, **kw):
        self.urls.append(url)
        return next((v for k, v in self.routes.items() if k in url), Resp(404))


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "LOGS", tmp_path / "logs")
    monkeypatch.setattr(hnhiring, "DELAY", 0)
    c = db.connect(tmp_path / "t.db")
    yield c
    c.close()


def test_bunny_shield_403_stops_after_one_request(conn):
    s = Session({"hnhiring.com": Resp(403, BUNNY_SHIELD)})
    with pytest.raises(Blocked, match="403"):
        hnhiring.fetch(P, None, conn=conn, run_id="r", session_factory=lambda: s)
    assert s.urls == [hnhiring.BASE_URL]


def test_year_old_post_ends_the_walk(conn):
    home = '<html><body><a href="/may-2026">May</a></body></html>'

    def job(body, when):
        return (f'<li class="job"><div class="user green"><a href="#">u</a>'
                f'<span class="type-info">{when}</span></div><div class="body">{body}</div></li>')
    month = ('<html><body><ul class="jobs">'
             + job("Acme | Software Engineer | Vancouver, BC\n<p>x</p>", "a day ago")
             + job("Old | Software Engineer | Vancouver, BC\n<p>x</p>", "about 1 year ago")
             + "</ul></body></html>")
    s = Session({"may-2026": Resp(200, month), "hnhiring.com": Resp(200, home)})
    since = (datetime.now(timezone.utc) - timedelta(days=30)).date().isoformat()
    out = hnhiring.fetch(P, since, conn=conn, run_id="r", session_factory=lambda: s)
    assert out["fetched"] == 1
