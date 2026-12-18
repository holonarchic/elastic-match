"""elastic_match.resume: ID-only selections, verbatim brand text, modular Typst template, variants (decision 31)."""
import copy
import json
from pathlib import Path

import pytest

from elastic_match import brand, db, resume

SAMPLE = Path(__file__).parent / "fixtures" / "brand_sample.yaml"
B = brand.load(SAMPLE)

GOOD = {
    "experience": [
        {"role": "role-bank", "bullets": ["role-bank.b2", "role-bank.b1"]},
        {"role": "role-consult", "bullets": ["role-consult.b1"]}],
    "projects": [{"project": "proj-pipe", "bullets": ["proj-pipe.b1"]}],
    "education": [{"id": "edu-ms"}, {"id": "edu-bsc", "notes": []}],
    "skills": ["kotlin", "python", "docker", "android"],
    "achievements": ["ach-hack"],
}


def sel(**changes):
    s = copy.deepcopy(GOOD)
    s.update(changes)
    return s


def test_good_selection_copies_brand_text_verbatim_in_selected_order():
    data, problems = resume.check(GOOD, B)
    assert problems == []
    job = data["experience"][0]
    assert (job["company"], job["span"], job["location"]) == ("Example Bank", "Jun. 2025 – Present", "Toronto, ON")
    t = job["titles"][0]
    assert t["title"] == "Android Developer"
    assert t["bullets"] == [x.text for x in reversed(B.roles[0].bullets)]   # verbatim, in the selection's order
    assert t["stack"] == ["Kotlin", "Android SDK"]                          # from the chosen bullets' brand skills
    assert data["experience"][1]["span"] == "May 2024 – May 2025"
    assert data["extras"] == [("Languages", ["Kotlin", "Python"]), ("Technologies", ["Docker", "Android SDK"]),
                              ("Awards", ["Won a regional hackathon"])]
    assert data["extras_title"] == "Skills"
    assert data["sections"] == ["experience", "projects", "education", "extras"]
    assert data["contact"] == ["sam@example.com", "Vancouver, BC", "github.com/example"]
    assert "555-0100" not in json.dumps(data) and "headline" not in data and "summary" not in data


@pytest.mark.parametrize("bad, needle", [
    (sel(summary={"text": "Seasoned developer"}), "summary: not allowed"),
    (sel(experience=[{"role": "role-bank", "bullets": [{"text": "Served 3 million customers"}]}]), "valid string"),
    (sel(experience=[{"role": "role-bank", "bullets": ["role-bank.b1"], "title": "Senior Android Lead"}]),
     "title: not allowed"),
    (sel(experience=[{"role": "role-bank", "bullets": ["role-consult.b1"]}]), "not bullets of role-bank"),
    (sel(experience=[{"role": "role-google", "bullets": []}]), "unknown role id"),
    (sel(experience=[{"role": "role-bank", "bullets": ["role-bank.b1", "role-bank.b1"]}]), "listed twice"),
    (sel(experience=[]), "at least 1"),
    (sel(experience=[{"role": "role-bank", "bullets": ["role-bank.b1"] * 6}]), "at most 5"),
    (sel(skills=["kotlin", "rust"]), "skills: unknown ids ['rust']"),
    (sel(education=[{"id": "edu-ms", "notes": ["role-bank.b1"]}]), "not bullets of edu-ms"),
    (sel(layout="summary-first"), "layout"),
    (sel(template="fancy"), "unknown 'fancy'"),
])
def test_text_or_bad_ids_are_rejected(bad, needle):
    data, problems = resume.check(bad, B)
    assert data is None and any(needle in p for p in problems), problems


def test_role_with_no_bullets_prints_title_only():
    data, problems = resume.check(sel(experience=[{"role": "role-bank", "bullets": ["role-bank.b1"]},
                                                  {"role": "role-consult"}]), B)
    assert problems == [] and data["experience"][1]["titles"][0]["bullets"] == []


def test_layouts_and_empty_sections():
    data, _ = resume.check(sel(layout="education-first", projects=[], skills=[], achievements=[]), B)
    assert data["sections"] == ["education", "experience"]


def test_consecutive_roles_at_one_employer_group_as_promotions():
    b = brand.Brand.model_validate({**B.model_dump(), "roles": [
        {**B.roles[0].model_dump(), "title": "Senior Android Developer", "start": "2026-01"},
        {**B.roles[1].model_dump(), "employer": "Example Bank", "title": "Android Developer",
         "start": "2025-01", "end": "2025-12"}]})
    data, problems = resume.check(sel(experience=[{"role": "role-bank", "bullets": ["role-bank.b1"]},
                                                  {"role": "role-consult", "bullets": ["role-consult.b1"]}]), b)
    assert problems == []
    (job,) = data["experience"]
    assert job["span"] == "Jan. 2025 – Present" and [t["title"] for t in job["titles"]] == \
        ["Senior Android Developer", "Android Developer"]


