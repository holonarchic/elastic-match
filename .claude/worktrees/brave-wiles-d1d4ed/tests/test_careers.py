"""elastic_match.sources.careers (the careers-page watcher), offline: a fake HTTP session serves small HTML fixtures."""
import json
from pathlib import Path

import pytest

from elastic_match import db, registry
from elastic_match.search_map import load
from elastic_match.sources import Blocked, careers

P = load("tech-vancouver")
FIX = Path(__file__).parent / "fixtures"
FETCHED = {"greenhouse", "lever", "ashby"}


def html(name):
    return (FIX / f"careers_{name}.html").read_text(encoding="utf-8")


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "LOGS", tmp_path / "logs")
    monkeypatch.setattr(careers, "DELAY", 0)
    monkeypatch.setattr(careers, "fetched_ats", lambda: set(FETCHED))
    c = db.connect(tmp_path / "t.db")
    yield c
    c.close()


class Resp:
    def __init__(self, url, status, text="", headers=None):
        self.url, self.status_code, self.text, self.headers = url, status, text, headers or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(str(self.status_code))


def fake(routes: dict):
    """routes: exact URL -> (status, text[, headers]); robots.txt is 404 unless routed. Records (url, headers)."""
    calls = []

    class Session:
        def get(self, url, headers=None, timeout=None):
            calls.append((url, headers or {}))
            if url in routes:
                return Resp(url, *routes[url])
            return Resp(url, 404, "not found")

    return Session, calls


def pages(calls):
    return [u for u, _ in calls if not u.endswith("/robots.txt")]


def add(conn, url, company="Acme"):
    careers.add_page(conn, url, company=company)
    conn.commit()


# --- registry side -----------------------------------------------------------------------------

def test_normalize_url_and_add_page(conn):
    assert careers.normalize_url("https://WWW.Acme.com/careers/?utm_source=x&b=2&a=1#top") == "www.acme.com/careers?a=1&b=2"
    assert careers.add_page(conn, "https://www.acme.com/careers/", company="Acme")
    assert not careers.add_page(conn, "https://www.acme.com/careers")        # same board_key
    b = conn.execute("SELECT * FROM boards WHERE ats = 'careers'").fetchone()
    assert (b["id"], b["pinned"], b["company"]) == ("careers:www.acme.com/careers", 1, "Acme")
    assert conn.execute("SELECT url FROM careers_pages").fetchone()[0] == "https://www.acme.com/careers"
    assert registry.boards_for(conn, P, ("careers",))[0]["id"] == b["id"]


def test_registry_cli_add_careers_and_seed(tmp_path, capsys, monkeypatch):
    path = str(tmp_path / "r.db")
    assert registry.main(["add", "https://jobs.example.org/openings", "--db", path]) == 2      # unchanged default
    assert "--careers" in capsys.readouterr().out
    assert registry.main(["add", "https://jobs.example.org/openings", "--careers", "--company", "Ex", "--db", path]) == 0
    assert json.loads(capsys.readouterr().out)["board"] == "careers:jobs.example.org/openings"
    assert registry.main(["add", "https://jobs.lever.co/bolt", "--careers", "--db", path]) == 0  # an ATS URL stays an ATS board
    assert json.loads(capsys.readouterr().out)["board"] == "lever:bolt"
    seed = tmp_path / "seed.toml"
    seed.write_text('[[pages]]\ncompany = "A"\nurl = "https://a.example/careers"\n'
                    '[[pages]]\ncompany = "Ex"\nurl = "https://jobs.example.org/openings"\n', encoding="utf-8")
    monkeypatch.setattr(careers, "SEED_FILE", seed)
    assert registry.main(["seed-careers", "--db", path]) == 0
    assert json.loads(capsys.readouterr().out) == {"stage": "seed_careers", "pages": 2, "new": 1}


def test_seed_file_parses():
    with open(careers.SEED_FILE, "rb") as f:
        import tomllib
        pages = tomllib.load(f)["pages"]
    assert pages and all(p["company"] and p["url"].startswith("https://") for p in pages)
    assert all(registry.board_of(p["url"]) is None for p in pages)   # ATS boards belong in the registry, not here


# --- page analysis -----------------------------------------------------------------------------

