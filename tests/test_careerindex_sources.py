"""Sources ported from careerindex (linkedin, indeed, glassdoor, hnhiring, ycombinator), offline.
careerindex's vitest cases are ported as they were; the fetch flows run against fake pages and sessions."""
from datetime import datetime, timedelta, timezone
from urllib.parse import unquote

import pytest

from elastic_match import db
from elastic_match.search_map import load
from elastic_match.sources import Blocked, SchemaChanged
from elastic_match.sources import _browser as br
from elastic_match.sources import _careerindex as ci
from elastic_match.sources import glassdoor, hnhiring, indeed, linkedin, ycombinator

P = load("tech-vancouver")
F = br.Filters


def days_ago(n):
    return (datetime.now(timezone.utc) - timedelta(days=n)).date().isoformat()


TODAY = days_ago(0)


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "LOGS", tmp_path / "logs")
    for mod in (linkedin, indeed, glassdoor, hnhiring, ycombinator):
        monkeypatch.setattr(mod, "DELAY", 0)
    monkeypatch.setattr(linkedin, "RETRY_WAIT", 0)
    monkeypatch.setattr(glassdoor, "JITTER", 0)
    monkeypatch.setattr(glassdoor, "PAGE_DELAY", 0)
    monkeypatch.setattr(br, "POLL", 0)
    c = db.connect(tmp_path / "t.db")
    yield c
    c.close()


def posts(conn, source):
    return {r["source_job_id"]: dict(r) for r in conn.execute("SELECT * FROM posts WHERE source = ?", (source,))}


# --- shared helpers (careerindex linkedin.test.ts) ------------------------------------------------

@pytest.mark.parametrize("text,want", [
    ("5+ years experience", (5, None)), ("5 or more years required", (5, None)),
    ("3-5 years of experience", (3, 5)), ("3 to 5 years", (3, 5)), ("3–5 years", (3, 5)),
    ("at least 3 years of experience", (3, None)), ("great communication skills", (None, None)),
])
def test_extract_yoe(text, want):
    assert ci.extract_yoe(text) == want


@pytest.mark.parametrize("title,text,want", [
    ("Software Intern", "", "intern"), ("Junior Engineer", "", "junior"),
    ("Software Engineer", "entry-level role", "junior"), ("Staff Engineer", "", "staff"),
    ("Engineer", "principal engineer track", "staff"), ("Senior Software Engineer", "", "senior"),
    ("Sr. Engineer", "", "senior"), ("Software Engineer", "mid-level position", "mid"),
    ("Engineer", "intermediate experience required", "mid"), ("Software Engineer", "", "any"),
    ("Senior Intern Program", "", "intern"),
])
def test_extract_seniority(title, text, want):
    assert ci.extract_seniority(title, text) == want


def test_extract_tech_stack():
    assert {"TypeScript", "React"} <= set(ci.extract_tech_stack("We use TypeScript and React daily"))
    r = ci.extract_tech_stack("Built with Next.js")
    assert "Next.js" in r and "JavaScript" not in r
    assert "Go" in ci.extract_tech_stack("Backend in Go and Python")
    assert "Rust" not in ci.extract_tech_stack("a robust system")
    assert {"TypeScript", "MongoDB"} <= set(ci.extract_tech_stack("typescript and mongodb"))
    assert ci.extract_tech_stack("") == []
    assert ci.extract_tech_stack("We write Python.") == ["Python"]     # careerindex missed a sentence-ending dot
    assert "Go" not in ci.extract_tech_stack("see go.dev")
    assert {"Node.js", "PostgreSQL"} <= set(ci.extract_tech_stack("Node.js with PostgreSQL"))


def test_hints_leave_out_empty_values():
    assert ci.hints("Engineer", None) == {}
    assert ci.hints("Senior Engineer", "5+ years of Python") == {"yoe_min": 5, "seniority_hint": "senior",
                                                                "tech_stack": ["Python"]}


def test_recency_since():
    now = datetime(2026, 12, 12, tzinfo=timezone.utc)
    assert br.recency_since(None) is None
    assert br.recency_since("2026-12-11T12:00:00+00:00", now) == "day"
    assert br.recency_since("2026-12-08T00:00:00Z", now) == "week"
    assert br.recency_since("2026-11-20", now) == "month"
    assert br.recency_since("2026-01-01", now) is None


def test_searches_come_from_the_profile():
    plan = br.searches(P, "linkedin", None)
    terms = {t for t, _ in plan}
    assert "software engineer" in terms and "android developer" in terms
    assert "devops engineer" not in terms            # intent disabled in the profile
    locs = {f.location for _, f in plan}
    assert locs == {"Vancouver, British Columbia, Canada", "Canada"}
    assert all(f.seniorities == () for _, f in plan)  # decision 8
    remote = [f for _, f in plan if f.location == "Canada"][0]
    assert remote.remote_only and remote.max_results == 75


# --- linkedin ----------------------------------------------------------------------------------------

def test_linkedin_clean_job_url():
    assert linkedin.clean_job_url("https://www.linkedin.com/jobs/view/123/?refId=abc&trackingId=xyz") == \
        "https://www.linkedin.com/jobs/view/123/"
    assert linkedin.clean_job_url("/jobs/view/123/?refId=abc") == "https://www.linkedin.com/jobs/view/123/"
    assert linkedin.clean_job_url("https://www.linkedin.com/jobs/view/123/") == "https://www.linkedin.com/jobs/view/123/"
    assert linkedin.clean_job_url("not-a-url") == "not-a-url"
    assert linkedin.job_id("https://ca.linkedin.com/jobs/view/software-engineer-at-acme-4012345678") == "4012345678"


