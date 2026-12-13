"""Indeed fetcher, offline: host routing, the side panel and job-page description, and block handling."""
import pytest

from elastic_match import db
from elastic_match.search_map import load
from elastic_match.sources import Blocked
from elastic_match.sources import _browser as br
from elastic_match.sources import indeed

P = load("tech-vancouver")
F = br.Filters


class FakeTimeout(Exception):
    pass


@pytest.fixture
def conn(tmp_path, monkeypatch):
    import playwright.sync_api as api
    monkeypatch.setattr(api, "TimeoutError", FakeTimeout)
    monkeypatch.setattr(db, "LOGS", tmp_path / "logs")
    for name, v in (("DELAY", 0), ("RETRY_WAIT", 0), ("PANEL_WAIT", 0)):
        monkeypatch.setattr(indeed, name, v)
    monkeypatch.setattr(br, "POLL", 0)
    c = db.connect(tmp_path / "t.db")
    yield c
    c.close()


def posts(conn):
    return {r["source_job_id"]: dict(r) for r in conn.execute("SELECT * FROM posts WHERE source = 'indeed'")}


# --- host routing ----------------------------------------------------------------------------------

@pytest.mark.parametrize("loc,want", [
    ("Vancouver, BC", ("ca.indeed.com", "Vancouver, BC")),
    ("BC", ("ca.indeed.com", "BC")),
    ("Ontario", ("ca.indeed.com", "Ontario")),
    ("Toronto, ON", ("ca.indeed.com", "Toronto, ON")),
    ("Montréal, Québec", ("ca.indeed.com", "Montréal, Québec")),
    ("Vancouver, British Columbia, Canada", ("ca.indeed.com", "Vancouver, British Columbia, Canada")),
    ("Vancouver BC", ("ca.indeed.com", "Vancouver BC")),
    ("Seattle, WA", ("www.indeed.com", "Seattle, WA")),
    ("Austin, Texas", ("www.indeed.com", "Austin, Texas")),
    ("Ontario, CA", ("www.indeed.com", "Ontario, CA")),      # the last part wins: CA is California
    ("Canada", ("ca.indeed.com", None)),
    ("  canada ", ("ca.indeed.com", None)),
    ("London, United Kingdom", ("uk.indeed.com", "London, United Kingdom")),
    ("Remote", ("www.indeed.com", "Remote")),
    ("Atlantis", ("www.indeed.com", "Atlantis")),
    ("Vancouver", ("www.indeed.com", "Vancouver")),
    (None, ("www.indeed.com", None)),
    ("", ("www.indeed.com", None)),
])
def test_resolve_host_and_location(loc, want):
    assert indeed.resolve_host_and_location(loc) == want


def test_profile_searches_route_to_ca():
    urls = [indeed.build_search_url(t, f, 0) for t, f in br.searches(P, "indeed", None)]
    city = [u for u in urls if "l=Vancouver%2C+BC" in u]
    remote = [u for u in urls if "remotejob=1" in u]
    assert city and remote and all(u.startswith("https://ca.indeed.com/jobs?") for u in urls)
    assert all("l=" not in u for u in remote)


# --- fakes -----------------------------------------------------------------------------------------

def card(jk, title="Software Developer", company="Acme", loc="Vancouver, BC"):
    return (f'<li><div><h2 class="jobTitle"><a data-jk="{jk}" href="/rc/clk?jk={jk}">'
            f'<span id="jobTitle-{jk}">{title}</span></a></h2>'
            f'<span data-testid="company-name">{company}</span><div data-testid="text-location">{loc}</div>'
            f'<span data-testid="myJobsStateDate"><span>Posted</span>3 days ago</span></div></li>')


def results(*cards):
    return f'<html><body><div id="mosaic-provider-jobcards"><ul>{"".join(cards)}</ul></div></body></html>'


# Indeed's React Native Web job page (ca.indeed.com/viewjob, probe 2026-12-13), trimmed: generated
# css-*/r-* classes, a heading, the description in .simple-job-description-html, and no #jobDescriptionText.
def job_html(text):
    return ('<html><body><div data-testid="viewjob-main-content" class="css-g5y9jx r-13awgt0">'
            '<div class="css-g5y9jx"><h1 class="css-1qaijid">Software Developer</h1>'
            '<div class="css-g5y9jx"><span>$90,000–$120,000 a year</span><span>Full-time</span></div></div>'
            '<h4 data-testid="vj-job-description-heading" class="css-1qaijid r-1xnzce8">Full job description</h4>'
            '<div class="css-g5y9jx r-1udh08x"><div class="react-native-html-content simple-job-description-html">'
            f'<p>{text}</p></div></div>'
            '<div data-testid="vj-rcv-flag-sentinel-jobDescriptionSeen"></div></div></body></html>')


