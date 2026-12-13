"""Glassdoor fetcher: paging, the dropped-location retry, and block handling (offline, stubbed pages).

Every test counts navigations (`visited` on the fake pages, plus fresh tabs opened) so a change that makes
the fetcher request more than it should fails here first.
"""
import pytest

from elastic_match import db
from elastic_match.search_map import load
from elastic_match.sources import Blocked
from elastic_match.sources import _browser as br
from elastic_match.sources import glassdoor

P = load("tech-vancouver")
F = br.Filters
DESC = '<div data-test="jobDescriptionContent">Build services in Go and Python, 3+ years</div>'


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "LOGS", tmp_path / "logs")
    for name in ("DELAY", "JITTER", "PAGE_DELAY", "RETRY_WAIT"):
        monkeypatch.setattr(glassdoor, name, 0)
    monkeypatch.setattr(br, "POLL", 0)
    c = db.connect(tmp_path / "t.db")
    yield c
    c.close()


class FakeTimeout(Exception):
    pass


@pytest.fixture(autouse=True)
def fake_pw(monkeypatch):
    import playwright.sync_api as api
    monkeypatch.setattr(api, "TimeoutError", FakeTimeout)


class Keyboard:
    def press(self, key):
        pass


class Page:
    """Serves HTML by URL substring (first matching key wins). `status` maps a URL substring to an HTTP
    status; `fresh_routes` is what a new tab of the same window serves (the retry)."""

    def __init__(self, routes, *, status=None, titles=None, fresh_routes=None):
        self.routes, self.status, self.titles = routes, status or {}, titles or {}
        self.fresh_routes = fresh_routes
        self.url, self.visited, self.tabs, self.keyboard, self.closed = "", [], [], Keyboard(), False

    def goto(self, url, **kw):
        self.url = url
        self.visited.append(url)
        code = next((v for k, v in self.status.items() if k in url), None)
        return type("Resp", (), {"status": code})() if code else None

    @property
    def context(self):
        outer = self

        class Ctx:
            def new_page(self):
                tab = Page(outer.fresh_routes if outer.fresh_routes is not None else outer.routes,
                           status=outer.status, titles=outer.titles)
                outer.tabs.append(tab)
                return tab
        return Ctx()

    def close(self):
        self.closed = True

    def reload(self, **kw):
        return None

    def _key(self, table):
        return next((k for k in table if k in self.url), None)

    def content(self):
        v = self.routes.get(self._key(self.routes), "<html><body></body></html>")
        return v() if callable(v) else v

    def title(self):
        v = self.titles.get(self._key(self.titles), "Jobs")
        return v() if callable(v) else v

    def wait_for_selector(self, sel, **kw):
        if br.soup(self.content()).select_one(sel) is None:
            raise FakeTimeout(sel)

    def wait_for_timeout(self, ms):
        pass

    def query_selector(self, sel):
        return None

    def locator(self, sel):
        class L:
            first = property(lambda s: s)

            def is_visible(self):
                return False
        return L()


def card(jl, title="Software Engineer", company="Acme", loc="Vancouver, BC"):
    return (f'<li data-test="jobListing"><a data-test="job-title" href="/job-listing/x-JV_{jl}.htm?jl={jl}&src=GD">'
            f'{title}</a><span data-test="employer-name">{company}</span><div data-test="emp-location">{loc}</div>'
            f'<div data-test="job-age-label">2 days ago</div></li>')


def results(*ids, **kw):
    return f'<html><body><ul>{"".join(card(i, **kw) for i in ids)}</ul></body></html>'


def details(*ids):
    return {f"jl={i}": DESC for i in ids}


def saved(conn):
    return {r["source_job_id"]: dict(r) for r in conn.execute("SELECT * FROM posts WHERE source = 'glassdoor'")}


def run(sp, dp, conn, f=None, signed_in=False, term="software engineer"):
    t = br.Tally(conn, "glassdoor")
    glassdoor._search(sp, dp, term, f or F(location="Vancouver, BC"), P, t, "r", signed_in=signed_in)
    return t


def page_params(urls):
    return [u.split("&p=")[1] if "&p=" in u else "1" for u in urls]


# --- paging ----------------------------------------------------------------------------------------

