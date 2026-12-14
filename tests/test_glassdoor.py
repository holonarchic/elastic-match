"""Glassdoor fetcher: the UI-driven search (location box, chips, "Show more jobs"), the error state and its
retry, and block handling. Offline, with stub tabs that count navigations and clicks, so a change that makes
the fetcher ask the site for more than it should fails here first.
"""
import pytest

from elastic_match import db
from elastic_match.search_map import load
from elastic_match.sources import Blocked
from elastic_match.sources import _browser as br
from elastic_match.sources import glassdoor as gd

P = load("tech-vancouver")
F = br.Filters
S = gd.SELECTORS
NAME = {v: k for k, v in S.items()}
DESC = '<div data-test="jobDescriptionContent">Build services in Go and Python, 3+ years</div>'
CANADA = "https://www.glassdoor.ca/Job/canada-software-engineer-jobs-SRCH_IL.0,6_KO7,24.htm"
VANCOUVER = "https://www.glassdoor.ca/Job/vancouver-software-engineer-jobs-SRCH_IL.0,9_IC2278756_KO10,27.htm"
ERROR = ('<html><body><h2>Zzzzzzzz...</h2><p>This page didn’t load properly. Please reload the page or try '
         'your search again.</p><button>Try again</button></body></html>')


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "LOGS", tmp_path / "logs")
    for name in ("DELAY", "JITTER", "PAGE_DELAY", "RETRY_WAIT", "SETTLE_S", "PANEL_WAIT"):
        monkeypatch.setattr(gd, name, 0)
    monkeypatch.setattr(br, "POLL", 0)
    monkeypatch.setattr(gd, "_challenge_wait", lambda: 0.2)
    c = db.connect(tmp_path / "t.db")
    yield c
    c.close()


class FakeTimeout(Exception):
    pass


@pytest.fixture(autouse=True)
def fake_pw(monkeypatch):
    import playwright.sync_api as api
    monkeypatch.setattr(api, "TimeoutError", FakeTimeout)


@pytest.fixture
def steps(monkeypatch):
    log = []
    monkeypatch.setattr(gd, "_step", lambda _tab, kind, **facts: log.append((kind, facts)))
    return log


def card(jl, loc="Vancouver, BC", title="Software Engineer", age="2d"):
    return (f'<li data-test="jobListing" data-jobid="{jl}"><a data-test="job-title" '
            f'href="/job-listing/x-JV_{jl}.htm?jl={jl}&src=GD">{title}</a><span data-test="employer-name">Acme</span>'
            f'<div data-test="emp-location">{loc}</div><div data-test="job-age-label">{age}</div></li>')


def listing(cards, h1="Software Engineer jobs"):
    return f'<html><body><h1>{h1}</h1><ul>{"".join(cards)}</ul></body></html>'


class Keyboard:
    def __init__(self, tab=None):
        self.tab = tab

    def press(self, key):
        if key == "Escape" and self.tab is not None:
            self.tab.escapes += 1
            if self.tab.cover_hit:          # Escape closes the overlay once it has blocked a click
                self.tab.covered.clear()


class Loc:
    def __init__(self, tab, sel, i=0):
        self.tab, self.sel, self.i = tab, sel, i

    @property
    def first(self):
        return self

    def nth(self, i):
        return Loc(self.tab, self.sel, i)

    def click(self, timeout=None):
        self.tab.click(self.sel, self.i)

    def fill(self, v):
        self.tab.require(self.sel)
        self.tab.typed = v

    def press_sequentially(self, text, delay=None):
        self.tab.require(self.sel)
        self.tab.typed += text

    def press(self, key):
        self.tab.key(key)

    def wait_for(self, state=None, timeout=None):
        pass

    def is_visible(self):
        return self.tab.visible(self.sel)

    def all_inner_texts(self):
        return list(self.tab.options) if self.sel == S["suggestion"] else []