def old_job_html(text):
    return f'<html><body><div id="jobDescriptionText"><p>{text}</p></div></body></html>'


class Resp:
    def __init__(self, status):
        self.status = status


class El:
    def __init__(self, page, jk=None, text=""):
        self.page, self.jk, self.text = page, jk, text

    def click(self, timeout=None):
        self.page.clicks.append(self.jk)
        self.page.on_click(self.jk)

    def inner_text(self):
        return self.text


class Keyboard:
    def press(self, key):
        pass


class Page:
    """Serves HTML by URL substring (`routes`), with a status per route (`statuses`, default 200).
    A results page has a side panel: `panel` maps jk -> the text shown after its card is clicked
    (missing jk: the panel keeps what it had); `vjk` puts vjk=<jk> in the URL on a click."""

    def __init__(self, routes, statuses=None, panel=None, preselected="", vjk=True, tabs=None):
        self.routes, self.statuses = routes, statuses or {}
        self.panel, self.panel_text, self.vjk = panel or {}, preselected, vjk
        self.url, self.visited, self.clicks, self.keyboard = "", [], [], Keyboard()
        self.tabs = tabs if tabs is not None else []   # every page opened from this window, shared

    def goto(self, url, **kw):
        self.url = url
        self.visited.append(url)
        return Resp(next((s for k, s in self.statuses.items() if k in url), 200))

    @property
    def context(self):
        outer = self

        class Ctx:
            def new_page(self):
                tab = Page(outer.routes, outer.statuses, outer.panel, "", outer.vjk, outer.tabs)
                outer.tabs.append(tab)
                return tab
        return Ctx()

    @property
    def frames(self):
        return [self]

    def close(self):
        self.closed = True

    def content(self):
        v = next((v for k, v in self.routes.items() if k in self.url), "<html></html>")
        return v() if callable(v) else v

    def title(self):
        return "Jobs"

    def wait_for_selector(self, sel, **kw):
        if br.soup(self.content()).select_one(sel) is None:
            raise FakeTimeout(sel)

    def wait_for_timeout(self, ms):
        pass

    def query_selector(self, sel):
        if sel in indeed.DESCRIPTION_SELECTORS:
            if "/viewjob" in self.url:
                el = br.soup(self.content()).select_one(sel)
                return El(self, text=el.get_text("\n")) if el is not None else None
            # the side panel uses the new layout's markup
            return El(self, text=self.panel_text) if self.panel_text and sel == indeed.DESCRIPTION_SELECTORS[0] else None
        if sel.startswith("a[data-jk="):
            return El(self, jk=sel.split('"')[1]) if br.soup(self.content()).select_one(sel) else None
        return None

    def evaluate(self, js):
        """VISIBILITY_JS: every card link on the page is visible unless listed in `hidden` (jk -> why)."""
        assert js == indeed.VISIBILITY_JS
        hidden = getattr(self, "hidden", {})
        return {a["data-jk"]: hidden.get(a["data-jk"], "") for a in br.soup(self.content()).select("a[data-jk]")}

    def on_click(self, jk):
        self.panel_text = self.panel.get(jk, self.panel_text)
        if self.vjk:
            self.url = self.url.split("&vjk=")[0] + f"&vjk={jk}"

    def job_pages(self):
        return [u for t in self.tabs for u in t.visited if "/viewjob" in u]


def search(conn, sp, f=None):
    t = br.Tally(conn, "indeed")
    indeed._search(sp, "software developer", f or F(location="Vancouver, BC"), P, t, "r", signed_in=False)
    return t


# --- descriptions ----------------------------------------------------------------------------------

def test_panel_description_is_read_after_the_click(conn):
    sp = Page({"start=0": results(card("a1"), card("a2", title="Barista"))}, panel={"a1": "Build APIs"})
    t = search(conn, sp)
    assert (t.fetched, t.kept) == (2, 1) and sp.clicks == ["a1"]
    assert sp.visited[0].startswith("https://ca.indeed.com/jobs?")
    p = posts(conn)["a1"]
    assert p["description_text"] == "Build APIs" and p["url"] == "https://www.indeed.com/viewjob?jk=a1"
    assert sp.job_pages() == []                                  # no job page needed


