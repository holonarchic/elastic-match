"""elastic_match.resume: truthfulness check, Typst rendering, variants (decision 23)."""
import copy
import io
import json
from pathlib import Path

import pytest

from elastic_match import brand, db, resume

SAMPLE = Path(__file__).parent / "fixtures" / "brand_sample.yaml"
B = brand.load(SAMPLE)

GOOD = {
    "template": "classic",
    "summary": {"text": "Android developer with Kotlin and Python data pipeline experience.",
                "facts": ["role-bank.b1", "role-consult.b1"]},
    "experience": [
        {"role": "role-bank", "bullets": [{"text": "Shipped Kotlin features for an app with 2 million customers",
                                           "facts": ["role-bank.b1"]}]},
        {"role": "role-consult", "bullets": [{"text": "Cut pipeline processing time by 40% with Python",
                                              "facts": ["role-consult.b1"]}]}],
    "projects": [{"project": "proj-pipe", "bullets": [{"text": "Containerized data pipeline app (Docker)",
                                                       "facts": ["proj-pipe.b1"]}]}],
    "skills": ["kotlin", "python", "docker"],
    "education": ["edu-ms"],
    "achievements": ["ach-hack"],
}


def sel(**changes):
    s = copy.deepcopy(GOOD)
    s.update(changes)
    return s


def test_good_selection_resolves_from_brand():
    data, problems = resume.check(GOOD, B)
    assert problems == []
    job = data["experience"][0]
    assert (job["company"], job["role"], job["start"], job["end"]) == ("Example Bank", "Android Developer", "Jun 2025", "Present")
    assert data["experience"][1]["end"] == "May 2025"
    assert data["skills"] == {"language": ["Kotlin", "Python"], "tool": ["Docker"]}
    assert "555-0100" not in json.dumps(data)   # private contact never reaches a resume


@pytest.mark.parametrize("bad, needle", [
    (sel(experience=[{"role": "role-bank", "bullets": [{"text": "Served 3 million customers", "facts": ["role-bank.b1"]}]}]),
     "numbers not in the cited facts ['3']"),
    (sel(experience=[{"role": "role-bank", "bullets": [{"text": "Built Python tools", "facts": ["role-bank.b2"]}]}]),
     "names Python but no cited fact shows it"),
    (sel(experience=[{"role": "role-bank", "bullets": [{"text": "Built pipelines", "facts": ["role-consult.b1"]}]}]),
     "another role/project"),
    (sel(experience=[{"role": "role-google", "bullets": [{"text": "x", "facts": ["role-bank.b1"]}]}]), "unknown role id"),
    (sel(experience=[{"role": "role-bank", "bullets": [{"text": "Did things", "facts": []}]}]), "cites no facts"),
    (sel(experience=[]), "at least one role"),
    (sel(skills=["kotlin", "rust"]), "skills: unknown ids ['rust']"),
    (sel(summary={"text": "Ten-year veteran with 10 years of experience", "facts": ["role-bank.b1"]}), "numbers not in"),
    (sel(experience=[{"role": "role-bank", "bullets": [{"text": "x" * 200, "facts": ["role-bank.b1"]}]}]), "over 180"),
])
def test_untruthful_or_malformed_selections_are_rejected(bad, needle):
    data, problems = resume.check(bad, B)
    assert data is None and any(needle in p for p in problems), problems


def test_model_cannot_override_employer_or_dates():
    s = sel()
    s["experience"][0].update(company="Google", start="2015-01")   # ignored: only ids and bullets are read
    data, problems = resume.check(s, B)
    assert problems == [] and data["experience"][0]["company"] == "Example Bank"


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


def test_pull_gives_post_and_inventory(env):
    conn, pid = env
    out = resume.pull(conn, pid)
    assert out["status"] == "ok" and out["post"]["title"] == "Android Developer" and "classic" in out["templates"]
    assert resume.pull(conn, "nope")["status"] == "not_found"


@pytest.mark.parametrize("template", ["classic", "modern"])
def test_save_renders_compiles_and_records_variant(env, template):
    pytest.importorskip("typst")
    pypdf = pytest.importorskip("pypdf")
    conn, pid = env
    out = resume.save(conn, sel(post_id=pid, template=template), model="sonnet")
    assert out["status"] == "ok", out
    assert out.get("compile_error") is None and out["pdf"]
    v = conn.execute("SELECT * FROM variants WHERE id = ?", (out["variant_id"],)).fetchone()
    assert v["post_id"] == pid and v["template"] == template and v["brand_version"] == brand.version(SAMPLE)
    text = "".join(p.extract_text() for p in pypdf.PdfReader(out["pdf"] if Path(out["pdf"]).is_absolute()
                                                                else db.ROOT / out["pdf"]).pages)
    flat = "".join(text.split())   # pypdf splits words at kerning; compare without whitespace
    for needle in ("Sam Example", "Example Bank", "Present", "Containerized", "40%", "https://github.com/example"):
        assert needle.replace(" ", "") in flat, (needle, flat[:400])
    assert "555" not in flat
    # same selection -> same variant id (idempotent); rebuild works from the snapshot
    assert resume.save(conn, sel(post_id=pid, template=template))["variant_id"] == out["variant_id"]
    Path(out["typ"] if Path(out["typ"]).is_absolute() else db.ROOT / out["typ"]).unlink()
    assert resume.rebuild(conn, out["variant_id"])["status"] == "ok"


def test_save_rejects_and_records_nothing(env):
    conn, pid = env
    out = resume.save(conn, sel(post_id=pid, skills=["cobol"]))
    assert out["status"] == "rejected" and conn.execute("SELECT COUNT(*) FROM variants").fetchone()[0] == 0
    assert resume.save(conn, sel(post_id=pid, template="fancy"))["status"] == "rejected"
