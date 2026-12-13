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


# --- browser route ---------------------------------------------------------------------------------

# One li as careerindex's selectors expect it (pinned by the first browser run's STRUCTURE_JS dump):
# its innerText starts with the HN username, so the post header has to come from div.body.
LI = ('<li class="job{cls}"><div class="container"><div class="user green">'
      '<a href="https://news.ycombinator.com/user?id=someuser">someuser</a>'
      '<span class="type-info">{when}</span></div>'
      '<div class="body">{body}</div></div></li>')
MONTH_PAGE = ('<html><head><title>All jobs | HNHIRING</title></head><body><ul class="jobs">'
              + LI.format(cls="", when="2 days ago",
                          body='Acme | Software Engineer | Vancouver, BC | Onsite<p>Python. Apply: '
                               '<a href="https://jobs.lever.co/acme/1">lever</a></p>')
              + LI.format(cls=" hidden", when="3 days ago",
                          body='Hidden Co | Backend Developer | REMOTE (Canada)<p>Go and Postgres.</p>'
                               '<p><a href="https://hnhiring.com/x">x</a> <a href="https://www.hidden.example/jobs">jobs</a></p>')
              + LI.format(cls="", when="a day ago", body='SEEKING | anything | anywhere<p>me</p>')
              + LI.format(cls="", when="a day ago", body='<b>Bold</b> | Frontend Engineer | Vancouver, BC<p>x</p>')
              + '</ul></body></html>')
HOME_LINKS = ["/", "/freelancer/october-2025", "/november-2026", "/december-2026", "/freelancer/october-2025",
              "https://hnhiring.com/december-2026", "/about"]


def test_newest_month_skips_freelancer_and_picks_latest():
    assert hnhiring.newest_month(HOME_LINKS) == "december-2026"
    assert hnhiring.newest_month(["/december-2025", "/january-2026"]) == "january-2026"
    assert hnhiring.newest_month(["/freelancer/october-2025", "/about-2026"]) is None
    assert hnhiring.month_slug('<a href="/may-2026">May</a><a href="/april-2026">Apr</a>') == "may-2026"


ITEMS = [  # what ITEMS_JS returns for MONTH_PAGE (checked against real Chromium below)
    {"cls": "job", "has_body": True, "has_user": True, "when": "2 days ago",
     "first": "Acme | Software Engineer | Vancouver, BC | Onsite",
     "text": "Acme | Software Engineer | Vancouver, BC | Onsite\nPython. Apply: lever",
     "links": ["https://jobs.lever.co/acme/1"]},
    {"cls": "job hidden", "has_body": True, "has_user": True, "when": "3 days ago",
     "first": "Hidden Co | Backend Developer | REMOTE (Canada)", "text": "Hidden Co | Backend Developer | REMOTE (Canada)\nGo and Postgres.\nx jobs",
     "links": ["https://hnhiring.com/x", "https://www.hidden.example/jobs"]},
    {"cls": "job", "has_body": True, "has_user": True, "when": "a day ago", "first": "SEEKING | anything | anywhere",
     "text": "SEEKING | anything | anywhere\nme", "links": []},
    {"cls": "job", "has_body": True, "has_user": True, "when": "a day ago",
     "first": "Bold | Frontend Engineer | Vancouver, BC", "text": "Bold | Frontend Engineer | Vancouver, BC\nx", "links": []},
]


def test_posts_from_items():
    got = hnhiring.posts_from_items(ITEMS, "https://hnhiring.com/may-2026", ANCHOR)
    assert [p["company"] for p in got] == ["Acme", "Hidden Co", "Bold"]
    assert (got[0]["title"], got[0]["location"], got[0]["location_text"]) == (
        "Software Engineer", "Vancouver, BC", "Vancouver, BC | Onsite")
    assert got[0]["url"] == "https://hnhiring.com/may-2026#acme-software-engineer"
    assert got[0]["resolved_domain"] == "jobs.lever.co" and got[0]["posted_at"] == "2026-05-02"
    assert got[1]["resolved_domain"] == "hidden.example"          # hnhiring.com links don't count
    assert "Go and Postgres." in got[1]["raw_text"] and "someuser" not in got[1]["raw_text"]