def test_a_preselected_panel_that_does_not_change_is_not_taken(conn):
    """Indeed preselects a job; if the click changes neither the URL nor the panel, its text may be another job's."""
    sp = Page({"start=0": results(card("a1")), "viewjob?jk=a1": job_html("The real one")},
              preselected="Someone else's job", vjk=False)
    search(conn, sp)
    assert posts(conn)["a1"]["description_text"] == "The real one"
    assert sp.job_pages() == ["https://ca.indeed.com/viewjob?jk=a1"]


def test_the_previous_jobs_panel_is_not_taken_even_with_vjk_in_the_url(conn):
    """Indeed may put vjk=<jk> in the URL before the panel reloads: the old text is still another job's."""
    sp = Page({"start=0": results(card("a1"), card("a2")), "viewjob?jk=a2": job_html("Second job")},
              panel={"a1": "First job"})
    search(conn, sp)
    saved = posts(conn)
    assert saved["a1"]["description_text"] == "First job" and saved["a2"]["description_text"] == "Second job"
    assert sp.job_pages() == ["https://ca.indeed.com/viewjob?jk=a2"]


def test_a_panel_already_on_this_job_is_read(conn):
    sp = Page({"start=0": results(card("a1"))}, preselected="Build APIs")
    real_goto = sp.goto
    sp.goto = lambda url, **kw: (real_goto(url, **kw), setattr(sp, "url", url + "&vjk=a1"), Resp(200))[2]
    search(conn, sp)
    assert posts(conn)["a1"]["description_text"] == "Build APIs" and sp.job_pages() == []


def test_empty_panel_falls_back_to_the_job_page_on_the_search_host(conn):
    sp = Page({"start=0": results(card("a1")), "viewjob?jk=a1": job_html("From the job page")})
    search(conn, sp)
    assert posts(conn)["a1"]["description_text"] == "From the job page"
    assert sp.clicks == ["a1"] and sp.job_pages() == ["https://ca.indeed.com/viewjob?jk=a1"]


def test_clicks_stop_after_three_empty_panels(conn):
    jks = [f"j{i}" for i in range(5)]
    sp = Page({"start=0": results(*map(card, jks)), **{f"viewjob?jk={j}": job_html(j) for j in jks}})
    search(conn, sp)
    assert len(sp.clicks) == indeed.PANEL_GIVE_UP == 3
    assert len(sp.job_pages()) == 5 and all(p["description_text"] for p in posts(conn).values())


def test_a_job_with_a_description_from_earlier_is_not_read_again(conn):
    sp = Page({"start=0": results(card("a1"))}, panel={"a1": "Build APIs"})
    search(conn, sp)
    search(conn, sp)
    assert sp.clicks == ["a1"]


# --- blocks ----------------------------------------------------------------------------------------

def test_job_page_429_with_the_description_is_read(conn):
    sp = Page({"start=0": results(card("a1")), "viewjob": job_html("Behind a 429")}, statuses={"viewjob": 429})
    search(conn, sp)
    assert posts(conn)["a1"]["description_text"] == "Behind a 429"


def test_walled_job_page_retries_once_then_saves_the_page_and_stops(conn):
    sp = Page({"start=0": results(card("a1"), card("a2"), card("a3"))}, statuses={"viewjob": 429})
    with pytest.raises(Blocked, match="429"):
        search(conn, sp)
    assert sp.job_pages() == ["https://ca.indeed.com/viewjob?jk=a1"] * 2   # the request and one retry
    assert sp.clicks == ["a1"]                                              # nothing more after the block
    saved = posts(conn)
    assert len(saved) == 3 and all(p["description_text"] is None for p in saved.values())


def test_results_page_429_with_cards_is_read(conn):
    sp = Page({"start=0": results(card("a1"))}, statuses={"start=0": 429}, panel={"a1": "Build APIs"})
    t = search(conn, sp)
    assert t.kept == 1 and len(sp.visited) == 1 and posts(conn)["a1"]["description_text"] == "Build APIs"


def test_walled_results_page_retries_once_then_stops(conn):
    sp = Page({}, statuses={"/jobs": 429})
    with pytest.raises(Blocked, match="429"):
        search(conn, sp)
    assert len(sp.visited) == 1 and [len(t.visited) for t in sp.tabs] == [1]


