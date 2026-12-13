"""elastic_match.drift: brand SoT vs. portfolio, GitHub and resume (M7). Fully offline."""
import json
from pathlib import Path

import pytest

from elastic_match import brand, drift

FIX = Path(__file__).parent / "fixtures"
SAMPLE = FIX / "brand_sample.yaml"
PORTFOLIO = FIX / "portfolio_sample.js"
GITHUB = FIX / "github_sample.json"
CONTACT = ["555-0100", "5550100", "555) 555", "1 Private Lane", "sam@example.com"]

CLEAN_JS = """
const greeting = { username: "Sam Example", subTitle: emoji("Mobile and data developer") };
const socialMediaLinks = { github: "https://github.com/example", display: true };
const skillsSection = { softwareSkills: [ {skillName: "Kotlin"}, {skillName: "Python"}, {skillName: "Android SDK"},
  {skillName: "Docker"} ], display: true };
const educationInfo = { display: true, schools: [
  { schoolName: "Example University", subHeader: "Master of Science in Computer Science", duration: "2022 - 2024" },
  { schoolName: "Example University", subHeader: "Bachelor of Science in Computer Science", duration: "2018 - 2022" } ] };
const workExperiences = { display: true, experience: [
  { role: "Android Developer", company: "Example Bank", date: "June 2025 – Present",
    descBullets: ["Built Kotlin features for a banking app used by 2 million customers"] },
  { role: "Software Developer", company: "Example Consulting", date: "May 2024 – May 2025", descBullets: [] } ] };
const bigProjects = { projects: [ { projectName: "Pipeline Lab", projectDesc: "Containerized data pipeline.",
  footerLink: [{name: "View", url: "https://github.com/example/pipeline-lab"}] } ], display: true };
"""


def _no_contact(obj):
    raw = json.dumps(obj, ensure_ascii=False)
    for v in CONTACT:
        assert v not in raw, v


def _items(out, target, kind=None):
    return [i for i in out["targets"][target]["items"] if kind is None or i["kind"] == kind]


@pytest.mark.parametrize("s, want", [
    ("April 2025 – Present", ("2025-04", None, True)),
    ("September 2024 - April 2026", ("2024-09", "2026-04", False)),
    ("May 2021 – December 2021", ("2021-05", "2021-12", False)),
    ("2018 - 2022", ("2018", "2022", False)),
    ("Sep. 2019 to Now", ("2019-09", None, True)),
    (None, (None, None, False)),
])
def test_parse_range(s, want):
    assert drift.parse_range(s) == want


def test_parse_portfolio_fixture():
    p = drift.parse_portfolio(PORTFOLIO.read_text(encoding="utf-8"))
    assert p["name"] == "Sam Example"
    assert [r["company"] for r in p["roles"]] == ["Example Consulting Inc.", "Old Widgets Corp"]
    assert p["roles"][0]["date"] == "May 2024 – Present" and len(p["roles"][0]["bullets"]) == 2
    assert [s["degree"] for s in p["schools"]][0] == "Master of Science in Computer Science"
    assert p["skills"] == ["Python", "Docker", "Haskell"]
    assert p["achievements_visible"] is False and p["achievements"][0]["title"] == "Google Code-In Finalist"
    assert p["sections"] == {"blogSection": {"visible": False, "entries": 1}, "talkSection": {"visible": True, "entries": 1}}


def test_parse_real_portfolio_shape():
    real = drift.PORTFOLIO
    if not real.exists():
        pytest.skip("no local developerFolio")
    p = drift.parse_portfolio(real.read_text(encoding="utf-8"))
    assert p["roles"] and p["schools"] and p["skills"]


def test_drift_found_against_fixtures():
    out = drift.run(SAMPLE, PORTFOLIO, github_json=GITHUB)
    assert out["status"] == "drift" and drift.exit_code(out) == 1
    _no_contact(out)
    stale = [i["item"] for i in _items(out, "portfolio", "stale")]
    assert any("Example Consulting" in s and "Present" in s and "2025-05" in s for s in stale)
    foreign = [i["item"] for i in _items(out, "portfolio", "foreign")]
    assert any("Old Widgets Corp" in s for s in foreign)                 # employer not in the brand
    assert any("quantum compiler" in s for s in foreign)                 # unsupported claim
    assert any("Haskell" in s for s in foreign) and any("Moon Base" in s for s in foreign)
    assert any("talkSection" in s for s in foreign)                     # visible template section
    assert any("'60'" in i["item"] for i in _items(out, "portfolio", "contradictory"))
    missing = {i.get("fact") for i in _items(out, "portfolio", "missing")}
    assert {"role-bank", "kotlin", "android"} <= missing
    exposed = _items(out, "portfolio", "exposed")
    assert len(exposed) == 1 and "phone" in exposed[0]["item"]
    # hidden template content is reported but doesn't gate
    info = [i["item"] for i in out["targets"]["portfolio"]["info"]]
    assert any("Google Code-In" in s and "hidden" in s for s in info)
    assert not any("Google Code-In" in s for s in foreign)
    gh = [i["item"] for i in _items(out, "github")]
    assert any("bio is empty" in s for s in gh) and any("no profile README" in s for s in gh)
    assert any("Pipeline Lab: repo has no description" in s for s in gh)
    assert not any("public repos have no description" in s for s in gh)  # project repo not counted twice; fork ignored
    assert out["by_kind"]["exposed"] == 1 and out["counts"]["portfolio"] == len(_items(out, "portfolio"))


