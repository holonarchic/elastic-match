"""elastic_match.tag and elastic_match.rank: rule tags, the hard filter, rule score and the LLM hand-off (decision 20)."""
import json
from datetime import datetime, timezone

import pytest

from elastic_match import db, rank, tag
from elastic_match.search_map import load

P = load("tech-vancouver")


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "LOGS", tmp_path / "logs")
    monkeypatch.setattr(rank, "BRAND", tmp_path / "brand" / "inventory.md")
    c = db.connect(tmp_path / "t.db")
    yield c
    c.close()


def add(conn, jid, stage="deduped", **f):
    base = {"company": "Acme", "title": "Software Developer", "location_raw": "Vancouver, BC", "city": "Vancouver",
            "region": "BC", "country": "CA", "url": "https://x/1"}
    db.upsert_post(conn, "s", jid, base | f, run_id="r1", profile="tech-vancouver")
    pid = db.post_id("s", jid)
    conn.execute("UPDATE posts SET stage = ? WHERE id = ?", (stage, pid))
    return pid


def row(conn, pid):
    return conn.execute("SELECT * FROM posts WHERE id = ?", (pid,)).fetchone()


# --- tags -----------------------------------------------------------------------------------

@pytest.mark.parametrize("title, level", [
    ("Software Engineer I, Backend", "junior"), ("Associate Software Engineer", "junior"),
    ("Junior Developer (Finance Systems)", "junior"), ("Software Engineer II - CIAM", "mid"),
    ("Intermediate Software Engineer", "mid"), ("Senior Software Engineer", "senior"),
    ("Sr. Android Developer", "senior"), ("Software Engineer III", "senior"), ("Staff Engineer", "staff"),
    ("Principal ML Engineer", "principal"), ("Tech Lead, Payments", "lead"), ("Engineering Manager", "manager"),
    ("Senior Manager, Data", "manager"), ("Director of Engineering", "director"), ("Software Engineer Intern", "intern"),
    ("AI Automation Co-op (Spring 2027)", "intern"), ("Software Engineer", "unknown"), ("Android Developer", "unknown"),
])
def test_seniority(title, level):
    assert tag.seniority(title) == level


@pytest.mark.parametrize("text, years", [
    ("You have 3+ years of professional experience building apps.", 3),
    ("2-4 years experience with Kotlin; 5+ years working in finance is a plus", 2),
    ("Minimum of five years of industry experience", 5),
    ("We were founded 10 years ago.", None),
    (None, None),
])
def test_years_min(text, years):
    assert tag.years_min(text) == years


def test_tag_stage(conn):
    pid = add(conn, "1", title="Junior Android Developer", description_text="2+ years of experience building apps")
    other = add(conn, "2", stage="normalized")
    out = tag.tag(conn)
    assert out == {"stage": "tag", "run_id": None, "source": None, "tagged": 1, "seniority": {"junior": 1}}
    assert tag.get_tags(conn, pid) == {"role": ["mobile", "software"], "scope": ["vancouver"], "seniority": ["junior"],
                                       "years_min": ["2"]}
    assert (row(conn, pid)["stage"], row(conn, other)["stage"]) == ("tagged", "normalized")


# --- hard filter + rule score ---------------------------------------------------------------

NOW = datetime(2026, 11, 22, tzinfo=timezone.utc)


def test_rule_score_uses_profile_weights():
    r = {"posted_at": "2026-11-20"}
    best = {"role": ["software"], "scope": ["vancouver"], "seniority": ["junior"], "years_min": ["2"]}
    assert rank.rule_score(r, best, P, NOW) == 100                    # 35 + 30 + 20 + 10 + 5
    weaker = {"role": ["qa"], "scope": ["remote_unscoped"], "seniority": ["senior"], "years_min": ["8"]}
    assert rank.rule_score({"posted_at": "2026-01-01"}, weaker, P, NOW) == 30   # 15 + 10 + 5


