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
    t = job["titles"][0]
    assert (job["company"], t["title"], t["location"]) == ("Example Bank", "Android Developer", "Toronto, ON")
    assert t["dates"] == {"start": "2025-06", "end": None, "current": True, "future": False}   # facts, not wording
    assert [x["text"] for x in t["bullets"]] == [x.text for x in reversed(B.roles[0].bullets)]   # verbatim, in order
    assert t["stack"] == ["Kotlin", "Android SDK"]                          # from the chosen bullets' brand skills
    assert data["skills"][0] == {"name": "Kotlin", "category": "language"}
    assert data["achievements"] == ["Won a regional hackathon"] and data["layout"] == "work-first"
    assert data["contact"] == {"phone": None, "city": "Vancouver, BC", "email": "sam@example.com"}   # public only
    assert data["links"] == {"github": "https://github.com/example"}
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
    (sel(experience=[{"role": "role-bank", "bullets": ["role-bank.b1"] * 6}]), "6 bullets, at most 5"),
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


def headings(typ):
    return [l[2:] for l in typ.splitlines() if l.startswith("= ")]


def test_layouts_order_sections_and_empty_ones_print_nothing():
    def of(**changes):
        data, problems = resume.check(sel(**changes), B)
        assert problems == []
        return headings(resume.render(data, "sheets"))
    assert of() == ["Work Experience", "Projects", "Education", "Technical Skills"]
    assert of(layout="skills-first") == ["Technical Skills", "Work Experience", "Projects", "Education"]
    assert of(layout="education-first", projects=[], skills=[], achievements=[]) == ["Education", "Work Experience"]


def test_consecutive_roles_at_one_employer_group_as_promotions():
    b = brand.Brand.model_validate({**B.model_dump(), "roles": [
        {**B.roles[0].model_dump(), "title": "Senior Android Developer", "start": "2026-01"},
        {**B.roles[1].model_dump(), "employer": "Example Bank", "title": "Android Developer",
         "start": "2025-01", "end": "2025-12"}]})
    data, problems = resume.check(sel(experience=[{"role": "role-bank", "bullets": ["role-bank.b1"]},
                                                  {"role": "role-consult", "bullets": ["role-consult.b1"]}]), b)
    assert problems == []
    (job,) = data["experience"]
    assert [t["title"] for t in job["titles"]] == ["Senior Android Developer", "Android Developer"]
    typ = resume.render(data, "sheets")
    assert "[January 2026 – Present]" in typ and "[January 2025 – December 2025]" in typ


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
    assert out["template"] == "sheets" and list(out["layouts"]) == ["work-first", "education-first", "skills-first"]
    assert out["default_layout"] == "work-first" and out["limits"]["max_pages"] == 1 and out["guidance"]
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
                   "Topics:", "GitHub:", "EDUCATION", "Languages:"):
        assert needle.replace(" ", "") in flat, (needle, flat[:400])
    assert "555" not in flat and "Mobileanddatadeveloper" not in flat   # no private phone, no headline
    # same selection -> same variant id (idempotent); rebuild works from the snapshot
    assert resume.save(conn, sel(post_id=pid))["variant_id"] == out["variant_id"]
    Path(out["typ"] if Path(out["typ"]).is_absolute() else db.ROOT / out["typ"]).unlink()
    assert resume.rebuild(conn, out["variant_id"])["status"] == "ok"


def test_over_one_page_is_rejected_and_not_recorded(env, monkeypatch):
    pytest.importorskip("typst")
    conn, pid = env
    style = resume.template_style("sheets")
    style["limits"]["max_pages"] = 0
    monkeypatch.setattr(resume, "template_style", lambda name: style)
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
    typ = resume.render(data, "sheets")
    assert "Certifications, Technical Skills & Interests" in headings(typ)
    assert "[Certifications:], [AWS Cloud Practitioner (AWS)]" in typ and "[Interests:], [Bouldering]" in typ