def test_items_js_in_real_chromium():
    """ITEMS_JS on the fixture page in headless Chromium (local HTML, no network)."""
    sync_api = pytest.importorskip("playwright.sync_api")
    try:
        pw = sync_api.sync_playwright().start()
        browser = pw.chromium.launch()
    except Exception as e:  # noqa: BLE001 - no browser installed
        pytest.skip(f"no Chromium: {e}")
    try:
        page = browser.new_page()
        page.set_content(MONTH_PAGE.replace('class="job hidden"', 'class="job hidden" style="display:none"'))
        items = page.evaluate(hnhiring.ITEMS_JS)
        structure = page.evaluate(hnhiring.STRUCTURE_JS)
    finally:
        browser.close()
        pw.stop()
    assert [i["first"] for i in items] == [i["first"] for i in ITEMS]
    assert [i["when"] for i in items] == [i["when"] for i in ITEMS]
    assert items[1]["hidden"] and "\n" in items[1]["text"] and "Go and Postgres." in items[1]["text"]
    assert all("someuser" not in i["text"] for i in items)
    assert items[0]["links"] == ["https://jobs.lever.co/acme/1"]
    assert len(structure) == 3 and structure[0]["children"][0]["children"][0]["cls"] == "user green"


class FakePage:
    """A browser tab: `routes` maps URL substrings to (status, title, html, items_or_links)."""

    def __init__(self, routes, clears_after=None):
        self.routes, self.url, self.visited = routes, "", []
        self.clears_after, self.polls = clears_after, 0

    def _r(self):
        return next(v for k, v in sorted(self.routes.items(), key=lambda kv: -len(kv[0])) if k in self.url)

    def goto(self, url, **kw):
        self.url = url
        self.visited.append(url)

        class R:
            status = self._r()[0]
        return R()

    def title(self):
        if self.clears_after is not None and "Establishing" in self._r()[1]:
            self.polls += 1
            if self.polls > self.clears_after:
                self.routes = {k: (200, "HNHIRING", "", v[3]) for k, v in self.routes.items()}
        return self._r()[1]

    def content(self):
        return self._r()[2]

    def evaluate(self, js):
        return self._r()[3]

    def query_selector(self, sel):
        return object() if self._r()[3] else None

    def wait_for_selector(self, sel, **kw):
        pass

    def wait_for_timeout(self, ms):
        pass


@pytest.fixture
def browser(monkeypatch):
    """Swap br.Session for one that hands out a given FakePage; no Chromium launched."""
    from elastic_match.sources import _browser as br
    monkeypatch.setattr(br, "POLL", 0)
    monkeypatch.setattr(br, "settings", lambda: br.DEFAULTS | {"challenge_wait_s": 0.05})
    holder = {}

    class Sess:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            class Ctx:
                def new_page(_):
                    return holder["page"]
            self.context = Ctx()
            return self

        def __exit__(self, *exc):
            return False
    monkeypatch.setattr(br, "Session", Sess)
    monkeypatch.setattr(hnhiring, "RETRY_WAIT", 0)
    return holder


SHIELD = (403, "Establishing a secure connection ...", BUNNY_SHIELD, [])


def test_browser_fetch_reads_newest_month(conn, browser):
    browser["page"] = page = FakePage({"hnhiring.com": (200, "HNHIRING", "", HOME_LINKS),
                                       "/december-2026": (200, "Dec", "", ITEMS)})
    out = hnhiring.fetch(P, None, conn=conn, run_id="r")
    assert page.visited == ["https://hnhiring.com", "https://hnhiring.com/december-2026"]
    assert (out["fetched"], out["kept"]) == (3, 3)
    assert "month december-2026, 4 items" in out["notes"]
    urls = {r[0] for r in conn.execute("SELECT url FROM posts WHERE source = 'hnhiring'")}
    assert "https://hnhiring.com/december-2026#acme-software-engineer" in urls


def test_browser_shield_that_clears_goes_on(conn, browser):
    browser["page"] = FakePage({"hnhiring.com": (*SHIELD[:3], HOME_LINKS),
                                "/december-2026": (200, "Dec", "", ITEMS)}, clears_after=1)
    assert hnhiring.fetch(P, None, conn=conn, run_id="r")["kept"] == 3


def test_browser_shield_not_cleared_is_blocked(conn, browser):
    browser["page"] = page = FakePage({"hnhiring.com": SHIELD})
    with pytest.raises(Blocked, match="Bunny Shield check on the homepage did not clear"):
        hnhiring.fetch(P, None, conn=conn, run_id="r")
    assert page.visited == ["https://hnhiring.com"]   # no context: the fresh tab couldn't open


