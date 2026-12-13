"""Profile tech-vancouver: cases from real titles and locations seen in the 2026-11 probes.
The last tests use a throwaway non-tech profile to prove the code is domain-agnostic.
Run: python -m pytest tests"""
import pytest

from elastic_match.search_map import load, normalize_title

sm = load("tech-vancouver")


@pytest.mark.parametrize("title,intent", [
    ("Junior Software Developer", "software"),
    ("Intermediate Software Engineer (Agentic AI)", "software"),
    ("Intermediate Software Engineer (Agentic AI)", "ai"),
    (".NET Developer", "software"),
    ("Developer, Device Trust", "software"),
    ("Founding Backend Engineer", "software"),
    ("Software Engineer, Fullstack", "software"),
    ("Engineer II", "software"),
    ("Forward Deployed Engineer", "software"),
    ("Member of Technical Staff", "software"),
    ("Senior Android Developer", "mobile"),
    ("iOS Engineer", "mobile"),
    ("Software Engineer, Mobile", "mobile"),
    ("Data Engineer", "data"),
    ("Software Engineer (Data Platform)", "data"),
    ("Analytics Engineer", "data"),
    ("ML Engineer", "ai"),
    ("Machine Learning Engineer", "ai"),
    ("AI Builder", "ai"),
    ("Applied Scientist", "ai"),
    ("Unity Game Developer / Technical Co-Founder", "game"),
    ("Gameplay Programmer", "game"),
    ("QA Engineer", "qa"),
    ("ClickHouse QA Engineer (Python)", "qa"),
    ("SDET", "qa"),
    ("Embedded Software Engineer", "software"),        # override beats the exclusion
    ("senior-android-developer", "mobile"),             # JobFairr slug form
    ("Staff Engineer (Platform)", "software"),
    ("Founding Engineer (CTO Track)", "software"),
    ("Senior Full-Stack Engineer, Annotation Platform", "software"),
    ("Senior Database Engineer", "data"),
])
def test_role_in(title, intent):
    assert intent in sm.match_title(title)


@pytest.mark.parametrize("title", [
    "Account Executive",
    "Mechanical Engineer",
    "Electrical Engineer",
    "Sales Engineer",
    "Field Service Technician",
    "Business Development Representative",
    "AI Trainer (Python)",
    "Data Annotation Specialist",
    "Research Associate, Antibody Discovery",
    "Product Manager",
    "Data Analyst",                                     # not a target family
    "Recruiter, Engineering",
    "DevOps Engineer",                                  # devops intent disabled by default
    "Senior Security Engineer",                         # security intent disabled by default
    "Senior Developer Marketing Manager, Lifecycle",
])
def test_role_out(title):
    assert sm.match_title(title) == ()


def test_seniority_is_never_filtered():
    for t in ["Staff Software Engineer", "Principal Engineer", "Senior Data Engineer", "Lead Android Developer"]:
        assert sm.match_title(t), t


@pytest.mark.parametrize("loc,scope", [
    ("Vancouver, BC", "vancouver"),
    ("Burnaby, British Columbia, Canada", "vancouver"),
    ("Vancouver", "vancouver"),
    ("Hybrid - Vancouver", "vancouver"),
    ("Remote - Canada", "canada_remote"),
    ("Remote (US or Canada)", "canada_remote"),
    ("Toronto, ON / Remote", "canada_remote"),
    ("CAN remote", "canada_remote"),
    ("Remote - North America", "wide_remote"),
    ("Remote worldwide", "wide_remote"),
    ("Remote - US", "excluded_remote"),
    ("Remote, United States", "excluded_remote"),
    ("Buenos Aires, Argentina remote", "excluded_remote"),
    ("Remote", "remote_unscoped"),
    ("  remote", "remote_unscoped"),
    ("New York City remote", "excluded_remote"),
    ("Remote - Poland", "excluded_remote"),
    ("Korea  remote", "excluded_remote"),
    ("Remote (United States | Canada)  remote", "canada_remote"),
    ("Toronto, Ontario", "other_canada"),
    ("Vancouver, WA", "none"),
    ("San Francisco, CA", "none"),
    ("Ontario, CA", "other_canada"),   # ambiguous Ontario (California vs Canada); dropped either way
])
def test_location_scope(loc, scope):
    assert sm.location_scope(loc) == scope