def test_bold_phrases_print_bold_and_stay_escaped():
    item = {"text": "Cut C# costs by 50% using C# tools", "bold": ["C#", "50%", "C# tools"]}
    assert [(x["text"], x["bold"]) for x in resume.segments(item)] == [
        ("Cut ", False), ("C#", True), (" costs by ", False), ("50%", True), (" using ", False), ("C# tools", True)]
    d = B.model_dump()
    d["roles"][0]["bullets"][0].update(text="Cut C# [x] & <b> costs", bold=["C#"])
    data, _ = resume.check(sel(experience=[{"role": "role-bank", "bullets": ["role-bank.b1"]}]),
                           brand.Brand.model_validate(d))
    assert r"- Cut #strong[C\#]; \[x\] & \<b\> costs" in resume.render(data, "sheets")


def test_template_covers_every_skill_category():
    from typing import get_args
    for name in resume.templates():
        shown = {c for g in resume.template_style(name)["skill_groups"] for c in g["categories"]}
        assert shown == set(get_args(brand.Skill.model_fields["category"].annotation))


def test_brand_rejects_bold_not_in_text():
    with pytest.raises(ValueError, match="bold phrases not in the text"):
        brand.Bullet(id="x.b1", text="Shipped the app", bold=["the apps"])
    assert brand.Bullet(id="x.b1", text="Shipped the app", bold=["the app"]).bold == ["the app"]


def test_education_prints_the_span_and_expected():
    d = B.model_dump()
    d["education"][0].update(start="2025-09", end="2099-04")
    data, _ = resume.check(sel(), brand.Brand.model_validate(d))
    typ = resume.render(data, "sheets")
    assert "#row[MS Computer Science][September 2025 – Expected April 2099]" in typ
    assert "#row[BSc Computer Science][2022]" in typ


def _lines(pdf):
    fitz = pytest.importorskip("fitz")
    p = Path(pdf) if Path(pdf).is_absolute() else db.ROOT / pdf
    return [(l["spans"][0]["origin"][1], "".join(s["text"] for s in l["spans"]))
            for b in fitz.open(p)[0].get_text("dict")["blocks"] for l in b.get("lines", [])]


def test_bullets_without_a_topics_line_do_not_overprint_the_title(tmp_path):
    pytest.importorskip("typst")
    d = B.model_dump()
    d["roles"][1]["bullets"][0]["skills"] = []          # no skills -> no Topics line between title and bullet
    b = brand.Brand.model_validate(d)
    data, problems = resume.check(sel(experience=[{"role": "role-consult", "bullets": ["role-consult.b1"]}]), b)
    assert problems == [] and data["experience"][0]["titles"][0]["stack"] == []
    typ = tmp_path / "resume.typ"
    typ.write_text(resume.render(data, "sheets"), encoding="utf-8")
    pdf, err = resume.compile_pdf(typ)
    assert err is None, err
    lines = _lines(pdf)
    title_y = next(y for y, t in lines if "May 2024" in t)
    bullet_y = next(y for y, t in lines if "Built Python data" in t)
    assert bullet_y - title_y > 10, (title_y, bullet_y)


def test_engine_has_no_styling_of_its_own(tmp_path, monkeypatch):
    """A template with nothing in common with `sheets` works, and only its own words reach the page (decision 32)."""
    t = tmp_path / "plain"
    t.mkdir()
    (t / "template.toml").write_text(
        'default_layout = "only"\n[layouts]\nonly = []\n[limits]\nmax_pages = 3\nbullets_per_item = 9\n', encoding="utf-8")
    (t / "resume.typ.j2").write_text(
        "{% for j in experience %}{% for r in j.titles %}{{ r.dates.start }}|{% for b in r.bullets %}{{ b.text }}|"
        "{% endfor %}{% endfor %}{% endfor %}", encoding="utf-8")
    monkeypatch.setattr(resume, "TEMPLATES", tmp_path)
    data, problems = resume.check({"template": "plain", "experience": [
        {"role": "role-consult", "bullets": ["role-consult.b1"]}]}, B)
    assert problems == [] and data["layout"] == "only"
    assert resume.render(data, "plain") == f"{resume.typst_escape('2024-05')}|{resume.typst_escape(B.roles[1].bullets[0].text)}|"