def test_walled_results_page_read_on_retry_is_clicked_in_the_retry_tab(conn):
    sp = Page({"start=0": results(card("a1"))}, panel={"a1": "Build APIs"})
    # the first tab is walled (429, redirected away); the retry tab gets the results
    sp.goto = lambda url, **kw: (sp.visited.append(url), setattr(sp, "url", "about:blank"), Resp(429))[2]
    t = search(conn, sp)
    retry = sp.tabs[0]
    assert t.kept == 1 and retry.clicks == ["a1"] and getattr(retry, "closed", False)
    assert "fresh tab" in t.result()["notes"]


# --- security checks: not the owner's to clear (owner's call, 2026-12-13) ------------------------------

CHECK = '<html><body><form id="challenge-form"></form></body></html>'


@pytest.fixture
def check_wait(monkeypatch):
    """Set challenge_wait_s; the owner is never asked."""
    def set_wait(s):
        base = br.settings()
        monkeypatch.setattr(br, "settings", lambda: base | {"challenge_wait_s": s})
    monkeypatch.setattr(br, "wait_for_owner", lambda *a, **k: pytest.fail("the owner was asked to clear a check"))
    return set_wait


def clears_after(n, then):
    """Content that is a security check for the first n reads, then `then`."""
    calls = []
    return lambda: CHECK if len(calls.append(1) or calls) <= n else then


def test_results_check_that_clears_on_its_own_is_read(conn, check_wait):
    check_wait(5)
    sp = Page({"start=0": clears_after(3, results(card("a1")))}, statuses={"start=0": 403}, panel={"a1": "Build"})
    t = search(conn, sp)
    assert t.kept == 1 and len(sp.visited) == 1 and sp.tabs == [] and sp.clicks == ["a1"]


def test_results_check_that_stays_gets_one_fresh_tab_retry(conn, check_wait):
    check_wait(0)
    sp = Page({}, panel={"a1": "Build"})
    sp.routes["start=0"] = lambda: CHECK if not sp.tabs else results(card("a1"))
    t = search(conn, sp)
    assert len(sp.tabs) == 1 and sp.tabs[0].clicks == ["a1"] and t.kept == 1
    assert "fresh tab" in t.result()["notes"]


def test_results_check_that_stays_after_the_retry_is_blocked(conn, check_wait):
    check_wait(0)
    sp = Page({"start=0": CHECK}, statuses={"start=0": 403})
    with pytest.raises(Blocked, match="security check on results page 0"):
        search(conn, sp)
    assert len(sp.visited) == 1 and [len(t.visited) for t in sp.tabs] == [1]   # one retry, no more
    assert posts(conn) == {}


def test_job_page_check_that_clears_on_its_own_is_read(conn, check_wait):
    check_wait(5)
    sp = Page({"start=0": results(card("a1")), "viewjob": clears_after(2, job_html("After the check"))},
              statuses={"viewjob": 403})
    search(conn, sp)
    assert posts(conn)["a1"]["description_text"] == "After the check" and len(sp.job_pages()) == 1


def test_job_page_check_that_stays_retries_once_then_stops_keeping_the_cards(conn, check_wait):
    check_wait(0)
    sp = Page({"start=0": results(card("a1"), card("a2")), "viewjob": CHECK}, statuses={"viewjob": 403})
    with pytest.raises(Blocked, match="security check on ca.indeed.com"):
        search(conn, sp)
    assert sp.job_pages() == ["https://ca.indeed.com/viewjob?jk=a1"] * 2   # the request and one retry
    assert sp.clicks == ["a1"] and set(posts(conn)) == {"a1", "a2"}
    assert all(p["description_text"] is None for p in posts(conn).values())


def test_challenge_detection():
    assert indeed.is_challenge("Just a moment...", "")
    assert indeed.is_challenge("Security Check - Indeed.com", "")
    assert indeed.is_challenge("Jobs", '<div id="challenge-stage"></div>')
    assert not indeed.is_challenge("Software Developer Jobs | Indeed", results(card("a1")))


def test_card_date_with_a_nested_label():
    assert indeed.extract_cards(results(card("a1")))[0]["posted_at"] is not None


# --- the React Native Web layout (probe 2026-12-13) -------------------------------------------------