def test_pages_by_url_until_a_page_has_no_new_jobs(conn):
    """Page 3 repeats page 2's cards: paging stops there, whatever a pager would say."""
    sp = Page({"p=2": results("3", "4"), "p=3": results("3", "4"), "jobs.htm": results("1", "2")})
    dp = Page(details(1, 2, 3, 4))
    t = run(sp, dp, conn, signed_in=True)                  # signed in: up to 10 pages allowed
    assert page_params(sp.visited) == ["1", "2", "3"]      # 3 navigations, no page 4
    assert len(dp.visited) == 4 and set(saved(conn)) == {"1", "2", "3", "4"} and t.kept == 4
    assert "page 3 had no new jobs" in t.result()["notes"]


def test_site_ignoring_p_costs_one_extra_page(conn):
    """If Glassdoor serves page 1 again for p=2, the search stops after 2 navigations and saves 2 posts once."""
    sp = Page({"jobs.htm": results("1", "2")})
    dp = Page(details(1, 2))
    t = run(sp, dp, conn)
    assert len(sp.visited) == 2 and len(dp.visited) == 2 and t.kept == 2 and t.fetched == 2


def test_cards_repeated_across_pages_are_read_once(conn):
    sp = Page({"p=2": results("2", "3"), "p=3": results(), "jobs.htm": results("1", "2")})
    dp = Page(details(1, 2, 3))
    t = run(sp, dp, conn)
    assert t.fetched == 3 and t.kept == 3 and len(dp.visited) == 3
    assert page_params(sp.visited) == ["1", "2", "3"]      # p=3 empty: stop


def test_signed_out_stops_at_three_pages(conn):
    sp = Page({f"p={n}": results(str(10 * n), str(10 * n + 1)) for n in range(2, 6)} | {"jobs.htm": results("1")})
    t = run(sp, Page({}), conn)
    assert page_params(sp.visited) == ["1", "2", "3"] and t.kept == 5


def test_max_results_stops_paging_and_detail_requests(conn):
    sp = Page({"p=2": results("9"), "jobs.htm": results("1", "2", "3", "4")})
    dp = Page(details(1, 2, 3, 4))
    t = run(sp, dp, conn, f=F(location="Vancouver, BC", max_results=2))
    assert len(sp.visited) == 1 and len(dp.visited) == 2 and t.kept == 2


def test_no_pager_needed(conn):
    """No `pagination-next` anywhere (the newer UI): page 2 is still read."""
    sp = Page({"p=2": results("2"), "p=3": results(), "jobs.htm": results("1")})
    t = run(sp, Page({}), conn)
    assert t.kept == 2 and "pagination-next" not in sp.routes["jobs.htm"]


# --- dropped location ------------------------------------------------------------------------------

def test_dropped_location_stays_dropped_on_later_pages(conn):
    sp = Page({"locKeyword": "<html><body>no results</body></html>",
               "p=2": results("2"), "p=3": results(), "jobs.htm": results("1")})
    t = run(sp, Page({}), conn, f=F(location="Nowhere"))
    assert ["locKeyword" in u for u in sp.visited] == [True, False, False, False]
    assert page_params(sp.visited) == ["1", "1", "2", "3"]   # 1 failed + 3 pages without the location
    assert t.kept == 2 and "searched without the location" in t.result()["notes"]


def test_empty_later_page_is_the_end_not_a_dropped_location(conn):
    sp = Page({"p=2": "<html><body>no results</body></html>", "jobs.htm": results("1")})
    t = run(sp, Page({}), conn)
    assert len(sp.visited) == 2 and all("locKeyword" in u for u in sp.visited) and t.kept == 1
    assert "without the location" not in t.result()["notes"]


def test_no_location_no_retry(conn):
    sp = Page({"jobs.htm": "<html><body>no results</body></html>"})
    run(sp, Page({}), conn, f=F())
    assert len(sp.visited) == 1


# --- blocks (same rules as linkedin after its probe) ------------------------------------------------

def test_results_page_429_with_listings_is_read(conn):
    sp = Page({"p=2": results("1"), "jobs.htm": results("1")}, status={"jobs.htm": 429})
    t = run(sp, Page({}), conn)
    assert t.kept == 1 and not sp.tabs and len(sp.visited) == 2   # page 2 repeats page 1: stop