def test_hard_check(conn, monkeypatch):
    r = {"title": "Account Executive", "location_raw": "Vancouver, BC"}
    assert rank.hard_check(r, {}, P) == ["role"]
    r = {"title": "Director of Software Engineering", "location_raw": "Vancouver, BC"}
    assert rank.hard_check(r, {"seniority": ["director"]}, P) == []    # seniority doesn't gate by default (decision 8)
    p2 = type(P)(P.cfg | {"hard": {"include_rule": True, "exclude_seniority": ["director"]}})
    assert rank.hard_check(r, {"seniority": ["director"]}, p2) == ["seniority"]


def test_filter_keeps_everything_and_orders(conn):
    good = add(conn, "1", title="Junior Software Developer")
    senior = add(conn, "2", title="Senior Software Developer")
    wrong_place = add(conn, "3", title="Software Developer", location_raw="Toronto, ON", city="Toronto", region="ON")
    tag.tag(conn)
    out = rank.run_filter(conn)
    assert (out["checked"], out["passed"], out["failed"], out["reasons"], out["awaiting_llm"]) == (3, 2, 1, {"location": 1}, 2)
    assert (row(conn, good)["stage"], row(conn, wrong_place)["stage"]) == ("tagged", "scored")   # failed: no LLM read
    assert row(conn, wrong_place)["hard_reason"] == "location"
    ids = [x["id"] for x in rank.top(conn)]
    assert ids == [good, senior, wrong_place]                           # hard pass first, then score; nothing dropped
    assert rank.run_filter(conn)["checked"] == 0                        # idempotent


def test_shortlist_shows_the_place_that_matched(conn):
    locs = [{"city": "Toronto", "region": "ON", "country": "CA"}, {"city": "Vancouver", "region": "BC", "country": "CA"},
            {"city": "Ottawa", "region": "ON", "country": "CA"}]
    add(conn, "1", location_raw="Toronto; Vancouver; Ottawa", city="Toronto", region="ON", locations=locs,
        workplace="hybrid")
    tag.tag(conn)
    rank.run_filter(conn)
    assert rank.top(conn)[0]["summary"].startswith("Software Developer @ Acme · Vancouver, BC, CA +2; hybrid")


def test_shortlist_shows_the_matching_place_for_remote_posts(conn):
    locs = [{"city": "San Francisco", "region": "CA", "country": "US"}, {"city": None, "region": None, "country": "CA"}]
    add(conn, "1", location_raw="San Francisco; Remote - Canada", city="San Francisco", region="CA", country="US",
        locations=locs, workplace="remote", remote_scope=["CA"])
    tag.tag(conn)
    rank.run_filter(conn)
    assert rank.top(conn)[0]["summary"].startswith("Software Developer @ Acme · CA +1; remote (CA)")


# --- LLM hand-off ---------------------------------------------------------------------------

def test_pull_needs_the_brand(conn):
    assert rank.pull(conn)["status"] == "no_brand"


def test_pull_shards_and_save(conn):
    rank.BRAND.parent.mkdir(parents=True)
    rank.BRAND.write_text("# inventory\n- Android, Kotlin", encoding="utf-8")
    ids = [add(conn, str(i), title="Software Developer", description_text="Build things.\n\nWe are an equal opportunity "
               "employer.") for i in range(6)]
    tag.tag(conn)
    rank.run_filter(conn)
    a, b = rank.pull(conn, shard="0/2"), rank.pull(conn, shard="1/2")
    got_a, got_b = {p["post_id"] for p in a["posts"]}, {p["post_id"] for p in b["posts"]}
    assert got_a | got_b == set(ids) and not got_a & got_b
    assert a["posts"][0]["text"] == "Build things." and a["brand_version"] == rank.brand_version()
    target = ids[0]
    out = rank.save(conn, [{"post_id": target, "score": 82, "must_haves_met": ["Kotlin"], "explanation": "fits"},
                           {"post_id": ids[1], "score": 140}, {"post_id": "nope", "score": 50}], model="sonnet")
    assert (out["saved"], out["failed"]) == (1, 2)
    assert (row(conn, target)["stage"], row(conn, target)["rank_score"]) == ("scored", 82)
    fs = conn.execute("SELECT * FROM fit_scores").fetchone()
    assert (fs["score"], json.loads(fs["must_haves_met"]), fs["model"]) == (82, ["Kotlin"], "sonnet")
    assert target not in {p["post_id"] for p in rank.pull(conn, limit=50)["posts"]}
    assert rank.top(conn, limit=1)[0] == {"id": target, "rank": 82, "by": "llm", "pass": True,
                                          "summary": "Software Developer @ Acme · Vancouver, BC, CA · unknown"}