class Tab:
    """A fake Glassdoor tab. Any results URL lands on all of Canada (as the real site redirects); the form
    sets the location when a suggestion naming a key of `by_loc` is picked. Cards show `per_page` at a time;
    each "Show more jobs" click shows `per_page` more, unless `load_more_errors` (popped per click) says the
    click gives the error state. "Try again" clears it if `try_again_ok` (popped) is true. `fresh` configures
    tabs opened by context.new_page() (the fresh-tab retry). `status` gives every goto that HTTP status."""

    def __init__(self, by_loc, *, per_page=2, options=(), form=True, load_more_errors=(), try_again_ok=(),
                 load_more_adds=True, cloudflare_after_submit=False, status=None, fresh=None, error_on_open=False,
                 enter_submits=False, covered=(), chip_sets_from_age=False, cf_polls=None, cf_always=False,
                 panel=False, panel_stale=(), panel_texts=None, hidden_ids=(), vis=None, navigate_ids=()):
        self.by_loc, self.per_page, self.options, self.form = by_loc, per_page, list(options), form
        self.load_more_errors, self.try_again_ok = list(load_more_errors), list(try_again_ok)
        self.load_more_adds, self.cf_after_submit, self.status = load_more_adds, cloudflare_after_submit, status
        self.fresh, self.error = fresh, error_on_open
        self.url, self.visited, self.clicks, self.tabs, self.closed = "", [], [], [], False
        self.keyboard, self.typed, self.picked, self.loc, self.shown, self.cf = Keyboard(self), "", None, None, 0, False
        self.enter_submits, self.covered, self.chip_sets_from_age = enter_submits, set(covered), chip_sets_from_age
        self.highlight, self.escapes, self.keys = 0, 0, []
        self.cf_polls, self.cf_always, self.reloads = cf_polls, cf_always, 0   # cf_polls: clears on its own
        self.cover_hit = False
        # side panel: shows `selected` (Glassdoor preselects the first card); "Show more" expands it
        self.panel, self.panel_stale, self.panel_texts = panel, set(panel_stale), panel_texts or {}
        self.hidden_ids, self.vis, self.navigate_ids = set(hidden_ids), vis, set(navigate_ids)
        self.selected, self.expanded, self.card_clicks, self.back = None, False, [], None

    # navigation
    def goto(self, url, **kw):
        self.visited.append(url)
        here = url == VANCOUVER                     # the SEO URL keeps its location; anything else: Canada
        self.url, self.loc, self.shown = (VANCOUVER, "Vancouver, BC", self.per_page) if here else (CANADA, None, self.per_page)
        self.preselect()
        return type("Resp", (), {"status": self.status})() if self.status else None

    def reload(self, **kw):
        self.reloads += 1
        self.cf = False

    def wait_for_load_state(self, *a, **kw):
        pass

    def wait_for_timeout(self, ms):
        pass

    @property
    def context(self):
        outer = self

        class Ctx:
            def new_page(self):
                tab = Tab(outer.by_loc, per_page=outer.per_page, **(outer.fresh or {}))
                outer.tabs.append(tab)
                return tab
        return Ctx()

    def close(self):
        self.closed = True

    # UI
    def locator(self, sel):
        return Loc(self, sel)

    def require(self, sel):
        if sel == S["location_input"] and not self.form:
            raise FakeTimeout(sel)

    def visible(self, sel):
        if sel == S["load_more"]:
            return not self.error and self.shown < len(self.by_loc[self.loc])
        if sel == S["date_chip"]:
            return self.chip_sets_from_age
        return sel in (S["location_input"], S["search_button"]) and self.form

    def key(self, key):
        self.keys.append(key)
        if key == "ArrowDown" and self.options and self.typed:
            self.highlight += 1
        elif key == "Enter":
            if self.highlight:
                self.picked, self.highlight = self.options[self.highlight - 1], 0
                self.clicks.append("suggestion")
                if self.enter_submits:
                    self.submit()
            else:
                self.clicks.append("enter")
                self.submit()

    def submit(self):
        key = next((k for k in self.by_loc if k and self.picked and k.split(",")[0] in self.picked), None)
        self.loc, self.shown = key, self.per_page
        self.url = VANCOUVER if key else CANADA
        self.cf = self.cf_after_submit
        self.preselect()

    def preselect(self):
        first = self.by_loc.get(self.loc) or []
        self.selected = gd.extract_cards(first[0])[0]["href"].split("jl=")[1].split("&")[0] if first else None
        self.expanded = False

    def go_back(self, **kw):
        self.url, self.back = self.back, None

    def evaluate(self, js):
        if self.vis is not None:
            return self.vis
        ids_ = [c["href"].split("jl=")[1].split("&")[0] for c in gd.extract_cards(self.content())]
        return {i: ("display:none" if i in self.hidden_ids else "") for i in ids_}

    def click(self, sel, i):
        if sel.startswith('[data-test="jobListing"][data-jobid="'):
            jid = sel.split('data-jobid="')[1].split('"')[0]
            self.card_clicks.append(jid)
            self.clicks.append("card")
            if jid in self.navigate_ids:
                self.back, self.url = self.url, f"https://www.glassdoor.ca/job-listing/x-JV_{jid}.htm?jl={jid}"
            elif jid not in self.panel_stale:
                self.selected, self.expanded = jid, False
            return
        if sel == S["panel_show_more"]:
            if not (self.panel and self.selected):
                raise FakeTimeout(sel)
            self.clicks.append("panel_show_more")
            self.expanded = True
            return
        name = NAME.get(sel)
        if name is None or (name in ("date_chip", "remote_chip", "location_input") and not self.visible(sel)) \
                or (name == "try_again" and not self.error) or name == "modal_close":   # Escape closed it
            raise FakeTimeout(sel)
        if name in self.covered:                 # another element would receive the click
            self.clicks.append(f"{name}:covered")
            self.cover_hit = True
            raise FakeTimeout(sel)
        self.clicks.append(name)
        if name == "search_button":
            self.submit()
        elif name == "date_chip":
            self.url += "?fromAge=7"
        elif name == "load_more":
            if self.load_more_errors and self.load_more_errors.pop(0):
                self.error = True
            elif self.load_more_adds:
                self.shown += self.per_page
        elif name == "try_again":
            self.error = not (self.try_again_ok and self.try_again_ok.pop(0))

    # reading
    def content(self):
        if self.error:
            return ERROR
        html = listing(self.by_loc[self.loc][:self.shown])
        if self.panel and self.selected:
            text = self.panel_texts.get(self.selected, f"Panel description for job {self.selected}. Python and Go.")
            more = " Full details." if self.expanded else ""
            panel = (f'<section data-test="job-panel"><div data-test="detailSalary">$100K - $120K (Employer provided)'
                     f'</div><span data-test="detailRating">4.2</span><div data-test="jobDescriptionContent">{text}'
                     f'{more}</div><button data-test="show-more-cta">Show more</button></section>')
            html = html.replace("</body>", panel + "</body>")
        return html

    def title(self):
        if self.cf and self.cf_polls is not None:
            self.cf_polls -= 1
            self.cf = self.cf_polls > 0
        return "Just a moment..." if (self.cf or self.cf_always) else "Jobs"

    def wait_for_selector(self, sel, **kw):
        if sel == S["suggestion"]:
            if self.options and self.typed:
                return
            raise FakeTimeout(sel)
        if br.soup(self.content()).select_one(sel) is None:
            raise FakeTimeout(sel)

    def query_selector(self, sel):
        return None