def test_linkedin_build_search_url():
    u = linkedin.build_search_url("typescript engineer", F(), 0)
    assert "keywords=typescript+engineer" in u
    assert "location=San+Francisco" in linkedin.build_search_url("e", F(location="San Francisco"), 0)
    assert "f_WT=2" in linkedin.build_search_url("e", F(work_types=("remote",)), 0)
    assert "start=25" in linkedin.build_search_url("e", F(), 25)
    assert "f_E=4" in linkedin.build_search_url("e", F(seniorities=("senior",)), 0)
    assert "f_E=1" in linkedin.build_search_url("e", F(seniorities=("intern",)), 0)
    assert "f_E=2,4" in unquote(linkedin.build_search_url("e", F(seniorities=("junior", "senior")), 0))
    assert "f_E" not in linkedin.build_search_url("e", F(seniorities=()), 0)
    assert "f_WT=3" in linkedin.build_search_url("e", F(work_types=("hybrid",)), 0)
    assert "f_WT=1" in linkedin.build_search_url("e", F(work_types=("onsite",)), 0)
    assert "f_WT=2,3" in unquote(linkedin.build_search_url("e", F(work_types=("remote", "hybrid")), 0))
    for rec, code in (("day", "r86400"), ("week", "r604800"), ("month", "r2592000")):
        assert f"f_TPR={code}" in linkedin.build_search_url("e", F(recency=rec), 0)
    assert "f_TPR" not in linkedin.build_search_url("e", F(), 0)
    u = linkedin.build_search_url("engineer", F(location="San Francisco", seniorities=("senior",),
                                                work_types=("remote",), recency="week"), 25)
    for part in ("location=San+Francisco", "f_E=4", "f_WT=2", "f_TPR=r604800", "start=25"):
        assert part in u


def test_linkedin_parse_posted_at():
    assert linkedin.parse_posted_at("2024-03-15", "anything") == "2024-03-15"
    assert linkedin.parse_posted_at(None, "3 days ago") == days_ago(3)
    assert linkedin.parse_posted_at(None, "2 weeks ago") == days_ago(14)
    assert linkedin.parse_posted_at(None, "1 month ago") == ci.ago(1, "month")
    assert linkedin.parse_posted_at(None, "2 years ago") == ci.ago(2, "year")
    assert linkedin.parse_posted_at(None, "") is None
    assert linkedin.parse_posted_at("not-a-date", "1 hour ago") == ci.ago(1, "hour")


@pytest.mark.parametrize("text,want", [("Over 200 applicants", 200), ("Be among the first 25 applicants", 25),
                                       ("1,234 applicants", 1234), ("over 500 applicants", 500),
                                       ("No applicant info", None)])
def test_linkedin_parse_applicant_count(text, want):
    assert linkedin.parse_applicant_count(text) == want


def li_card(job, title, company, loc, dt=None, rel="2 days ago"):
    when = f'<time class="job-search-card__listdate" {f"datetime={dt!r}" if dt else ""}>{rel}</time>'
    return (f'<li><div class="base-card"><a class="base-card__full-link" '
            f'href="https://ca.linkedin.com/jobs/view/{job}/?refId=x&trackingId=y"></a>'
            f'<h3 class="base-search-card__title"> {title} </h3><h4 class="base-search-card__subtitle">{company}</h4>'
            f'<span class="job-search-card__location">{loc}</span>{when}</div></li>')


def li_results(*cards):
    return f'<html><head><title>Jobs</title></head><body><ul class="jobs-search__results-list">{"".join(cards)}</ul></body></html>'


LI_DETAIL = ('<html><body><div class="show-more-less-html__markup"><p>Build APIs in Python.</p><p>3-5 years.</p></div>'
             '<figcaption class="num-applicants__caption">Over 200 applicants</figcaption></body></html>')


def test_linkedin_parse_cards_and_detail():
    cards = linkedin.parse_cards(li_results(
        li_card("111", "Software Engineer", "Acme", "Vancouver, BC", dt="2026-12-01"),
        '<li><a class="base-card__full-link" href="/jobs/view/2/"></a></li>'))
    assert cards[0] == {"href": "https://ca.linkedin.com/jobs/view/111/?refId=x&trackingId=y",
                        "title": "Software Engineer", "company": "Acme", "location": "Vancouver, BC",
                        "posted_at": "2026-12-01"}
    assert cards[1] is None
    d = linkedin.parse_detail(LI_DETAIL)
    assert d == {"raw_text": "Build APIs in Python.\n3-5 years.", "applicant_count": 200}
    assert linkedin.parse_detail("<html></html>") == {"raw_text": None, "applicant_count": None}


def test_linkedin_challenge_detection():
    assert linkedin.is_challenge("Security Verification | LinkedIn security check", "")
    assert linkedin.is_challenge("Jobs", '<div id="captcha-internal"></div>')
    assert linkedin.is_challenge("Just a moment...", "")
    assert not linkedin.is_challenge("Jobs", li_results())


class FakeTimeout(Exception):
    pass