def test_analyse_jsonld_page():
    a = careers.analyse(html("jsonld"), "https://acme.example/careers", FETCHED)
    assert [j["title"] for j in a["jobs"]] == ["Software Engineer", "Account Executive", "Data Engineer",
                                              "Android Developer", "Backend Developer"]
    key, f, locs, remote = careers.parse_jobposting(a["jobs"][0], company="Acme", page_url="https://acme.example/careers")
    assert key == "https://acme.example/careers/jobs/se-101"
    assert locs == ["Vancouver, BC, CA"] and not remote
    assert (f["company"], f["comp_min"], f["comp_max"], f["currency"], f["comp_period"]) == ("Acme Corp", 90000, 110000,
                                                                                            "CAD", "year")
    _, f, locs, remote = careers.parse_jobposting(a["jobs"][2], company="Acme", page_url="https://acme.example/careers")
    assert remote and locs == [] and f["extra"]["remote_countries"] == ["Canada"] and f["workplace"] == "remote"


def test_analyse_embed_routes_known_ats():
    a = careers.analyse(html("embed"), "https://acme.example/work", FETCHED)
    assert a["boards"] == [("greenhouse", "acmeco"), ("lever", "acme-labs")]
    assert a["links"] == {} and a["jobs"] == []


def test_analyse_links_page():
    a = careers.analyse(html("links"), "https://acme.example/careers/", FETCHED)
    assert a["links"] == {"https://acme.example/careers/jobs/software-developer-1234": "Software Developer",
                          "https://acme.example/careers/jobs/sales-manager-vancouver-55": "Sales Manager",
                          "https://acme.example/careers/jobs/7788": "View job",
                          "https://acme.example/careers/jobs/9900": "Apply"}


def test_unfetched_ats_links_are_link_diffed():
    page = '<a href="https://jobs.smartrecruiters.com/AcmeInc/743999-software-engineer">SE</a>' \
           '<a href="https://jobs.smartrecruiters.com/AcmeInc">All jobs</a>'
    a = careers.analyse(page, "https://acme.example/careers", FETCHED)
    assert a["boards"] == [("smartrecruiters", "AcmeInc")]
    assert list(a["links"]) == ["https://jobs.smartrecruiters.com/AcmeInc/743999-software-engineer"]


@pytest.mark.parametrize("url,ok", [
    ("https://x.example/jobs/123", True),
    ("https://x.example/careers/software-engineer-ii", True),
    ("https://x.example/en/careers/JobDetail/Software-Engineer/216805", True),
    ("https://x.example/careers?gh_jid=4455", True),
    ("https://x.example/careers", False),
    ("https://x.example/careers/benefits", False),
    ("https://x.example/careers/life-at-x-today", False),
    ("https://x.example/about/team-members-list", False),
    ("https://x.example/jobs/search", False),
    ("https://x.example/careers/handbook.pdf", False),
])
def test_is_job_link(url, ok):
    assert careers.is_job_link(url, "https://x.example/careers") is ok


def test_challenge_detection():
    assert careers.is_challenge(403, "")
    assert careers.is_challenge(429, "")
    assert careers.is_challenge(200, "<html><head><title>Just a moment...</title></head></html>")
    assert careers.is_challenge(503, "<script>window._cf_chl_opt={}</script>")
    assert not careers.is_challenge(200, html("links"))
    # Cloudflare's passive beacon on a normal page is not a challenge
    assert not careers.is_challenge(200, "<title>Jobs</title><script src='/cdn-cgi/challenge-platform/scripts/jsd/main.js'>"
                                         "</script>" + "x" * 70000)


# --- polls -------------------------------------------------------------------------------------

HUB = "https://acme.example/careers"


def test_jsonld_poll_then_unchanged(conn):
    add(conn, HUB)
    S, calls = fake({HUB: (200, html("jsonld"))})
    out = careers.fetch(P, None, conn=conn, run_id="r1", session_factory=S)
    assert (out["fetched"], out["kept"], out["new"], out["needs_extraction"]) == (4, 2, 3, 1)
    assert out["dropped"] == {"role": 1, "location": 0}
    assert "jsonld 1" in out["notes"] and "1 expired" in out["notes"]
    rows = {r["title"]: r for r in conn.execute("SELECT * FROM posts")}
    assert rows["Software Engineer"]["scope"] == "vancouver" and rows["Software Engineer"]["stage"] == "fetched"
    assert rows["Data Engineer"]["scope"] == "canada_remote"
    assert rows["Android Developer"]["stage"] == "needs_extraction"
    assert conn.execute("SELECT COUNT(*) FROM raw_pages").fetchone()[0] == 1
    b = conn.execute("SELECT * FROM boards").fetchone()
    assert (b["status"], b["last_total"], json.loads(b["hits"])) == ("active", 4, {"tech-vancouver": 2})

    conn.execute("UPDATE posts SET last_seen_at = '2000-01-01'")
    S2, calls2 = fake({HUB: (200, html("jsonld"))})
    out2 = careers.fetch(P, None, conn=conn, run_id="r2", session_factory=S2)
    assert pages(calls2) == [HUB]
    assert (out2["fetched"], out2["new"], out2["gone"]) == (0, 0, 0) and "1 unchanged" in out2["notes"]
    assert conn.execute("SELECT COUNT(*) FROM posts WHERE last_seen_at = '2000-01-01'").fetchone()[0] == 0