def test_browser_403_without_shield_is_blocked(conn, browser):
    browser["page"] = page = FakePage({"hnhiring.com": (429, "Too many", "<html></html>", [])})
    with pytest.raises(Blocked, match="429"):
        hnhiring.fetch(P, None, conn=conn, run_id="r")
    assert page.visited == ["https://hnhiring.com"]


def test_browser_no_month_link_is_schema_changed(conn, browser):
    from elastic_match.sources import SchemaChanged
    browser["page"] = FakePage({"hnhiring.com": (200, "HNHIRING", "", ["/about"])})
    with pytest.raises(SchemaChanged):
        hnhiring.fetch(P, None, conn=conn, run_id="r")


# The real, loaded pages carry the shield script too (probe run 2 stopped on that false positive).
REAL_HOME = ('<html><head><title>All Jobs From Hacker News \'Who is Hiring?\' Posts | HNHIRING</title>'
             '<script src="/.bunny-shield/assets/shield-challenge.js"></script></head>'
             '<body><a href="/december-2026">December 2026</a></body></html>')


def test_is_challenge_by_title_only():
    assert hnhiring.is_challenge("Establishing a secure connection ...")
    assert not hnhiring.is_challenge("All Jobs From Hacker News 'Who is Hiring?' Posts | HNHIRING")


def test_real_page_with_shield_script_is_not_a_check(conn, browser, monkeypatch):
    from elastic_match.sources import _browser as br
    waits = []
    monkeypatch.setattr(br, "wait_for_owner", lambda *a: waits.append(a) or False)
    browser["page"] = page = FakePage({"hnhiring.com": (200, "HNHIRING", REAL_HOME, HOME_LINKS),
                                       "/december-2026": (200, "Dec", REAL_HOME, ITEMS)})
    assert hnhiring.fetch(P, None, conn=conn, run_id="r")["kept"] == 3
    assert waits == [] and len(page.visited) == 2


def test_403_page_with_real_content_is_read(conn, browser):
    browser["page"] = FakePage({"hnhiring.com": (403, "HNHIRING", REAL_HOME, HOME_LINKS),
                                "/december-2026": (403, "Dec", "", ITEMS)})
    assert hnhiring.fetch(P, None, conn=conn, run_id="r")["kept"] == 3


def test_403_month_page_without_jobs_is_blocked(conn, browser):
    browser["page"] = FakePage({"hnhiring.com": (200, "HNHIRING", REAL_HOME, HOME_LINKS),
                                "/december-2026": (403, "Dec", "", [])})
    with pytest.raises(Blocked, match="403"):
        hnhiring.fetch(P, None, conn=conn, run_id="r")


# --- dates and seeker posts as the 2026-12-13 run saw them --------------------------------------------

@pytest.mark.parametrize("text,want", [
    ("2026-12-11", "2026-12-11"), (" 2026-12-12 ", "2026-12-12"), ("about 16 hours ago", "2026-05-04"),
    ("Dec 11, 2026", "2026-12-11"), ("11 December 2026", "2026-12-11"), ("yesterday", "2026-05-03"),
])
def test_absolute_and_relative_dates(text, want):
    assert hnhiring.parse_relative_time(text, ANCHOR) == want


@pytest.mark.parametrize("first,text,want", [
    ("Location: Pune, India (UTC+5:30)\nRemote: Yes — seeking a paid frontend internship", "", True),
    ("CONTACT: someone@example.com. Remote (China), comfortable overlapping US East Coast", "", True),
    ("SEEKING | Work | Anywhere", "", True),
    ("Remote: yes, seeking a backend role", "", True),
    ("Full-stack developer, 5 years", "Location: Berlin\nRemote: Yes\nWilling to relocate: No\nTechnologies: Go", True),
    ("Acme | Software Engineer | REMOTE (Canada)", "Location: Vancouver\nRemote: Yes", False),
    ("Acme | seeking a senior engineer | Remote", "", False),
    ("AgentHub | Customer Support Specialist | REMOTE (US only)", "", False),
])
def test_is_seeker(first, text, want):
    assert hnhiring.is_seeker(first, text) is want