class JobTab:
    """The job-page tab: serves DESC for every job, or per-job HTML; `status` on every goto."""

    def __init__(self, routes=None, status=None, fresh_routes=None, cf=False, fresh_cf=False):
        self.routes, self.status, self.fresh_routes, self.cf, self.fresh_cf = routes, status, fresh_routes, cf, fresh_cf
        self.url, self.visited, self.tabs, self.keyboard, self.closed = "", [], [], Keyboard(), False

    def goto(self, url, **kw):
        self.url = url
        self.visited.append(url)
        return type("Resp", (), {"status": self.status})() if self.status else None

    @property
    def context(self):
        outer = self

        class Ctx:
            def new_page(self):
                tab = JobTab(outer.fresh_routes if outer.fresh_routes is not None else outer.routes, outer.status,
                             cf=outer.fresh_cf)
                outer.tabs.append(tab)
                return tab
        return Ctx()

    def close(self):
        self.closed = True

    def content(self):
        if self.routes is None:
            return DESC
        return next((v for k, v in self.routes.items() if k in self.url), "<html><body></body></html>")

    def title(self):
        return "Just a moment..." if self.cf else "Job"

    def wait_for_selector(self, sel, **kw):
        pass

    def wait_for_timeout(self, ms):
        pass

    def query_selector(self, sel):
        return None

    def locator(self, sel):
        return Loc(self, sel)

    def visible(self, sel):
        return False


def ids(a, b, loc="Vancouver, BC"):
    return [card(str(i), loc) for i in range(a, b)]


def ui(tab):
    """The tab's clicks on search controls (the card clicks and "Show more" of the panel reads left out)."""
    return [c for c in tab.clicks if c not in ("card", "panel_show_more")]


def saved(conn):
    return {r["source_job_id"]: dict(r) for r in conn.execute("SELECT * FROM posts WHERE source = 'glassdoor'")}


def run(sp, dp, conn, f=None, signed_in=False, term="software engineer"):
    t = br.Tally(conn, "glassdoor")
    gd._search(sp, dp, term, f or F(location="Vancouver, BC"), P, t, "r", signed_in=signed_in)
    return t


TORONTO = ids(500, 504, "Toronto, ON")
VAN = ids(100, 106)


# --- helpers -------------------------------------------------------------------------------------------

def test_pick_option():
    opts = ["Vancouver, WA (US)", "Vancouver, BC (Canada)", "North Vancouver, BC"]
    assert gd.pick_option(opts, "Vancouver, BC") == 1
    assert gd.pick_option(["Vancouver, WA"], "Vancouver, BC") == 0          # the city at least
    assert gd.pick_option(["Victoria, BC"], "Vancouver, BC") is None
    assert gd.pick_option([], "Canada") is None and gd.pick_option(["Canada"], "Canada") == 0


def test_location_applied():
    assert gd.location_applied(VANCOUVER, "", "", "Vancouver, BC")
    assert not gd.location_applied(CANADA, "Jobs", listing([]), "Vancouver, BC")
    assert gd.location_applied(CANADA, "", "", "Canada")
    assert gd.location_applied(CANADA, "", listing([], h1="Software jobs in Vancouver, BC"), "Vancouver, BC")


def test_error_state_detection():
    assert gd.is_error_state(ERROR)
    assert not gd.is_error_state(listing(VAN))


# --- the flow ------------------------------------------------------------------------------------------