def test_include():
    assert sm.include("Software Engineer", "Vancouver, BC").keep
    assert sm.include("Software Engineer", "Remote").keep                       # unscoped kept, tagged
    m = sm.include("Software Engineer", "Remote - US")
    assert not m.keep and m.reason == "location"
    m = sm.include("Account Executive", "Vancouver, BC")
    assert not m.keep and m.reason == "role"
    assert not sm.include("Software Engineer", "Toronto, ON").keep


def test_prefilter_text():
    assert sm.prefilter_text("Acme | Senior Backend Engineer | REMOTE (Canada) | $150k")
    assert not sm.prefilter_text("Acme | Account Executive | Vancouver")
    assert not sm.prefilter_text("Acme | Backend Engineer | ONSITE San Francisco")


def test_plans_only_enabled_and_mapped():
    wf = sm.plan("wellfound")
    assert "android-developer" in wf["mobile"] and "devops" not in wf
    assert sm.plan("builtin")["data"] == ["/jobs/data-analytics/data-engineering"]
    assert "software engineer" in sm.plan("hiringcafe")["software"]
    assert sm.plan("greenhouse") == {}


def test_normalize():
    assert normalize_title("Sr. Software Engineer (Back-End) | Remote") == "sr. software engineer back end remote"


RETAIL = r"""
name = "retail-test"
[intents.cashier]
include = ['\b(cashier|sales associate|barista|crew member)\b']
queries = ["cashier"]
[location]
[[location.rules]]
scope = "local"
keep = true
match = '\b(kelowna|west kelowna)\b'
[sources.indeed_like]
mode = "native"
params_from = "queries"
"""


def test_agnostic_other_domain(tmp_path):
    f = tmp_path / "retail.toml"
    f.write_text(RETAIL, encoding="utf-8")
    p = load(f)
    assert p.include("Barista (Part-time)", "Kelowna, BC").keep
    assert p.include("Software Engineer", "Kelowna, BC").reason == "role"
    assert p.include("Cashier", "Vancouver, BC").reason == "location"
    assert p.plan("indeed_like") == {"cashier": ["cashier"]}
    assert not p.uses("wellfound")


def test_no_location_rules_means_anywhere(tmp_path):
    f = tmp_path / "anywhere.toml"
    f.write_text("[intents.x]\ninclude = ['\\bnurse\\b']\n", encoding="utf-8")
    p = load(f)
    assert p.include("Registered Nurse", "Anywhere on Earth").keep
    assert p.prefilter_text("We need a nurse")


def test_profile_defines_the_source_set(tmp_path):
    """ELM-56: a source runs only when the profile lists it, and enabled = false switches it off."""
    f = tmp_path / "s.toml"
    f.write_text("[intents.x]\ninclude = ['x']\n"
                 "[sources.greenhouse]\nmode = 'local'\n"
                 "[sources.lever]\nenabled = true\nmode = 'local'\n"
                 "[sources.workday]\nenabled = false\nmode = 'native'\n[sources.workday.params]\nx = ['x']\n"
                 "[sources.ashby]\nmode = 'off'\n", encoding="utf-8")
    p = load(f)
    assert p.source_set() == ["greenhouse", "lever"]
    assert not p.uses("workday") and p.plan("workday") == {"x": ["x"]}    # vocabulary kept while off
    assert not p.uses("careers")


def test_shipped_profiles_name_their_source_set():
    for name in ("tech-vancouver", "career-projection"):
        p = load(name)
        assert {"greenhouse", "lever", "ashby"} <= set(p.source_set())
        assert all("enabled" in s for s in p.sources().values()), name