def test_walled_results_page_is_retried_once_in_a_fresh_tab(conn):
    sp = Page({"jobs.htm": "<html><body>home</body></html>"}, status={"jobs.htm": 429},
              fresh_routes={"p=2": results("1"), "jobs.htm": results("1")})
    t = run(sp, Page({}), conn, f=F())
    assert t.kept == 1 and all(tab.closed for tab in sp.tabs) and len(sp.visited) == 2
    assert len(sp.tabs) == 2                    # page 1 walled -> 1 retry; page 2 walled -> 1 retry (no new jobs: end)
    assert all(len(tab.visited) == 1 for tab in sp.tabs)


def test_results_page_429_without_listings_after_the_retry_is_walled(conn):
    """Behind a 403/429, "no listings" can't be told from a wall, even on a later page: stop."""
    sp = Page({"p=2": results(), "jobs.htm": results("1")}, status={"jobs.htm": 429})
    with pytest.raises(Blocked, match="429"):
        run(sp, Page({}), conn)
    assert len(sp.visited) == 2 and len(sp.tabs) == 1 and len(saved(conn)) == 1


def test_walled_results_page_twice_stops_blocked(conn):
    sp = Page({"jobs.htm": "<html><body>home</body></html>"}, status={"jobs.htm": 403})
    with pytest.raises(Blocked, match="403"):
        run(sp, Page({}), conn)
    assert len(sp.visited) == 1 and len(sp.tabs) == 1      # no location retry after a wall: stop


def test_job_page_429_with_the_posting_is_read(conn):
    sp = Page({"p=2": results(), "jobs.htm": results("1", "2")})
    dp = Page(details(1, 2), status={"jl=": 429})
    run(sp, dp, conn)
    got = saved(conn)
    assert len(dp.visited) == 2 and not dp.tabs and all(p["description_text"].startswith("Build") for p in got.values())


def test_walled_job_page_is_retried_once_then_the_page_is_saved_and_the_run_stops(conn):
    sp = Page({"p=2": results("9"), "jobs.htm": results("1", "2", "3")})
    dp = Page({}, status={"jl=": 429}, fresh_routes=details(1))   # job 1's retry works; job 2's does not
    t = br.Tally(conn, "glassdoor")
    with pytest.raises(Blocked, match="429"):
        glassdoor._search(sp, dp, "software engineer", F(location="Vancouver, BC"), P, t, "r", signed_in=False)
    got = saved(conn)
    assert set(got) == {"1", "2", "3"}                     # the rest of the page kept, from the cards
    assert got["1"]["description_text"].startswith("Build")
    assert got["2"]["description_text"] is None and got["3"]["description_text"] is None
    assert len(dp.visited) == 2 and len(dp.tabs) == 2      # job 3 never requested; one retry per walled page
    assert len(sp.visited) == 1                            # no page 2 after the block


def test_cloudflare_on_results_page_waits_for_the_owner(conn, monkeypatch):
    cleared = []
    titles = {"jobs.htm": lambda: "Jobs" if cleared else "Just a moment..."}
    sp = Page({"p=2": results("1"), "jobs.htm": results("1")}, status={"jobs.htm": 403}, titles=titles)

    def owner(page, blocked, src, what):
        cleared.append(what)
        return True
    monkeypatch.setattr(br, "wait_for_owner", owner)
    t = run(sp, Page({}), conn)
    assert cleared == ["Cloudflare check on a results page"] and t.kept == 1 and not sp.tabs


def test_cloudflare_not_cleared_stops(conn, monkeypatch):
    sp = Page({"jobs.htm": results("1")}, titles={"jobs.htm": "Just a moment..."})
    monkeypatch.setattr(br, "wait_for_owner", lambda *a: False)
    with pytest.raises(Blocked, match="Cloudflare"):
        run(sp, Page({}), conn)
    assert len(sp.visited) == 1 and not saved(conn)


def test_job_seen_in_an_earlier_search_gets_no_second_job_page(conn):
    sp = Page({"p=2": results(), "jobs.htm": results("1")})
    dp = Page(details(1))
    t = br.Tally(conn, "glassdoor")
    for term in ("software engineer", "software developer"):
        glassdoor._search(sp, dp, term, F(location="Vancouver, BC"), P, t, "r", signed_in=False)
    assert len(dp.visited) == 1 and t.kept == 2


def test_no_user_agent_override():
    assert glassdoor.UA is None