def test_location_set_through_the_form_then_verified(conn, steps):
    sp = Tab({None: TORONTO, "Vancouver, BC": VAN}, options=["Vancouver, WA (US)", "Vancouver, BC (Canada)"])
    t = run(sp, JobTab(), conn, f=F(location="Vancouver, BC", max_results=2))
    assert len(sp.visited) == 1                                         # one navigation: the keyword URL
    assert ui(sp) == ["location_input", "suggestion", "search_button"]
    assert sp.picked == "Vancouver, BC (Canada)"
    assert set(saved(conn)) == {"100", "101"} and "not verified" not in t.result()["notes"]
    assert ("location_typed", {"text": "Vancouver, BC", "options": sp.options, "picked": sp.picked}) in steps


def test_location_already_named_skips_the_form(conn):
    sp = Tab({None: ids(100, 102, "Canada")})                          # lands on all of Canada
    run(sp, JobTab(), conn, f=F(location="Canada", work_types=("remote",)))
    assert "location_input" not in sp.clicks


def test_no_matching_suggestion_is_noted_and_cards_still_filtered(conn):
    sp = Tab({None: TORONTO + ids(100, 102), "Vancouver, BC": VAN}, per_page=6, options=["Victoria, BC"])
    t = run(sp, JobTab(), conn)
    notes = t.result()["notes"]
    assert "no Glassdoor location suggestion matched 'Vancouver, BC'" in notes and "not verified" in notes
    assert "suggestion" not in sp.clicks and "search_button" in sp.clicks
    assert set(saved(conn)) == {"100", "101"} and t.location == 4      # the include rule drops Toronto


def test_no_form_keeps_the_page_it_had(conn):
    sp = Tab({None: ids(100, 102)}, form=False)
    t = run(sp, JobTab(), conn)
    assert "location box was not found" in t.result()["notes"] and t.kept == 2 and len(sp.visited) == 1


def test_no_listings_for_the_location_searches_once_without_it(conn):
    sp = Tab({None: ids(100, 102), "Vancouver, BC": []}, options=["Vancouver, BC (Canada)"])
    t = run(sp, JobTab(), conn)
    assert len(sp.visited) == 2 and "locKeyword" not in sp.visited[1] and t.kept == 2
    assert "searched without the location" in t.result()["notes"]


def test_date_chip_tried_when_fromage_is_dropped(conn, steps):
    sp = Tab({None: ids(100, 102), "Vancouver, BC": VAN}, options=["Vancouver, BC"])
    t = run(sp, JobTab(), conn, f=F(location="Vancouver, BC", recency="week", max_results=1))
    assert "date filter not verified after the Date posted chip" in t.result()["notes"]
    assert any(k == "date_chip" and not v["verified"] for k, v in steps)


def test_remote_not_verified_means_cards_are_not_stamped_remote(conn):
    sp = Tab({None: [card("100", "Toronto, ON"), card("101", "Remote")]})
    t = run(sp, JobTab(), conn, f=F(location="Canada", work_types=("remote",)))
    got = saved(conn)
    assert set(got) == {"101"} and got["101"]["workplace"] is None
    assert "remote filter not verified" in t.result()["notes"]


# --- paging: "Show more jobs" --------------------------------------------------------------------------

def test_load_more_pages_up_to_the_limit(conn):
    sp = Tab({None: [], "Vancouver, BC": ids(100, 110)}, options=["Vancouver, BC"])
    dp = JobTab()
    t = run(sp, dp, conn)                                               # signed out: 3 pages
    assert sp.clicks.count("load_more") == 2 and len(sp.visited) == 1
    assert t.kept == 6 and len(dp.visited) == 6
    assert "load_more 2" in gd.ui_note(t)


def test_load_more_stops_when_the_button_goes(conn):
    sp = Tab({None: [], "Vancouver, BC": ids(100, 103)}, options=["Vancouver, BC"])
    t = run(sp, JobTab(), conn, signed_in=True)
    assert sp.clicks.count("load_more") == 1 and t.kept == 3


def test_load_more_with_no_new_ids_stops(conn):
    sp = Tab({None: [], "Vancouver, BC": ids(100, 110)}, options=["Vancouver, BC"], load_more_adds=False)
    t = run(sp, JobTab(), conn, signed_in=True)
    assert sp.clicks.count("load_more") == 1 and t.kept == 2
    assert "page 2 had no new jobs" in t.result()["notes"]


def test_max_results_stops_paging_and_job_pages(conn, monkeypatch):
    monkeypatch.setattr(gd, "PAGE_SIZE", 2)                             # page_limit: 3 results / 2 a page = 2 pages
    sp = Tab({None: [], "Vancouver, BC": ids(100, 110)}, options=["Vancouver, BC"])
    dp = JobTab()
    t = run(sp, dp, conn, f=F(location="Vancouver, BC", max_results=3))
    assert t.kept == 3 and len(dp.visited) == 3 and "load_more" in sp.clicks   # 3 > one page of 2: one click


# --- the error state -------------------------------------------------------------------------------------