@pytest.fixture
def fake_pw(monkeypatch):
    """Point the fetchers' `from playwright.sync_api import TimeoutError` at a local class."""
    import playwright.sync_api as api
    monkeypatch.setattr(api, "TimeoutError", FakeTimeout)
    return FakeTimeout


class Keyboard:
    def press(self, key):
        pass


class FakePage:
    """Serves HTML by URL substring; `waits` lists selectors that time out."""

    def __init__(self, routes, titles=None, missing=()):
        self.routes, self.titles, self.missing = routes, titles or {}, set(missing)
        self.url, self.visited, self.keyboard = "", [], Keyboard()

    def goto(self, url, **kw):
        self.url = url
        self.visited.append(url)
        return None

    @property
    def context(self):
        """new_page() gives a tab of the same kind and routes; set `fresh_routes` to serve it others."""
        outer = self

        class Ctx:
            def new_page(self):
                tab = type(outer)(getattr(outer, "fresh_routes", outer.routes), outer.titles)
                outer.tabs = [*getattr(outer, "tabs", []), tab]
                return tab
        return Ctx()

    def close(self):
        self.closed = True

    def reload(self, **kw):
        return None

    def _key(self):
        return next((k for k in self.routes if k in self.url), None)

    def content(self):
        v = self.routes.get(self._key(), "<html></html>")
        return v() if callable(v) else v

    def title(self):
        v = self.titles.get(self._key(), "Jobs")
        return v() if callable(v) else v

    def wait_for_selector(self, sel, **kw):
        if sel in self.missing or br.soup(self.content()).select_one(sel) is None:
            from playwright.sync_api import TimeoutError
            raise TimeoutError(sel)

    def wait_for_timeout(self, ms):
        pass

    def query_selector(self, sel):
        return None


def test_linkedin_search_keeps_matches_and_reads_details(conn, fake_pw):
    sp = FakePage({"start=0": li_results(li_card("111", "Software Engineer", "Acme", "Vancouver, BC"),
                                         li_card("222", "Sales Manager", "Acme", "Vancouver, BC"),
                                         li_card("333", "Backend Engineer", "Beta", "Seattle, WA"))})
    dp = FakePage({"/jobs/view/111/": LI_DETAIL})
    t = br.Tally(conn, "linkedin")
    linkedin._search(sp, dp, "software engineer", F(location="Vancouver"), P, t, "r1")
    out = t.result()
    assert (out["fetched"], out["kept"], out["new"]) == (3, 1, 1)
    assert out["dropped"] == {"role": 1, "location": 1}
    assert len(sp.visited) == 1                     # fewer than 25 cards: last page
    p = posts(conn, "linkedin")["111"]
    assert p["url"] == "https://ca.linkedin.com/jobs/view/111/" and p["description_text"].startswith("Build APIs")
    assert '"applicant_count": 200' in p["extra"] and '"yoe_min": 3' in p["extra"]
    assert p["stage"] == "fetched" and p["posted_at"] == days_ago(2)


def test_linkedin_remote_search_marks_posts_remote(conn, fake_pw):
    sp = FakePage({"start=0": li_results(li_card("9", "Software Engineer", "Acme", "Canada"))})
    t = br.Tally(conn, "linkedin")
    linkedin._search(sp, FakePage({}), "software engineer", F(location="Canada", work_types=("remote",)), P, t, "r")
    p = posts(conn, "linkedin")["9"]
    assert p["location_raw"] == "Canada remote" and p["workplace"] == "remote" and p["scope"] == "canada_remote"


def test_linkedin_stops_after_five_unparseable_cards(conn, fake_pw):
    bad = '<li><span>broken</span></li>'
    sp = FakePage({"start=0": li_results(*[bad] * 6, li_card("1", "Software Engineer", "A", "Vancouver, BC"))})
    t = br.Tally(conn, "linkedin")
    linkedin._search(sp, FakePage({}), "x", F(), P, t, "r")
    assert t.kept == 0 and "failed to parse" in t.result()["notes"]


def test_linkedin_waits_for_the_owner_then_resumes(conn, fake_pw):
    state = {"n": 0}

    def title():
        state["n"] += 1
        return "Security check" if state["n"] <= 2 else "Jobs"
    sp = FakePage({"start=0": li_results(li_card("5", "Software Engineer", "A", "Vancouver, BC"))},
                  titles={"start=0": title})
    t = br.Tally(conn, "linkedin")
    linkedin._search(sp, FakePage({}), "x", F(), P, t, "r")
    assert t.kept == 1 and len(sp.visited) == 2      # navigated again after the owner cleared it


def test_linkedin_blocked_when_the_check_stays(conn, fake_pw, monkeypatch):
    monkeypatch.setattr(br, "settings", lambda: br.DEFAULTS | {"challenge_wait_s": 0})
    sp = FakePage({"start=0": li_results()}, titles={"start=0": "Security check"})
    with pytest.raises(Blocked):
        linkedin._search(sp, FakePage({}), "x", F(), P, br.Tally(conn, "linkedin"), "r")


def test_linkedin_pages_until_a_short_page(conn, fake_pw):
    full = li_results(*[li_card(str(i), "Software Engineer", "A", "Vancouver, BC") for i in range(25)])
    sp = FakePage({"start=0": full, "start=25": li_results(li_card("99", "Software Engineer", "A", "Vancouver, BC"))})
    t = br.Tally(conn, "linkedin")
    linkedin._search(sp, FakePage({}), "x", F(), P, t, "r")
    assert t.kept == 26 and len(sp.visited) == 2