def test_conditional_get_304(conn):
    add(conn, HUB)
    S, _ = fake({HUB: (200, html("jsonld"), {"ETag": '"v1"'})})
    careers.fetch(P, None, conn=conn, run_id="r1", session_factory=S)
    S2, calls2 = fake({HUB: (304, "")})
    out = careers.fetch(P, None, conn=conn, run_id="r2", session_factory=S2)
    assert [h.get("If-None-Match") for u, h in calls2 if u == HUB] == ['"v1"']
    assert out["fetched"] == 0 and "1 unchanged" in out["notes"]
    assert conn.execute("SELECT COUNT(*) FROM posts WHERE last_run_id = 'r2'").fetchone()[0] == 3


def test_link_diff_poll(conn):
    add(conn, HUB)
    se = "https://acme.example/careers/jobs/software-developer-1234"
    plain = "https://acme.example/careers/jobs/7788"
    routes = {HUB: (200, html("links")), se: (200, html("detail_jsonld")), plain: (200, html("detail_plain"))}
    S, calls = fake(routes)
    out = careers.fetch(P, None, conn=conn, run_id="r1", session_factory=S)
    # sales-manager is dropped on its anchor text without a request; 9900 answers 404
    assert sorted(pages(calls)) == sorted([HUB, se, plain, "https://acme.example/careers/jobs/9900"])
    assert (out["kept"], out["new"], out["needs_extraction"]) == (1, 2, 1)
    assert out["dropped"]["role"] == 1 and "links 1" in out["notes"]
    kept = conn.execute("SELECT * FROM posts WHERE stage = 'fetched'").fetchone()
    assert (kept["title"], kept["location_raw"], kept["url"], kept["board_key"]) == (
        "Software Developer", "Burnaby, BC, Canada", se, "acme.example/careers")
    raw = conn.execute("SELECT r.url, r.trimmed_text FROM raw_pages r JOIN posts p ON p.id = r.post_id").fetchone()
    assert raw[0] == plain and "Machine Learning Engineer" in raw[1] and "Copyright" not in raw[1] and "tracking" not in raw[1]
    np = conn.execute("SELECT title, company, extra FROM posts WHERE stage = 'needs_extraction'").fetchone()
    assert np["title"] is None and np["company"] == "Acme" and json.loads(np["extra"]) == {"link_text": "View job"}

    # next poll: one link gone, one new; only the new one is fetched
    new = "https://acme.example/careers/jobs/qa-engineer-4321"
    hub2 = html("links").replace('<li><a href="/careers/jobs/7788">View job</a></li>',
                                 '<li><a href="/careers/jobs/qa-engineer-4321">QA Engineer</a></li>')
    S2, calls2 = fake({HUB: (200, hub2), new: (200, html("detail_plain"))})
    out2 = careers.fetch(P, None, conn=conn, run_id="r2", session_factory=S2)
    assert pages(calls2) == [HUB, new]
    assert (out2["gone"], out2["needs_extraction"]) == (1, 1)
    assert conn.execute("SELECT last_run_id FROM posts WHERE url = ?", (se,)).fetchone()[0] == "r2"


def test_detail_cap_defers_the_rest(conn, monkeypatch):
    monkeypatch.setattr(careers, "MAX_DETAILS", 1)
    add(conn, HUB)
    se = "https://acme.example/careers/jobs/software-developer-1234"
    S, calls = fake({HUB: (200, html("links"), {"ETag": '"x"'}), se: (200, html("detail_jsonld"))})
    out = careers.fetch(P, None, conn=conn, run_id="r1", session_factory=S)
    assert pages(calls) == [HUB, se] and "2 new links deferred" in out["notes"]
    page = conn.execute("SELECT * FROM careers_pages").fetchone()
    assert page["page_hash"] is None and page["etag"] is None          # next poll can't skip the deferred links
    S2, calls2 = fake({HUB: (200, html("links")), "https://acme.example/careers/jobs/7788": (200, html("detail_plain"))})
    careers.fetch(P, None, conn=conn, run_id="r2", session_factory=S2)
    assert pages(calls2) == [HUB, "https://acme.example/careers/jobs/7788"]