def test_error_state_cleared_by_try_again(conn, steps):
    sp = Tab({None: [], "Vancouver, BC": ids(100, 106)}, options=["Vancouver, BC"],
             load_more_errors=[True], try_again_ok=[True])
    t = run(sp, JobTab(), conn)
    assert sp.clicks.count("try_again") == 1 and not sp.tabs
    assert "cleared after Try again" in t.result()["notes"]
    assert [k for k, _ in steps if k in ("error_state", "try_again")] == ["error_state", "try_again"]


def test_error_state_twice_then_fresh_tab(conn):
    sp = Tab({None: [], "Vancouver, BC": ids(100, 106)}, options=["Vancouver, BC"],
             load_more_errors=[True], try_again_ok=[False])
    t = run(sp, JobTab(), conn)
    assert sp.clicks.count("try_again") == 1 and len(sp.tabs) == 1 and sp.tabs[0].closed
    assert len(sp.tabs[0].visited) == 1                                # one reload, nothing more
    assert "cleared in a fresh tab" in t.result()["notes"]
    assert t.kept == 2                                                  # the fresh tab repeats page 1: stop


def test_error_state_everywhere_stops_blocked_keeping_cards(conn):
    sp = Tab({None: [], "Vancouver, BC": ids(100, 106)}, options=["Vancouver, BC"],
             load_more_errors=[True], try_again_ok=[False], fresh={"error_on_open": True})
    dp = JobTab()
    with pytest.raises(Blocked, match="didn't load properly"):
        run(sp, dp, conn)
    assert set(saved(conn)) == {"100", "101"}                          # page 1 kept
    assert sp.clicks.count("try_again") == 1 and len(sp.tabs) == 1 and len(dp.visited) == 2


def test_error_state_on_opening_goes_through_the_same_retry(conn):
    sp = Tab({None: ids(100, 102)}, error_on_open=True, try_again_ok=[True])
    sp.goto = (lambda real: lambda url, **kw: (real(url, **kw), setattr(sp, "error", True))[0])(sp.goto)
    t = run(sp, JobTab(), conn, f=F())
    assert ui(sp) == ["try_again"] and t.kept == 2


@pytest.fixture
def no_owner(monkeypatch):
    """The owner doesn't clear Cloudflare checks (2026-12-13): the owner wait must never run for one."""
    def fail(*a, **kw):
        raise AssertionError("owner wait used for a Cloudflare check")
    monkeypatch.setattr(br, "wait_for_owner", fail)


def test_cloudflare_that_clears_on_its_own_needs_no_retry(conn, no_owner, steps):
    sp = Tab({None: [], "Vancouver, BC": VAN}, options=["Vancouver, BC"], cloudflare_after_submit=True, cf_polls=3)
    t = run(sp, JobTab(), conn, f=F(location="Vancouver, BC", max_results=2))
    assert t.kept == 2 and not sp.tabs and sp.reloads == 0
    assert ("cloudflare_cleared", {"where": "the search with the location set", "how": "waited"}) in steps


def test_cloudflare_still_there_retried_once_in_a_fresh_tab(conn, no_owner, steps):
    sp = Tab({None: [], "Vancouver, BC": VAN}, options=["Vancouver, BC"], cloudflare_after_submit=True)
    t = run(sp, JobTab(), conn, f=F(location="Vancouver, BC", max_results=2))
    assert len(sp.tabs) == 1 and sp.tabs[0].closed and len(sp.tabs[0].visited) == 1
    assert sp.reloads == 1 and t.kept == 2          # the results tab is reloaded once with the clearance
    assert any(k == "cloudflare_cleared" and v["how"] == "fresh tab" for k, v in steps)


def test_cloudflare_in_the_fresh_tab_too_stops_blocked(conn, no_owner, steps):
    sp = Tab({None: [], "Vancouver, BC": VAN}, options=["Vancouver, BC"], cloudflare_after_submit=True,
             fresh={"cf_always": True})
    with pytest.raises(Blocked, match="did not clear"):
        run(sp, JobTab(), conn)
    assert len(sp.tabs) == 1 and sp.tabs[0].closed and sp.reloads == 0 and not saved(conn)
    assert sp.clicks == ["location_input", "suggestion", "search_button"]      # nothing more after the block
    assert [k for k, _ in steps if k.startswith("cloudflare")] == ["cloudflare", "cloudflare_blocked"]


def test_cloudflare_on_a_job_page_read_from_the_fresh_tab(conn, no_owner):
    sp = Tab({None: ids(100, 101)})
    dp = JobTab(cf=True)                                          # the first job page: a check that stays
    run(sp, dp, conn, f=F())
    assert len(dp.visited) == 1 and len(dp.tabs) == 1 and dp.tabs[0].closed
    assert saved(conn)["100"]["description_text"].startswith("Build")