def test_linkedin_detail_429_saves_the_page_without_details_then_stops(conn, fake_pw):
    class LimitedPage(FakePage):
        def goto(self, url, **kw):
            super().goto(url, **kw)
            return type("Resp", (), {"status": 429})()
    full = li_results(*[li_card(str(i), "Software Engineer", "A", "Vancouver, BC") for i in range(25)])
    sp = FakePage({"start=0": full, "start=25": li_results(li_card("99", "Software Engineer", "A", "Vancouver, BC"))})
    dp = LimitedPage({})
    t = br.Tally(conn, "linkedin")
    with pytest.raises(Blocked, match="429"):
        linkedin._search(sp, dp, "x", F(), P, t, "r")
    assert len(dp.visited) == 1                      # no detail request after the 429
    assert len(sp.visited) == 1                      # no further results page
    saved = posts(conn, "linkedin")
    assert t.kept == 25 and len(saved) == 25 and all(p["description_text"] is None for p in saved.values())


def test_linkedin_detail_429_with_the_posting_behind_the_modal_is_read(conn, fake_pw):
    class ModalPage(FakePage):
        def goto(self, url, **kw):
            super().goto(url, **kw)
            return type("Resp", (), {"status": 429})()
    sp = FakePage({"start=0": li_results(li_card("111", "Software Engineer", "Acme", "Vancouver, BC"),
                                         li_card("112", "Software Engineer", "Acme", "Vancouver, BC"))})
    dp = ModalPage({"/jobs/view/111/": LI_DETAIL, "/jobs/view/112/": LI_DETAIL})
    t = br.Tally(conn, "linkedin")
    linkedin._search(sp, dp, "x", F(), P, t, "r")
    saved = posts(conn, "linkedin")
    assert len(dp.visited) == 2 and all(p["description_text"].startswith("Build APIs") for p in saved.values())


class Status429Page(FakePage):
    def goto(self, url, **kw):
        super().goto(url, **kw)
        return type("Resp", (), {"status": 429})()


def test_linkedin_results_page_429_with_results_is_read(conn, fake_pw):
    sp = Status429Page({"start=0": li_results(li_card("7", "Software Engineer", "A", "Vancouver, BC"))})
    t = br.Tally(conn, "linkedin")
    linkedin._search(sp, FakePage({}), "x", F(), P, t, "r")
    assert t.kept == 1


def test_linkedin_results_page_429_without_results_stops(conn, fake_pw):
    sp = Status429Page({"start=0": "<html><body>home</body></html>"})
    with pytest.raises(Blocked, match="429"):
        linkedin._search(sp, FakePage({}), "x", F(), P, br.Tally(conn, "linkedin"), "r")


def test_linkedin_walled_results_page_is_retried_once_in_a_fresh_tab(conn, fake_pw):
    sp = Status429Page({"start=0": "<html><body>home</body></html>"})
    sp.fresh_routes = {"start=0": li_results(li_card("8", "Software Engineer", "A", "Vancouver, BC"))}
    t = br.Tally(conn, "linkedin")
    linkedin._search(sp, FakePage({}), "x", F(), P, t, "r")
    assert t.kept == 1 and len(sp.tabs) == 1 and sp.tabs[0].closed


def test_linkedin_walled_detail_is_retried_once_then_stops(conn, fake_pw):
    sp = FakePage({"start=0": li_results(li_card("1", "Software Engineer", "A", "Vancouver, BC"),
                                         li_card("2", "Software Engineer", "A", "Vancouver, BC"))})
    dp = Status429Page({})
    dp.fresh_routes = {"/jobs/view/1/": LI_DETAIL}          # the retry of job 1 works; job 2's does not
    t = br.Tally(conn, "linkedin")
    with pytest.raises(Blocked):
        linkedin._search(sp, dp, "x", F(), P, t, "r")
    saved = posts(conn, "linkedin")
    assert saved["1"]["description_text"].startswith("Build APIs") and saved["2"]["description_text"] is None
    assert len(dp.tabs) == 2                                 # one retry per walled page, no more


def test_linkedin_job_in_two_searches_gets_one_detail_page(conn, fake_pw):
    sp = FakePage({"start=0": li_results(li_card("111", "Software Engineer", "Acme", "Vancouver, BC"))})
    dp = FakePage({"/jobs/view/111/": LI_DETAIL})
    t = br.Tally(conn, "linkedin")
    linkedin._search(sp, dp, "software engineer", F(), P, t, "r")
    linkedin._search(sp, dp, "software developer", F(), P, t, "r")
    assert len(dp.visited) == 1 and t.kept == 2
    assert posts(conn, "linkedin")["111"]["description_text"].startswith("Build APIs")   # not blanked by the repeat


# --- indeed ------------------------------------------------------------------------------------------