def test_embed_poll_routes_boards_to_registry(conn):
    add(conn, "https://acme.example/work")
    S, calls = fake({"https://acme.example/work": (200, html("embed"))})
    out = careers.fetch(P, None, conn=conn, run_id="r1", session_factory=S)
    assert (out["fetched"], out["new"]) == (0, 0)
    assert "embed 1" in out["notes"] and "2 new ATS boards routed" in out["notes"]
    gh = conn.execute("SELECT * FROM boards WHERE id = 'greenhouse:acmeco'").fetchone()
    assert gh["company"] == "Acme" and json.loads(gh["discovered_from"]) == ["careers"] and gh["pinned"] == 1
    assert pages(calls) == ["https://acme.example/work"]             # the ATS board itself is never fetched here


def test_block_stops_that_host_only(conn):
    add(conn, "https://blocked.example/careers", "B")
    add(conn, HUB)
    S, calls = fake({"https://blocked.example/careers": (403, "denied"), HUB: (200, html("jsonld"))})
    out = careers.fetch(P, None, conn=conn, run_id="r1", session_factory=S)
    assert out["blocked"] == 1 and "blocked.example" in out["notes"] and out["kept"] == 2
    page = conn.execute("SELECT blocked_at, blocked_reason FROM careers_pages WHERE url LIKE '%blocked%'").fetchone()
    assert page["blocked_at"] and page["blocked_reason"] == "403"
    S2, calls2 = fake({HUB: (200, html("jsonld"))})
    out2 = careers.fetch(P, None, conn=conn, run_id="r2", session_factory=S2)
    assert not any("blocked.example" in u for u, _ in calls2) and "1 skipped as blocked" in out2["notes"]
    careers.add_page(conn, "https://blocked.example/careers")        # the owner re-adds it: block cleared
    assert conn.execute("SELECT blocked_at FROM careers_pages WHERE url LIKE '%blocked%'").fetchone()[0] is None


def test_all_blocked_raises(conn):
    add(conn, HUB)
    S, _ = fake({HUB: (200, "<html><head><title>Just a moment...</title></head></html>")})
    with pytest.raises(Blocked):
        careers.fetch(P, None, conn=conn, run_id="r1", session_factory=S)


def test_robots_disallow_is_honoured(conn):
    add(conn, HUB)
    S, calls = fake({"https://acme.example/robots.txt": (200, "User-agent: *\nDisallow: /careers\n"),
                     HUB: (200, html("jsonld"))})
    out = careers.fetch(P, None, conn=conn, run_id="r1", session_factory=S)
    assert pages(calls) == [] and "1 robots-disallowed" in out["notes"]
    assert conn.execute("SELECT fail_count FROM boards").fetchone()[0] == 1


def test_missing_page_counts_toward_missing(conn):
    add(conn, HUB)
    for i in range(registry.MISSING_AFTER):
        S, _ = fake({})
        out = careers.fetch(P, None, conn=conn, run_id=f"r{i}", session_factory=S)
    assert "1 missing" in out["notes"]
    assert conn.execute("SELECT status FROM boards").fetchone()[0] == "missing"


def test_anchor_text_keeps_word_breaks():
    a = careers.analyse('<a href="/jobs/ml-engineer-ads_1"><div>ML Engineer - Ads</div><span>Remote</span></a>',
                        "https://x.example/careers", FETCHED)
    assert list(a["links"].values()) == ["ML Engineer - Ads Remote"]


def test_no_write_transaction_held_across_requests(conn):
    """ELM-57: parallel fetchers share the database, so no request may run inside an open write transaction."""
    add(conn, HUB)
    se = "https://acme.example/careers/jobs/software-developer-1234"
    plain = "https://acme.example/careers/jobs/7788"
    hub = html("links").replace("</body>", '<iframe src="https://boards.greenhouse.io/embed/job_board?for=acme"></iframe></body>')
    routes = {HUB: (200, hub), se: (200, html("detail_jsonld")), plain: (200, html("detail_plain"))}
    held = []

    class Session:
        def get(self, url, headers=None, timeout=None):
            held.append((url, conn.in_transaction))
            return Resp(url, *routes[url]) if url in routes else Resp(url, 404, "not found")

    careers.fetch(P, None, conn=conn, run_id="r1", session_factory=Session)
    assert conn.execute("SELECT 1 FROM boards WHERE id = 'greenhouse:acme'").fetchone()   # a write before the details
    assert held and not [u for u, t in held if t]