def test_cloudflare_on_job_pages_everywhere_saves_the_page_then_stops(conn, no_owner):
    sp = Tab({None: ids(100, 103)}, per_page=3)
    dp = JobTab(cf=True, fresh_cf=True)
    with pytest.raises(Blocked, match="Cloudflare"):
        run(sp, dp, conn, f=F())
    got = saved(conn)
    assert set(got) == {"100", "101", "102"} and all(p["description_text"] is None for p in got.values())
    assert len(dp.visited) == 1 and len(dp.tabs) == 1          # one job page, one retry, then no more


# --- HTTP status blocks (as linkedin) ----------------------------------------------------------------

def test_results_page_429_with_listings_is_read(conn):
    sp = Tab({None: ids(100, 102)}, status=429)
    t = run(sp, JobTab(), conn, f=F())
    assert t.kept == 2 and not sp.tabs


def test_walled_results_page_twice_stops_blocked(conn):
    sp = Tab({None: []}, status=403)
    with pytest.raises(Blocked, match="403"):
        run(sp, JobTab(), conn)
    assert len(sp.visited) == 1 and len(sp.tabs) == 1 and not sp.clicks


def test_job_page_429_with_the_posting_is_read(conn):
    sp = Tab({None: ids(100, 102)})
    dp = JobTab(status=429)
    run(sp, dp, conn, f=F())
    assert len(dp.visited) == 2 and not dp.tabs
    assert all(p["description_text"].startswith("Build") for p in saved(conn).values())


def test_walled_job_page_retried_once_then_page_saved_and_run_stops(conn):
    sp = Tab({None: ids(100, 103)}, per_page=3)
    dp = JobTab(routes={}, status=429, fresh_routes={"jl=100": DESC})    # job 100's retry works; 101's doesn't
    with pytest.raises(Blocked, match="429"):
        run(sp, dp, conn, f=F())
    got = saved(conn)
    assert set(got) == {"100", "101", "102"} and got["100"]["description_text"].startswith("Build")
    assert got["101"]["description_text"] is None and got["102"]["description_text"] is None
    assert len(dp.visited) == 2 and len(dp.tabs) == 2 and "load_more" not in sp.clicks   # job 102 never requested
    assert sp.card_clicks == ["100", "101"]                       # no panel read for job 102 either


def test_job_seen_in_an_earlier_search_gets_no_second_job_page(conn):
    sp = Tab({None: ids(100, 101)})
    dp = JobTab()
    t = br.Tally(conn, "glassdoor")
    for term in ("software engineer", "software developer"):
        gd._search(sp, dp, term, F(), P, t, "r", signed_in=False)
    assert len(dp.visited) == 1 and t.kept == 2


# --- probe fixes (2026-12-13 small probe) --------------------------------------------------------------

def test_suggestion_picked_by_keyboard_not_click(conn):
    sp = Tab({None: TORONTO, "Vancouver, BC": VAN},
             options=["Vancouver, BC (Canada)", "North Vancouver, BC (Canada)", "West Vancouver, BC (Canada)"])
    run(sp, JobTab(), conn, f=F(location="Vancouver, BC", max_results=1))
    assert sp.keys[:2] == ["ArrowDown", "Enter"] and sp.picked == "Vancouver, BC (Canada)"


def test_suggestion_further_down_gets_more_arrows(conn):
    sp = Tab({None: TORONTO, "Vancouver, BC": VAN}, options=["Vancouver, WA (US)", "Vancouver, BC (Canada)"])
    run(sp, JobTab(), conn, f=F(location="Vancouver, BC", max_results=1))
    assert sp.keys[:3] == ["ArrowDown", "ArrowDown", "Enter"] and sp.picked == "Vancouver, BC (Canada)"


def test_enter_on_the_suggestion_that_searches_needs_no_button(conn):
    sp = Tab({None: TORONTO, "Vancouver, BC": VAN}, options=["Vancouver, BC (Canada)"], enter_submits=True)
    run(sp, JobTab(), conn, f=F(location="Vancouver, BC", max_results=1))
    assert ui(sp) == ["location_input", "suggestion"]


def test_covered_search_button_clears_overlays_and_retries(conn):
    sp = Tab({None: TORONTO, "Vancouver, BC": VAN}, options=["Vancouver, BC"], covered={"search_button"})
    t = run(sp, JobTab(), conn, f=F(location="Vancouver, BC", max_results=1))
    assert sp.clicks[2:4] == ["search_button:covered", "search_button"] and sp.escapes >= 1
    assert "not verified" not in t.result()["notes"]


def test_covered_load_more_clears_the_modal_and_retries_once(conn):
    sp = Tab({None: [], "Vancouver, BC": ids(100, 106)}, options=["Vancouver, BC"], covered={"load_more"})
    t = run(sp, JobTab(), conn)
    assert sp.clicks.count("load_more:covered") == 1 and sp.clicks.count("load_more") == 2 and t.kept == 6