def test_indeed_urls():
    assert indeed.clean_job_url("abc123") == "https://www.indeed.com/viewjob?jk=abc123"
    b = indeed.build_search_url
    assert "q=typescript+engineer" in b("typescript engineer", F(), 0)
    assert "l=San+Francisco" in b("e", F(location="San Francisco"), 0)
    for rec, n in (("day", "1"), ("week", "7"), ("month", "30")):
        assert f"fromage={n}" in b("e", F(recency=rec), 0)
    assert "remotejob=1" in b("e", F(work_types=("remote",)), 0)
    assert "remotejob" not in b("e", F(work_types=("onsite",)), 0)
    assert "start=20" in b("e", F(), 20)
    assert "fromage" not in b("e", F(), 0)
    u = b("engineer", F(location="NYC", recency="week", work_types=("remote",)), 10)
    for part in ("q=engineer", "l=NYC", "fromage=7", "remotejob=1", "start=10"):
        assert part in u
    u = b("e", F(location="Canada"), 0)
    assert u.startswith("https://ca.indeed.com/jobs?") and "l=" not in u
    assert "ca.indeed.com" in b("e", F(location="canada"), 0) and "ca.indeed.com" in b("e", F(location="CANADA"), 0)
    assert "uk.indeed.com" in b("e", F(location="UK"), 0) and "uk.indeed.com" in b("e", F(location="United Kingdom"), 0)
    u = b("e", F(location="Toronto, ON"), 0)
    assert u.startswith("https://ca.indeed.com/jobs?") and "l=Toronto%2C+ON" in u   # a province routes to ca


@pytest.mark.parametrize("text,want", [("Just posted", TODAY), ("Today", TODAY), ("today", TODAY),
                                       ("1 day ago", days_ago(1)), ("5 days ago", days_ago(5)),
                                       ("2 weeks ago", days_ago(14)), ("30+ days ago", None),
                                       ("Actively recruiting", None), ("", None), ("Posted 3 days ago", days_ago(3))])
def test_indeed_parse_posted_at(text, want):
    assert indeed.parse_posted_at(text) == want


def in_card(jk, title, company, loc, age="Posted 3 days ago"):
    return (f'<li><div><h2 class="jobTitle"><a data-jk="{jk}" href="/rc/clk?jk={jk}&from=x">'
            f'<span id="jobTitle-{jk}">{title}</span></a></h2>'
            f'<span data-testid="company-name">{company}</span><div data-testid="text-location">{loc}</div>'
            f'<span data-testid="myJobsStateDate">{age}</span></div></li>')


def in_results(*cards):
    return f'<html><body><div id="mosaic-provider-jobcards"><ul>{"".join(cards)}</ul></div></body></html>'


def test_indeed_extract_cards_and_walls():
    cards = indeed.extract_cards(in_results(in_card("a1", "Software Developer", "Acme", "Vancouver, BC"),
                                            '<li><div>ad slot</div></li>'))
    assert cards == [{"jk": "a1", "href": "https://www.indeed.com/viewjob?jk=a1", "title": "Software Developer",
                      "company": "Acme", "location": "Vancouver, BC", "posted_at": days_ago(3)}]
    alt = '<html><body><ul><li><h2 class="jobTitle"><a data-jk="z9">Dev</a></h2><span class="companyName">Co</span></li></ul></body></html>'
    assert indeed.extract_cards(alt)[0]["jk"] == "z9"       # li:has(a[data-jk]) fallback
    assert indeed.is_auth_wall("https://secure.indeed.com/account/login", "")
    assert indeed.is_auth_wall("https://ca.indeed.com/jobs", '<input id="login-email-input">')
    assert not indeed.is_auth_wall("https://ca.indeed.com/jobs", in_results())
    assert indeed.parse_inline_detail('<div id="jobDescriptionText"><p>Hi</p></div>') == {"raw_text": "Hi"}


def test_indeed_search_signed_out_reads_one_page(conn, fake_pw):
    sp = FakePage({"start=0": in_results(in_card("a1", "Software Developer", "Acme", "Vancouver, BC"),
                                         in_card("a2", "Barista", "Cafe", "Vancouver, BC"))})
    t = br.Tally(conn, "indeed")
    indeed._search(sp, "software developer", F(location="Vancouver, BC"), P, t, "r", signed_in=False)
    assert (t.fetched, t.kept, t.role) == (2, 1, 1) and len(sp.visited) == 1
    assert posts(conn, "indeed")["a1"]["url"] == "https://www.indeed.com/viewjob?jk=a1"


# --- glassdoor ---------------------------------------------------------------------------------------

def test_glassdoor_build_search_url():
    b = glassdoor.build_search_url
    assert "sc.keyword=typescript+engineer" in b("typescript engineer", F(), 0)
    assert "locKeyword=San+Francisco" in b("e", F(location="San Francisco"), 0)
    for rec, n in (("day", "1"), ("week", "7"), ("month", "30")):
        assert f"fromAge={n}" in b("e", F(recency=rec), 0)
    assert "remoteWorkType=1" in b("e", F(work_types=("remote",)), 0)
    assert "remoteWorkType" not in b("e", F(work_types=("onsite",)), 0)
    for s, v in (("senior", "senior"), ("junior", "entrylevel"), ("intern", "internship"), ("staff", "director")):
        assert f"seniorityType={v}" in b("e", F(seniorities=(s,)), 0)
    assert "seniorityType=midseniorlevel" in b("e", F(seniorities=("junior", "mid", "senior")), 0)
    assert "&p=" not in b("e", F(), 0)
    assert "p=2" in b("e", F(), 1)
    assert "seniorityType" not in b("e", F(seniorities=()), 0)
    u = b("backend engineer", F(location="NYC", recency="week", work_types=("remote",), seniorities=("senior",)), 0)
    for part in ("sc.keyword=backend+engineer", "locKeyword=NYC", "fromAge=7", "remoteWorkType=1", "seniorityType=senior"):
        assert part in u