def test_clean_portfolio_offline_is_exit_0(tmp_path):
    js = tmp_path / "portfolio.js"
    js.write_text(CLEAN_JS, encoding="utf-8")
    out = drift.run(SAMPLE, js, offline=True)
    assert out["targets"]["portfolio"]["items"] == [], out
    assert out["status"] == "clean" and drift.exit_code(out) == 0
    assert out["targets"]["github"] == {"status": "skipped", "note": "offline"}


class _Resp:
    def __init__(self, status, payload=None, headers=None):
        self.status_code, self._p, self.headers = status, payload, headers or {}

    def json(self):
        return self._p

    def raise_for_status(self):
        if self.status_code >= 400:
            raise drift.requests.HTTPError(str(self.status_code))


class _Session:
    def __init__(self, routes):
        self.routes, self.seen = routes, []

    def get(self, url, headers=None, timeout=None):
        self.seen.append(url)
        for k, v in self.routes.items():
            if k in url:
                return v
        return _Resp(404)


def test_github_user_comes_from_brand_and_rate_limit_is_incomplete(tmp_path):
    js = tmp_path / "portfolio.js"
    js.write_text(CLEAN_JS, encoding="utf-8")
    s = _Session({"/users/example": _Resp(403, {}, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1800000000"})})
    out = drift.run(SAMPLE, js, session=s)
    assert s.seen[0] == "https://api.github.com/users/example"
    assert out["targets"]["github"]["status"] == "incomplete" and "rate limit" in out["targets"]["github"]["note"]
    assert out["status"] == "incomplete" and drift.exit_code(out) == 2


def test_github_live_shape_parsed(tmp_path):
    data = json.loads(GITHUB.read_text(encoding="utf-8"))
    readme = "# Sam Example\n"
    import base64
    s = _Session({"/repos/example/example/readme": _Resp(200, {"content": base64.b64encode(readme.encode()).decode()}),
                  "/repos?": _Resp(200, data["repos"]), "/users/example": _Resp(200, data["user"])})
    got = drift.fetch_github("example", s)
    assert got["readme"] == readme and len(got["repos"]) == 3
    res = drift.check_github(got, brand.load(SAMPLE), applied_readme="# Something else\n")
    assert any(i["what"] == "readme" and i["kind"] == "stale" for i in res["items"])


def test_github_company_and_contact_checks():
    b = brand.load(SAMPLE)
    data = {"user": {"name": "Sam Example", "bio": "Mobile and data developer", "company": "Example Bank",
                     "email": "someone@else.example"}, "repos": [], "readme": "# hi"}
    res = drift.check_github(data, b)
    assert [i["what"] for i in res["items"]] == ["repo", "contact"]  # pipeline-lab missing; email differs
    out = drift.redact(res, b)
    assert "someone@else.example" not in json.dumps(out)


def test_resume_text(monkeypatch, tmp_path):
    text = ("Sam Example\n555-0100\nAndroid Developer, Example Bank Jun 2025 – Present\n"
            "Software Developer, Example Consulting May 2024 – Present\nExample University MS 2024")
    monkeypatch.setattr(drift, "pdf_text", lambda p: text)
    js = tmp_path / "portfolio.js"
    js.write_text(CLEAN_JS, encoding="utf-8")
    out = drift.run(SAMPLE, js, offline=True, resume="cv.pdf")
    items = out["targets"]["resume"]["items"]
    assert [i["fact"] for i in items] == ["role-consult"] and "Present" in items[0]["item"]
    _no_contact(out)
    monkeypatch.setattr(drift, "pdf_text", lambda p: None)
    out = drift.run(SAMPLE, js, offline=True, resume="cv.pdf")
    assert out["targets"]["resume"] == {"status": "skipped", "note": "pypdf not installed"}


def test_redact_keeps_dates():
    b = brand.load(SAMPLE)
    out = drift.redact({"x": "start 2024-09 vs brand 2024-09 - 2025-04, call (555) 555-0100 or sam@example.com"}, b)
    assert out["x"].startswith("start 2024-09 vs brand 2024-09 - 2025-04") and "555" not in out["x"]


def test_cli_offline(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(drift, "OUT", tmp_path / "drift")
    code = drift.main(["--file", str(SAMPLE), "--portfolio", str(PORTFOLIO), "--offline", "--db", str(tmp_path / "t.db")])
    raw = capsys.readouterr().out
    out = json.loads(raw)
    assert code == 1 and out["status"] == "drift"
    _no_contact(raw)
    saved = list((tmp_path / "drift").glob("drift-*.json"))
    assert len(saved) == 1
    _no_contact(saved[0].read_text(encoding="utf-8"))