def brand(text):
    rank.BRAND.parent.mkdir(parents=True, exist_ok=True)
    rank.BRAND.write_text(text, encoding="utf-8")
    return rank.brand_version()


def ready(conn, n, start=0):
    """n hard-passed posts waiting for their first LLM read."""
    ids = [add(conn, str(i), description_text="Build things.") for i in range(start, start + n)]
    tag.tag(conn)
    rank.run_filter(conn)
    return ids


def pulled(conn, **kw):
    return [p["post_id"] for p in rank.pull(conn, **{"limit": 50} | kw)["posts"]]


def score(conn, scores):
    assert rank.save(conn, [{"post_id": k, "score": v} for k, v in scores.items()], "m")["failed"] == 0


def test_brand_change_makes_only_out_of_date_posts_pullable(conn):
    brand("v1")
    a, b, queued, dup, dropped, failed = ready(conn, 6)
    score(conn, {a: 40, b: 90, queued: 80, dup: 70, dropped: 60, failed: 50})
    for pid, stage in ((queued, "queued"), (dup, "duplicate"), (dropped, "dropped")):
        conn.execute("UPDATE posts SET stage = ? WHERE id = ?", (stage, pid))
    conn.execute("UPDATE posts SET hard_pass = 0 WHERE id = ?", (failed,))
    assert pulled(conn) == [] and rank.awaiting(conn) == {"unread": 0, "stale": 0}
    brand("v2")
    new = ready(conn, 1, start=6)
    assert pulled(conn) == [*new, b, a]                                 # never read first, then best score first
    assert rank.awaiting(conn) == rank.awaiting(conn, "tech-vancouver") == {"unread": 1, "stale": 2}
    assert rank.awaiting(conn, "other") == {"unread": 0, "stale": 0}
    assert rank.run_filter(conn)["awaiting_llm"] == 3
    score(conn, {b: 30})
    assert pulled(conn) == [*new, a]
    score(conn, {a: 35, new[0]: 20})
    assert pulled(conn) == [] and rank.run_filter(conn)["awaiting_llm"] == 0


def test_old_score_stays_until_replaced(conn):
    v1 = brand("v1")
    pid, = ready(conn, 1)
    assert rank.current_score(conn, pid) is None
    score(conn, {pid: 80})
    assert rank.current_score(conn, pid) == 80 and "stale" not in rank.top(conn)[0]
    v2 = brand("v2")
    assert pulled(conn) == [pid]
    assert (row(conn, pid)["stage"], row(conn, pid)["rank_score"]) == ("scored", 80)
    assert rank.current_score(conn, pid) is None
    top = rank.top(conn)[0]
    assert (top["rank"], top["by"], top["stale"]) == (80, "llm", True)
    score(conn, {pid: 55})                                             # same second as the first save
    assert rank.current_score(conn, pid) == row(conn, pid)["rank_score"] == 55 and "stale" not in rank.top(conn)[0]
    assert {r["brand_version"]: r["score"] for r in conn.execute("SELECT * FROM fit_scores")} == {v1: 80, v2: 55}
    brand("v1")                                                        # reverted: the rank is from v2, so read again
    assert pulled(conn) == [pid]
    score(conn, {pid: 75})
    assert pulled(conn) == [] and row(conn, pid)["rank_score"] == 75