def test_glassdoor_clean_job_url():
    c = glassdoor.clean_job_url
    want = "https://www.glassdoor.com/job-listing/senior-engineer-JBCD1234.htm?jl=1234"
    assert c("https://www.glassdoor.com/job-listing/senior-engineer-JBCD1234.htm?jl=1234&src=GD&ao=99&cs=1") == want
    assert c("/job-listing/senior-engineer-JBCD1234.htm?jl=1234&pos=101") == want
    assert c("https://www.glassdoor.ca/job-listing/accounting-manager-JV_IC3708260.htm?jl=1010012741864&cs=x") == \
        "https://www.glassdoor.com/job-listing/accounting-manager-JV_IC3708260.htm?jl=1010012741864"
    assert c("https://www.glassdoor.com/job-listing/senior-engineer-JBCD1234.htm?src=GD") == \
        "https://www.glassdoor.com/job-listing/senior-engineer-JBCD1234.htm"
    assert c("https://www.glassdoor.com/partner/jobListing.htm?jobListingId=5678&pos=1") == \
        "https://www.glassdoor.com/job-listing/-JL5678.htm?jl=5678"
    assert c("not-a-url") == "not-a-url"
    assert glassdoor.job_id(want) == "1234"


@pytest.mark.parametrize("text,want", [("Just now", TODAY), ("Today", TODAY), ("Just posted", TODAY),
                                       ("30+ days ago", None), ("", None), ("3 days ago", days_ago(3)),
                                       ("2 weeks ago", days_ago(14)), ("24h", TODAY)])
def test_glassdoor_parse_posted_at(text, want):
    assert glassdoor.parse_posted_at(text) == want


@pytest.mark.parametrize("text,want", [("$80K–$120K/yr", (80000, 120000)), ("Est. $90K/yr", (90000, None)),
                                       ("Employer est.: $100K–$150K/yr", (100000, 150000)),
                                       ("$45–$65/hr", (93600, 135200)), ("$120K/yr", (120000, None)),
                                       ("", (None, None)), ("N/A", (None, None)),
                                       ("$80000–$100000/yr", (80000, 100000))])
def test_glassdoor_parse_salary(text, want):
    assert glassdoor.parse_salary(text) == want


@pytest.mark.parametrize("text,want", [("4.2", 4.2), ("3.5 ★", 3.5), ("4", 4.0), ("", None), ("0.5", None),
                                       ("5.5", None), ("Not rated", None)])
def test_glassdoor_parse_rating(text, want):
    assert glassdoor.parse_rating(text) == want


def test_glassdoor_estimates_stay_out_of_pay_columns():
    assert glassdoor._comp("$80K - $100K (Glassdoor est.)", 80000, 100000) == \
        {"_extra": {"comp_estimate": {"min": 80000, "max": 100000, "text": "$80K - $100K (Glassdoor est.)"}}}
    assert glassdoor._comp("$90K - $110K (Employer est.)", 90000, 110000)["comp_min"] == 90000
    assert glassdoor._comp("", None, None) == {}


def gd_card(jl, title, company, loc, sal="", rating="4.1"):
    return (f'<li data-test="jobListing"><a data-test="job-title" href="/job-listing/x-JV_{jl}.htm?jl={jl}&src=GD">'
            f'{title}</a><span data-test="employer-name">{company}</span><div data-test="emp-location">{loc}</div>'
            f'<div data-test="job-age-label">5 days ago</div><div data-test="detailSalary">{sal}</div>'
            f'<span data-test="rating-info">{rating}</span></li>')


def gd_results(*cards, next_disabled=True):
    nxt = f'<button data-test="pagination-next" {"disabled" if next_disabled else ""}></button>'
    return f'<html><body><ul>{"".join(cards)}</ul>{nxt}</body></html>'


def test_glassdoor_cards_and_detail():
    cards = glassdoor.extract_cards(gd_results(gd_card("11", "Software Engineer", "Acme", "Vancouver, BC",
                                                       sal="$90K - $110K (Employer est.)")))
    assert cards[0]["href"].startswith("/job-listing/") and cards[0]["company"] == "Acme"
    assert cards[0]["salary_text"].startswith("$90K") and cards[0]["rating_text"] == "4.1"
    fallback = '<html><body><article><a href="/job-listing/a-JV_1.htm?jl=1">Dev</a></article></body></html>'
    assert glassdoor.extract_cards(fallback)[0]["title"] == "Dev"
    d = glassdoor.parse_detail('<div data-test="jobDescriptionContent">Python, 3+ years</div>'
                               '<div data-test="pay-range">$100K–$130K/yr</div><span data-test="rating-info">3.9</span>')
    assert d["raw_text"] == "Python, 3+ years" and (d["salary_min"], d["salary_max"]) == (100000, 130000)
    assert d["company_rating"] == 3.9 and not d["job_unavailable"]
    gone = glassdoor.parse_detail('<div data-test="jobDescriptionContent">This job is no longer available.</div>')
    assert gone["job_unavailable"] and gone["raw_text"] is None
    assert glassdoor.parse_detail("<html><body><p>just text</p></body></html>")["raw_text"] == "just text"
    assert glassdoor.is_cloudflare("Just a moment...") and not glassdoor.is_cloudflare("Jobs")