def test_description_from_the_new_layout_only_the_description():
    html = job_html("Build APIs").replace("<p>Build APIs</p>", "<p>Build APIs</p><ul><li>Python</li></ul>")
    assert indeed.parse_inline_detail(html) == {"raw_text": "Build APIs\nPython"}   # no header, pay or heading


def test_description_from_the_old_layout_still_works():
    assert indeed.parse_inline_detail(old_job_html("Hi")) == {"raw_text": "Hi"}
    assert indeed.parse_inline_detail("<html><body><div data-testid='viewjob-main-content'>x</div></body></html>") \
        == {"raw_text": None}


def test_job_page_in_the_old_layout_is_read(conn):
    sp = Page({"start=0": results(card("a1")), "viewjob?jk=a1": old_job_html("Old layout")})
    search(conn, sp)
    assert posts(conn)["a1"]["description_text"] == "Old layout"


@pytest.mark.parametrize("inner,want_days", [
    ('<span data-testid="myJobsStateDate">Posted 3 days ago</span>', 3),
    ('<div data-testid="jobsearch-dateLabel">Just posted</div>', 0),
    ('<div class="css-g5y9jx r-1"><span>Posted</span><span>5 days ago</span></div>', 5),   # no testid: card text
    ('<div class="css-g5y9jx">Employer active 2 days ago</div>', None),               # not a posting date
    ('<div class="css-g5y9jx">30+ days ago</div>', None),
    ('', None),
])
def test_card_dates_tolerate_the_new_markup(inner, want_days):
    from datetime import datetime, timedelta, timezone
    html = results(card("a1").replace('<span data-testid="myJobsStateDate"><span>Posted</span>3 days ago</span>', inner))
    got = indeed.extract_cards(html)[0]["posted_at"]
    assert got == (None if want_days is None else (datetime.now(timezone.utc) - timedelta(days=want_days)).date().isoformat())


def test_card_pay_goes_to_comp_text(conn):
    paid = card("a1").replace("</div></li>", '<div data-testid="attribute_snippet_testid">$90,000–$120,000 a year</div>'
                                            '<div data-testid="attribute_snippet_testid">Full-time</div></div></li>')
    assert indeed.extract_cards(results(paid))[0]["pay"] == "$90,000–$120,000 a year"
    assert "pay" not in indeed.extract_cards(results(card("a2")))[0]
    sp = Page({"start=0": results(paid)}, panel={"a1": "Build APIs"})
    search(conn, sp)
    import json
    assert json.loads(posts(conn)["a1"]["extra"])["comp_text"] == "$90,000–$120,000 a year"


# --- hidden decoy cards (full probe 2026-12-13) -------------------------------------------------------

def test_hidden_decoy_card_is_skipped_no_click_no_request(conn):
    decoy = "abcdef0123456789"
    sp = Page({"start=0": results(card("a1"), card(decoy, company="Capgemini"), card("a2"))},
              panel={"a1": "First", "a2": "Second"})
    sp.hidden = {decoy: "display:none"}
    d = indeed._Details(sp)
    t = br.Tally(conn, "indeed")
    indeed._search(sp, "software developer", F(location="Vancouver, BC"), P, t, "r", False, d)
    assert decoy not in posts(conn) and set(posts(conn)) == {"a1", "a2"}
    assert sp.clicks == ["a1", "a2"] and sp.job_pages() == [] and t.fetched == 2
    assert d.hidden == 1 and "1 hidden cards skipped" in d.note()


def test_visible_cards():
    cards = [{"jk": "a"}, {"jk": "b"}, {"jk": "c"}]
    assert indeed.visible_cards(cards, {"a": "", "b": "zero-size"}) == ([{"jk": "a"}], [{"jk": "b"}, {"jk": "c"}])
    assert indeed.visible_cards(cards, None) == (cards, [])            # no reading: keep all


def test_a_job_page_block_on_the_last_kept_card_still_stops_the_run(conn):
    """The full probe's 403 was swallowed: max_results ended the page before the block was raised."""
    sp = Page({"start=0": results(card("a1"), card("a2"), card("a3"))}, statuses={"viewjob": 403})
    t = br.Tally(conn, "indeed")
    with pytest.raises(Blocked, match="403"):
        indeed._search(sp, "software developer", F(location="Vancouver, BC", max_results=1), P, t, "r", False)
    assert set(posts(conn)) == {"a1"}