def test_seekers_skipped_and_counted(conn, browser):
    items = [*ITEMS,
             {"cls": "job", "has_body": True, "has_user": True, "when": "2026-12-11",
              "first": "Location: Pune, India (UTC+5:30)\nRemote: Yes — seeking a paid frontend internship",
              "text": "Location: Pune, India\nRemote: Yes", "links": []},
             {"cls": "job", "has_body": True, "has_user": True, "when": "2026-12-11",
              "first": "CONTACT: someone@example.com. Remote (China)", "text": "x", "links": []}]
    skipped = {}
    got = hnhiring.posts_from_items(items, "https://hnhiring.com/december-2026", ANCHOR, skipped)
    assert [p["company"] for p in got] == ["Acme", "Hidden Co", "Bold"]
    assert skipped == {"seeker": 3}            # the SEEKING post in ITEMS plus the two template posts
    browser["page"] = FakePage({"hnhiring.com": (200, "HNHIRING", "", HOME_LINKS),
                                "/december-2026": (200, "Dec", "", items)})
    out = hnhiring.fetch(P, None, conn=conn, run_id="r")
    assert out["kept"] == 3 and "3 seeker skipped" in out["notes"]


def test_dated_posts_skip_past_the_cutoff(conn, browser):
    today = datetime.now(timezone.utc).date()
    items = [dict(ITEMS[0], when="about 16 hours ago"),
             dict(ITEMS[1], when=(today - timedelta(days=2)).isoformat()),
             dict(ITEMS[3], when=(today - timedelta(days=20)).isoformat())]
    browser["page"] = FakePage({"hnhiring.com": (200, "HNHIRING", "", HOME_LINKS),
                                "/december-2026": (200, "Dec", "", items)})
    out = hnhiring.fetch(P, (today - timedelta(days=7)).isoformat(), conn=conn, run_id="r")
    assert (out["fetched"], out["kept"]) == (2, 2)
    dates = sorted(r[0] for r in conn.execute("SELECT posted_at FROM posts WHERE source = 'hnhiring'"))
    assert dates == [(today - timedelta(days=2)).isoformat(), today.isoformat()]


def test_structure_dump_has_no_usernames_or_emails():
    sync_api = pytest.importorskip("playwright.sync_api")
    try:
        pw = sync_api.sync_playwright().start()
        browser = pw.chromium.launch()
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"no Chromium: {e}")
    try:
        page = browser.new_page()
        page.set_content(MONTH_PAGE.replace("Python. Apply:", "Mail jobs@acme.example. Apply:"))
        dump = str(page.evaluate(hnhiring.STRUCTURE_JS))
    finally:
        browser.close()
        pw.stop()
    assert "someuser" not in dump and "@" not in dump and "<user>" in dump and "<email>" in dump


# --- Bunny Shield: wait for it to clear on its own, then one fresh-tab retry (owner, 2026-12-13) -------

class TabbedPage(FakePage):
    """A tab whose context opens `fresh` (another FakePage) once."""

    def __init__(self, routes, fresh=None, **kw):
        super().__init__(routes, **kw)
        self.fresh, self.opened, self.closed = fresh, 0, False

    @property
    def context(self):
        outer = self

        class Ctx:
            def new_page(_):
                outer.opened += 1
                return outer.fresh
        return Ctx()

    def close(self):
        self.closed = True


def test_shield_that_stays_gets_one_fresh_tab_then_blocked(conn, browser, monkeypatch):
    from elastic_match.sources import _browser as br
    monkeypatch.setattr(br, "wait_for_owner", lambda *a: pytest.fail("the owner is never asked"))
    fresh = TabbedPage({"hnhiring.com": SHIELD})
    browser["page"] = page = TabbedPage({"hnhiring.com": SHIELD}, fresh=fresh)
    with pytest.raises(Blocked, match="did not clear"):
        hnhiring.fetch(P, None, conn=conn, run_id="r")
    assert (page.visited, fresh.visited, page.opened, fresh.opened) == (
        ["https://hnhiring.com"], ["https://hnhiring.com"], 1, 0)   # one retry, never a second
    assert fresh.closed


def test_shield_cleared_in_fresh_tab_goes_on_there(conn, browser):
    fresh = TabbedPage({"hnhiring.com": (200, "HNHIRING", "", HOME_LINKS),
                        "/december-2026": (200, "Dec", "", ITEMS)})
    browser["page"] = page = TabbedPage({"hnhiring.com": SHIELD}, fresh=fresh)
    assert hnhiring.fetch(P, None, conn=conn, run_id="r")["kept"] == 3
    assert page.closed and fresh.visited == ["https://hnhiring.com", "https://hnhiring.com/december-2026"]