class GdPage(FakePage):
    def locator(self, sel):
        page = self

        class L:
            first = None

            def is_visible(self):
                return False

            def nth(self, i):
                return self

            def get_attribute(self, name, **kw):
                return "" if "disabled" in page.content().split('pagination-next"')[1][:12] else None
        loc = L()
        loc.first = loc
        return loc


def test_glassdoor_search_skips_closed_jobs_and_keeps_pay(conn, fake_pw):
    sp = GdPage({"jobs.htm": gd_results(gd_card("11", "Software Engineer", "Acme", "Vancouver, BC",
                                                  sal="$90K - $110K (Employer est.)"),
                                          gd_card("22", "Software Engineer", "Gone", "Vancouver, BC"))})
    dp = GdPage({"jl=11": '<div data-test="jobDescriptionContent">Build things with Go</div>',
                 "jl=22": '<div data-test="jobDescriptionContent">This job is no longer available</div>'})
    t = br.Tally(conn, "glassdoor")
    glassdoor._search(sp, dp, "software engineer", F(location="Vancouver, BC"), P, t, "r", signed_in=False)
    got = posts(conn, "glassdoor")
    assert set(got) == {"11"} and "closed jobs skipped" in t.result()["notes"]
    p = got["11"]
    assert (p["comp_min"], p["comp_max"], p["comp_period"]) == (90000, 110000, "year")
    assert '"company_rating": 4.1' in p["extra"] and p["description_text"] == "Build things with Go"
    assert len(sp.visited) == 1                      # next button disabled: one page


def test_glassdoor_retries_without_location(conn, fake_pw):
    sp = GdPage({"locKeyword": "<html><body>none</body></html>",
                 "jobs.htm": gd_results(gd_card("33", "Software Engineer", "Acme", "Vancouver, BC"))})
    t = br.Tally(conn, "glassdoor")
    glassdoor._search(sp, GdPage({}), "software engineer", F(location="Nowhere"), P, t, "r", signed_in=False)
    assert "locKeyword" not in sp.visited[-1] and t.kept == 1


# --- hnhiring ----------------------------------------------------------------------------------------

PAGE_URL = "https://hnhiring.com/may-2026"
ANCHOR = datetime(2026, 5, 4, 12, tzinfo=timezone.utc)


def hn_job(body, user="testuser", when="about 4 hours ago", cls="job"):
    return (f'<li class="{cls}"><div class="container"><div class="user green">'
            f'<a href="https://news.ycombinator.com/user?id={user}">{user}</a>'
            f'<span class="type-info">{when}</span></div><div class="body">{body}</div></div></li>')


def hn_page(*jobs):
    return f'<html><body><ul class="jobs">{"".join(jobs)}</ul></body></html>'


def test_hnhiring_helpers():
    assert hnhiring.recency_cutoff_date("day", ANCHOR) == "2026-05-03"
    assert hnhiring.recency_cutoff_date("week", ANCHOR) == "2026-04-27"
    assert hnhiring.recency_cutoff_date("month", ANCHOR) == "2026-04-04"
    f = hnhiring.parse_first_line("Apple | SRE | San Diego")
    assert (f["company"], f["title"], f["location"]) == ("Apple", "SRE", "San Diego")
    f = hnhiring.parse_first_line("Proven Software | QA Analyst | REMOTE (US) | Full-time | $80k")
    assert (f["company"], f["title"], f["location"]) == ("Proven Software", "QA Analyst", "REMOTE (US)")
    f = hnhiring.parse_first_line("SomeCompany | Engineer")
    assert (f["company"], f["title"], f["location"]) == ("SomeCompany", "Engineer", "")
    f = hnhiring.parse_first_line("Remote")
    assert (f["company"], f["title"], f["location"]) == ("Remote", "", "")
    f = hnhiring.parse_first_line("  Acme Corp  |  Backend Engineer  |  New York  ")
    assert (f["company"], f["title"], f["location"]) == ("Acme Corp", "Backend Engineer", "New York")
    f = hnhiring.parse_first_line("Greenhouse Software | Engineering Manager (Analytics Product) | "
                                  "REMOTE (Ontario or BC, Canada) | Full Time | https://x")
    assert f["location"] == "REMOTE (Ontario or BC, Canada)"
    for text, want in (("38 minutes ago", "2026-05-04"), ("about 4 hours ago", "2026-05-04"),
                       ("1 day ago", "2026-05-03"), ("3 days ago", "2026-05-01"), ("2 weeks ago", "2026-04-20"),
                       ("1 month ago", "2026-04-04"), ("just now", "2026-05-04")):
        assert hnhiring.parse_relative_time(text, ANCHOR) == want


def test_hnhiring_parse_postings():
    html = hn_page(hn_job("Acme Corp | Backend Engineer | Remote\n<p>We are building great things.</p>"),
                   hn_job("SEEKING | Work | Anywhere\n<p>Looking for a job.</p>"),
                   hn_job("\n<p>Just some text with no header.</p>"),
                   hn_job('Kanmon | Senior FullStack Engineer | Remote\n<p>Apply at <a href="https://news.ycombinator.com/x">hn</a>'
                          ' or <a href="https://www.kanmon.com/jobs">here</a></p>'),
                   hn_job("HiddenCo | Eng | SF\n<p>Hidden job.</p>", cls="job hidden"))
    got = hnhiring.parse_postings(html, PAGE_URL, ANCHOR)
    assert [p["company"] for p in got] == ["Acme Corp", "Kanmon", "HiddenCo"]
    assert (got[0]["title"], got[0]["location"]) == ("Backend Engineer", "Remote")
    assert "We are building great things" in got[0]["raw_text"]
    assert got[1]["url"] == "https://hnhiring.com/may-2026#kanmon-senior-fullstack-engineer"
    assert got[1]["resolved_domain"] == "kanmon.com"