def test_load_more_covered_twice_stops_paging(conn):
    class Stubborn(Tab):
        def click(self, sel, i):
            if sel == S["load_more"]:
                self.clicks.append("load_more:covered")
                raise FakeTimeout(sel)
            super().click(sel, i)
    sp = Stubborn({None: [], "Vancouver, BC": ids(100, 106)}, options=["Vancouver, BC"])
    t = run(sp, JobTab(), conn)
    assert sp.clicks.count("load_more:covered") == 2 and t.kept == 2   # one retry, then the search ends


def test_date_chip_waits_and_retries_when_covered(conn):
    sp = Tab({None: [], "Vancouver, BC": ids(100, 102)}, options=["Vancouver, BC"], chip_sets_from_age=True,
             covered={"date_chip"})
    t = run(sp, JobTab(), conn, f=F(location="Vancouver, BC", recency="week"))
    assert sp.clicks.count("date_chip:covered") == 1 and "date filter applied with" in t.result()["notes"]


def test_covered_location_box_clears_the_overlay_and_retries_once(conn):
    sp = Tab({None: [], "Vancouver, BC": ids(100, 102)}, options=["Vancouver, BC"], covered={"location_input"})
    t = run(sp, JobTab(), conn, f=F(location="Vancouver, BC"))
    assert sp.clicks.count("location_input:covered") == 1 and sp.loc == "Vancouver, BC"
    assert "location box was not found" not in t.result()["notes"]


def test_card_click_that_fails_once_is_retried_before_the_job_page(conn):
    class Flaky(Tab):
        failed = False

        def click(self, sel, i):
            if sel.startswith('[data-test="jobListing"][data-jobid="101"') and not self.failed:
                self.failed = True
                raise FakeTimeout(sel)
            super().click(sel, i)
    sp, dp = Flaky({None: ids(100, 102)}, panel=True), JobTab()
    t = run(sp, dp, conn, f=F())
    assert sp.failed and sp.card_clicks.count("101") == 1 and not dp.visited
    assert "2 from the side panel, 0 from job pages" in gd._reads(t).note()


def test_job_pages_open_on_the_results_host():
    res = "https://www.glassdoor.ca/Job/vancouver-software-developer-jobs-SRCH_IL.0,9_IC2278756_KO10,28.htm"
    fr = "https://fr.glassdoor.ca/job-listing/software-developer-genus-JV_IC2278756_KO0,18.htm?jl=1010328683498"
    assert gd.job_page_url(fr, res) == \
        "https://www.glassdoor.ca/job-listing/software-developer-genus-JV_IC2278756_KO0,18.htm?jl=1010328683498"
    assert gd.job_page_url("/job-listing/x-JV_1.htm?jl=1", res) == "https://www.glassdoor.ca/job-listing/x-JV_1.htm?jl=1"
    assert gd.job_page_url("/job-listing/x.htm?jl=1", "") == "https://www.glassdoor.com/job-listing/x.htm?jl=1"
    assert gd.job_page_url("https://example.com/apply", res) == "https://example.com/apply"


def test_search_opens_job_pages_on_the_results_host(conn):
    class FrCards(Tab):
        def content(self):
            return super().content().replace('href="/job-listing/', 'href="https://fr.glassdoor.ca/job-listing/')
    sp = FrCards({None: ids(100, 102)})
    dp = JobTab()
    run(sp, dp, conn, f=F())
    assert dp.visited and all(u.startswith("https://www.glassdoor.ca/job-listing/") for u in dp.visited)


@pytest.mark.parametrize("text,want", [("5d", 5), ("25d", 25), ("1d", 1), ("24h", 0), ("2h", 0)])
def test_card_age_labels_parse(text, want):
    from datetime import datetime, timedelta, timezone
    assert gd.parse_posted_at(text) == (datetime.now(timezone.utc) - timedelta(days=want)).date().isoformat()


def test_card_age_30_plus_stays_unknown():
    assert gd.parse_posted_at("30d+") is None


def test_cards_get_posted_at(conn):
    sp = Tab({None: [card("100", age="3d"), card("101", age="30d+")]})
    run(sp, JobTab(), conn, f=F())
    got = saved(conn)
    assert got["100"]["posted_at"] is not None and got["101"]["posted_at"] is None


# --- side panel (owner's call 2026-12-13: read descriptions without a job page per post) -------------

def test_panel_gives_descriptions_without_job_pages(conn):
    sp = Tab({None: ids(100, 102)}, panel=True)
    dp = JobTab()
    t = run(sp, dp, conn, f=F())
    got = saved(conn)
    assert not dp.visited and sp.card_clicks == ["100", "101"]
    assert got["100"]["description_text"] == "Panel description for job 100. Python and Go. Full details."
    assert got["101"]["description_text"].startswith("Panel description for job 101")   # not 100's text
    assert sp.clicks.count("panel_show_more") == 2
    assert gd._reads(t).note().startswith("descriptions: 2 from the side panel, 0 from job pages, 0 missing")


def test_panel_pay_and_rating_come_from_the_panel(conn):
    sp = Tab({None: ids(100, 101)}, panel=True)
    run(sp, JobTab(), conn, f=F())
    p = saved(conn)["100"]
    assert (p["comp_min"], p["comp_max"]) == (100000, 120000) and '"company_rating": 4.2' in p["extra"]