def test_sharded_pulls_cover_every_stale_post_once(conn):
    brand("v1")
    ids = ready(conn, 20)
    score(conn, {pid: i for i, pid in enumerate(ids)})
    brand("v2")
    seen = []
    for s in ("0/3", "1/3", "2/3"):
        while batch := pulled(conn, shard=s, limit=3):
            assert batch == pulled(conn, shard=s, limit=3)
            seen += batch
            score(conn, {pid: 50 for pid in batch})
    assert len(seen) == 20 and set(seen) == set(ids)


def test_without_a_brand_nothing_is_stale(conn):
    brand("v1")
    read, _ = ready(conn, 2)
    score(conn, {read: 80})
    rank.BRAND.unlink()
    assert rank.pull(conn)["status"] == rank.save(conn, [], "m")["status"] == "no_brand"
    assert rank.awaiting(conn) == {"unread": 0, "stale": 0} and rank.current_score(conn, read) is None
    assert rank.run_filter(conn)["awaiting_llm"] == 1                   # the unread one, as before
    assert all("stale" not in x for x in rank.top(conn))


def test_trim_description():
    text = "Role: build apps.\n\nBenefits include dental.\n\nYou know Kotlin.\n\nWe are an Equal Opportunity Employer."
    assert rank.trim_description(text) == "Role: build apps.\n\nYou know Kotlin."
    assert rank.trim_description("word " * 2000, limit=50).endswith(" …")


# --- ban list and keyword rules (decision 23, from careerindex) -------------------------------

def _with_hard(**hard):
    import copy
    p = copy.copy(P)
    p.cfg = {**P.cfg, "hard": {"include_rule": True, **hard}}
    return p


def _fails(conn, profile, **f):
    pid = add(conn, f.pop("jid", "k1"), stage="tagged", **f)
    return rank.hard_check(row(conn, pid), {}, profile)


def test_ban_company_regex(conn):
    p = _with_hard(ban_companies=[r"^acme\b"])
    assert "banned_company" in _fails(conn, p, company="ACME Corp")
    assert "banned_company" not in _fails(conn, p, jid="k2", company="Not Acme")


def test_ban_domain_matches_host_and_subdomains(conn):
    p = _with_hard(ban_domains=["spam.example"])
    assert "banned_domain" in _fails(conn, p, apply_url="https://jobs.spam.example/apply/1")
    assert "banned_domain" in _fails(conn, p, jid="k2", url="https://www.spam.example/x")
    assert "banned_domain" not in _fails(conn, p, jid="k3", url="https://notspam.example/x")


def test_keywords_plain_and_regex(conn):
    p = _with_hard(require_keywords=["android", r"re:\bkotlin\b"], exclude_keywords=["c++"])
    assert "missing_keyword" in _fails(conn, p, title="Software Developer")
    assert _fails(conn, p, jid="k2", title="Android Developer") == []
    assert _fails(conn, p, jid="k3", title="Kotlin Software Developer") == []
    assert "excluded_keyword" in _fails(conn, p, jid="k4", title="Android Developer (C++)")
    assert "missing_keyword" in _fails(conn, p, jid="k5", title="Androidish Developer")  # not inside a word


def test_keyword_fields_can_search_description(conn):
    p = _with_hard(require_keywords=["kotlin"], keyword_fields=["title", "description_text"])
    assert _fails(conn, p, title="Software Developer", description_text="We use Kotlin daily.") == []


def test_banned_post_is_kept_and_ranked_last(conn, monkeypatch):
    p = _with_hard(ban_companies=["acme"])
    monkeypatch.setattr(rank, "load", lambda name: p)
    pid = add(conn, "k1", stage="tagged")
    out = rank.run_filter(conn)
    r = row(conn, pid)
    assert out["reasons"] == {"banned_company": 1}
    assert (r["stage"], r["hard_pass"], r["hard_reason"]) == ("scored", 0, "banned_company")


def test_status_shows_out_of_date_scores(conn, monkeypatch):
    from elastic_match import status
    monkeypatch.setattr(rank, "brand_version", lambda: "v2")
    monkeypatch.setattr(rank, "awaiting", lambda conn, profile=None: {"unread": 0, "stale": 3})
    assert status.resume_view(conn)["waiting"] == {"llm_rank_out_of_date": 3}