class Resp:
    def __init__(self, status, text="", data=None):
        self.status_code, self.text, self._data = status, text, data
        self.ok = status < 400

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(str(self.status_code))


def session(routes):
    class S:
        def __init__(self):
            self.urls = []

        def get(self, url, params=None, **kw):
            self.urls.append((url, params))
            for k, v in routes.items():
                if k in url:
                    return v(params) if callable(v) else v
            return Resp(404)
    return S


def test_hnhiring_fetch(conn):
    home = '<html><body><a href="/about">x</a><a href="/may-2026">May</a></body></html>'
    month = hn_page(hn_job("Acme | Software Engineer | Vancouver, BC | Onsite\n<p>Python, 3+ years.</p>",
                           when="1 day ago"),
                    hn_job("Beta | Software Engineer | REMOTE (US only)\n<p>x</p>", when="2 days ago"),
                    hn_job("Gamma | Chef | Vancouver\n<p>x</p>", when="2 days ago"),
                    hn_job("Old | Software Engineer | Vancouver\n<p>x</p>", when="3 months ago"))
    s = session({"may-2026": Resp(200, month), "hnhiring.com": Resp(200, home)})
    out = hnhiring.fetch(P, days_ago(30), conn=conn, run_id="r", session_factory=s)
    assert (out["fetched"], out["kept"], out["new"]) == (3, 1, 1)
    assert out["dropped"] == {"role": 1, "location": 1}
    p = next(iter(posts(conn, "hnhiring").values()))
    assert p["company"] == "Acme" and p["location_raw"] == "Vancouver, BC | Onsite" and p["scope"] == "vancouver"


def test_hnhiring_blocked_and_schema(conn):
    with pytest.raises(Blocked):
        hnhiring.fetch(P, None, conn=conn, run_id="r", session_factory=session({"hnhiring.com": Resp(429)}))
    with pytest.raises(SchemaChanged):
        hnhiring.fetch(P, None, conn=conn, run_id="r",
                       session_factory=session({"hnhiring.com": Resp(200, "<html></html>")}))


# --- ycombinator -------------------------------------------------------------------------------------

def test_yc_titles():
    p = ycombinator.parse_hn_title
    assert p("Acme (YC W21) Is Hiring") == {"company": "Acme", "title": "Acme (YC W21) Is Hiring"}
    assert p("Acme Is Hiring: Backend Engineer") == {"company": "Acme", "title": "Backend Engineer"}
    assert p("MDalgorithms – Hiring Senior Engineer") == {"company": "MDalgorithms", "title": "Senior Engineer"}
    assert p("Jiga (YC W21) Is Hiring Full Stack Engineers (jiga.io)")["company"] == "Jiga"
    assert p("Something else entirely")["title"] == "Something else entirely"
    assert ycombinator.title_from_yc_url(
        "https://www.ycombinator.com/companies/acme/jobs/rEWfZ6R-senior-forward-deployed-engineer") == \
        "Senior Forward Deployed Engineer"
    assert ycombinator.title_from_yc_url("https://acme.com/jobs/1") is None
    assert ycombinator.page_text("<html><body><nav>menu</nav><main> Role:  Engineer \n\n Vancouver </main></body></html>") \
        == "Role: Engineer Vancouver"


def test_yc_fetch(conn):
    hits = [
        {"objectID": "1", "title": "Acme (YC W21) Is Hiring", "created_at": "2026-12-10T10:00:00Z",
         "url": "https://www.ycombinator.com/companies/acme/jobs/abc1234-software-engineer"},
        {"objectID": "2", "title": "Beta (YC S22) Is Hiring",
         "url": "https://www.ycombinator.com/companies/beta/jobs/def5678-account-executive", "created_at": "2026-12-10"},
        {"objectID": "3", "title": "Gamma Is Hiring: Software Engineer", "created_at": "2026-12-09T00:00:00Z"},
    ]
    s = session({"algolia": lambda params: Resp(200, data={"hits": hits, "nbPages": 1}),
                 "companies/acme": Resp(200, "<html><main>Vancouver, BC, Canada. Python.</main></html>")})
    out = ycombinator.fetch(P, "2026-12-01T00:00:00+00:00", conn=conn, run_id="r", session_factory=s)
    assert (out["fetched"], out["kept"]) == (3, 1)
    assert out["dropped"] == {"role": 1, "location": 1}
    p = posts(conn, "ycombinator")["1"]
    assert (p["company"], p["title"], p["scope"]) == ("Acme", "Software Engineer", "vancouver")
    assert '"tech_stack": ["Python"]' in p["extra"]


def test_yc_uses_since_as_the_algolia_cutoff(conn):
    seen = []

    def algolia(params):
        seen.append(params)
        return Resp(200, data={"hits": [], "nbPages": 0})
    ycombinator.fetch(P, "2026-12-01T00:00:00+00:00", conn=conn, run_id="r", session_factory=session({"algolia": algolia}))
    assert seen[0]["numericFilters"] == f"created_at_i>{int(datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp())}"
    assert seen[0]["tags"] == "job"