def test_preselected_panel_is_not_claimed_by_a_later_card(conn):
    """Card 100 is preselected; if the click on 101 doesn't change the panel, 101 must not get 100's text."""
    sp = Tab({None: ids(100, 102)}, panel=True, panel_stale={"101"})
    dp = JobTab()
    t = run(sp, dp, conn, f=F())
    got = saved(conn)
    assert got["100"]["description_text"].startswith("Panel description for job 100")
    assert got["101"]["description_text"].startswith("Build")             # from its job page
    assert len(dp.visited) == 1 and "jl=101" in dp.visited[0]
    assert "1 from the side panel, 1 from job pages" in gd._reads(t).note()


def test_panel_given_up_after_three_failures_with_none_read(conn):
    sp = Tab({None: ids(100, 105)}, per_page=5)                         # no panel at all
    dp = JobTab()
    t = run(sp, dp, conn, f=F())
    assert len(sp.card_clicks) == 3 and len(dp.visited) == 5
    assert "0 from the side panel, 5 from job pages" in gd._reads(t).note()


def test_card_click_that_navigates_goes_back_and_uses_the_job_page(conn):
    sp = Tab({None: ids(100, 101)}, panel=True, navigate_ids={"100"})
    dp = JobTab()
    run(sp, dp, conn, f=F())
    assert sp.url == CANADA and len(dp.visited) == 1 and saved(conn)["100"]["description_text"].startswith("Build")


def test_closed_job_in_the_panel_is_skipped(conn):
    sp = Tab({None: ids(100, 102)}, panel=True, panel_texts={"101": "This job is no longer available."})
    t = run(sp, JobTab(), conn, f=F())
    assert set(saved(conn)) == {"100"} and "closed jobs skipped" in t.result()["notes"]


def test_hidden_cards_are_skipped_and_counted(conn, steps):
    sp = Tab({None: ids(100, 103)}, per_page=3, panel=True, hidden_ids={"101"})
    t = run(sp, JobTab(), conn, f=F())
    assert set(saved(conn)) == {"100", "102"} and "101" not in sp.card_clicks and t.fetched == 2
    assert "1 hidden cards skipped" in gd._reads(t).note()
    assert ("hidden_cards", {"page": 1, "count": 1, "ids": ["101"]}) in steps


def test_cards_missing_from_the_visibility_reading_are_kept(conn):
    sp = Tab({None: ids(100, 102)}, panel=True, vis={"999": ""})
    run(sp, JobTab(), conn, f=F())
    assert set(saved(conn)) == {"100", "101"}


def test_parse_panel_ignores_card_pay_and_rating():
    html = ('<html><body><ul><li data-test="jobListing"><a href="/job-listing/x.htm?jl=1">T</a>'
            '<div data-test="detailSalary">$1K</div><span data-test="rating-info">1.0</span></li></ul>'
            '<section><div data-test="jobDescriptionContent">Write Go.</div></section></body></html>')
    p = gd.parse_panel(html)
    assert p["raw_text"] == "Write Go." and p["salary_min"] is None and p["company_rating"] is None
    assert gd.parse_panel(listing(VAN)) is None


LONG = "Build data pipelines in Python and Go for our payments team. " * 6


def test_parse_panel_reads_hashed_class_description():
    html = (f'<html><body><section><header data-test="job-details-header"><h1>Dev</h1></header>'
            f'<div class="JobDetails_jobDescription__uW_fK">{LONG}</div></section></body></html>')
    assert gd.parse_panel(html)["raw_text"] == LONG.strip()


def test_parse_panel_falls_back_to_the_longest_block_in_the_panel():
    html = (f'<html><body><ul><li data-test="jobListing"><a href="/job-listing/x.htm?jl=1">T</a>'
            f'<div>{"card text " * 40}</div></li></ul>'
            f'<section><div><header data-test="job-details-header"><h1>Dev</h1><div>$80K</div></header>'
            f'<div class="wrap"><div class="x1"><p>{LONG}</p></div><button data-test="show-more-cta">Show more</button></div>'
            f'</div></section></body></html>')
    p = gd.parse_panel(html)
    assert p["raw_text"] == LONG.strip()
    # no header, or too little text: no description
    assert gd.parse_panel('<html><body><div>' + LONG + '</div></body></html>') is None
    assert gd.parse_panel('<html><body><section><header data-test="job-details-header">Dev</header>'
                          '<div>short</div></section></body></html>') is None


def test_fetch_notes_count_panel_and_job_page_reads(conn):
    t = br.Tally(conn, "glassdoor")
    gd._reads(t).via.update(panel=7, job_page=2, none=1)
    assert gd._reads(t).note() == "descriptions: 7 from the side panel, 2 from job pages, 1 missing; 0 hidden cards skipped"


def test_no_user_agent_override():
    assert gd.UA is None