def test_escape_keeps_markup_out():
    assert resume.typst_escape("C# at $5 // https://a_b") == r"C\# at \$5 \/\/ https:\/\/a\_b"
    assert resume.typst_escape("= heading") == r"\= heading"
    assert resume.typst_escape("on-device") == r"on\-device"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(brand, "BRAND", SAMPLE)
    monkeypatch.setattr(brand, "INVENTORY", tmp_path / "inventory.md")
    monkeypatch.setattr(resume, "OUT", tmp_path / "resumes")
    monkeypatch.setattr(db, "LOGS", tmp_path / "logs")
    brand.write_inventory(B)
    c = db.connect(tmp_path / "t.db")
    db.upsert_post(c, "s", "1", {"company": "Acme", "title": "Android Developer", "url": "https://x/1",
                                 "description_text": "Kotlin. Android."}, run_id="r", profile="tech-vancouver")
    yield c, db.post_id("s", "1")
    c.close()


def test_pull_gives_post_inventory_and_layouts(env):
    conn, pid = env
    out = resume.pull(conn, pid)
    assert out["status"] == "ok" and out["post"]["title"] == "Android Developer"
    assert out["templates"] == ["sheets"] and out["layouts"] == ["work-first", "education-first"]
    assert resume.pull(conn, "nope")["status"] == "not_found"


def _pdf_text(path):
    pypdf = pytest.importorskip("pypdf")
    p = Path(path) if Path(path).is_absolute() else db.ROOT / path
    return "".join("".join(pg.extract_text() for pg in pypdf.PdfReader(p).pages).split())


def test_save_renders_compiles_and_records_variant(env):
    pytest.importorskip("typst")
    conn, pid = env
    out = resume.save(conn, sel(post_id=pid), model="sonnet")
    assert out["status"] == "ok", out
    assert out.get("compile_error") is None and out["pdf"] and out["pages"] == 1
    v = conn.execute("SELECT * FROM variants WHERE id = ?", (out["variant_id"],)).fetchone()
    assert v["post_id"] == pid and v["template"] == "sheets" and v["brand_version"] == brand.version(SAMPLE)
    assert v["schema_version"] == resume.SCHEMA_VERSION
    flat = _pdf_text(out["pdf"])   # pypdf splits words at kerning; compare without whitespace
    for needle in ("Sam Example", "WORK EXPERIENCE", "Example Bank", "Present", B.roles[1].bullets[0].text,
                   "Stack:", "github.com/example", "EDUCATION", "Languages:"):
        assert needle.replace(" ", "") in flat, (needle, flat[:400])
    assert "555" not in flat and "Mobileanddatadeveloper" not in flat   # no private phone, no headline
    # same selection -> same variant id (idempotent); rebuild works from the snapshot
    assert resume.save(conn, sel(post_id=pid))["variant_id"] == out["variant_id"]
    Path(out["typ"] if Path(out["typ"]).is_absolute() else db.ROOT / out["typ"]).unlink()
    assert resume.rebuild(conn, out["variant_id"])["status"] == "ok"


def test_over_one_page_is_rejected_and_not_recorded(env, monkeypatch):
    pytest.importorskip("typst")
    conn, pid = env
    monkeypatch.setitem(resume.LIMITS, "max_pages", 0)
    out = resume.save(conn, sel(post_id=pid))
    assert out["status"] == "rejected" and "drop bullets" in out["problems"][0]
    assert conn.execute("SELECT COUNT(*) FROM variants").fetchone()[0] == 0


def test_save_rejects_and_records_nothing(env):
    conn, pid = env
    out = resume.save(conn, sel(post_id=pid, skills=["cobol"]))
    assert out["status"] == "rejected" and conn.execute("SELECT COUNT(*) FROM variants").fetchone()[0] == 0
    assert resume.save(conn, sel(post_id=pid, template="fancy"))["status"] == "rejected"


def test_brand_takes_certifications_interests_and_education_city():
    d = B.model_dump()
    d["education"][0]["location"] = "Burnaby, BC"
    d["certifications"] = [{"id": "cert-aws", "name": "AWS Cloud Practitioner", "issuer": "AWS", "date": "2024"}]
    d["interests"] = [{"id": "int-climb", "name": "Bouldering"}]
    b = brand.Brand.model_validate(d)
    inv = brand.inventory_text(b)
    assert "[cert-aws] AWS Cloud Practitioner, AWS (2024)" in inv and "[int-climb] Bouldering" in inv
    assert "Simon" not in inv and "Burnaby, BC" in inv
    data, problems = resume.check(sel(certifications=["cert-aws"], interests=["int-climb"]), b)
    assert problems == [] and data["education"][0]["location"] == "Burnaby, BC"
    assert data["extras_title"] == "Certifications, Skills & Interests"
    assert data["extras"][0] == ("Certifications", ["AWS Cloud Practitioner (AWS)"])
    assert data["extras"][-1] == ("Interests", ["Bouldering"])
