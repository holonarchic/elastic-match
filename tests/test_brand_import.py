"""brand extract / diff: the code half of the resume-import skill."""
import json
import zipfile
from pathlib import Path

import pytest
import yaml

from elastic_match import brand, db

SAMPLE = Path(__file__).parent / "fixtures" / "brand_sample.yaml"
DOC = ('<w:document><w:body>'
       '<w:p><w:r><w:t>Sam Example</w:t></w:r></w:p>'
       '<w:p><w:r><w:t>Example Bank</w:t></w:r><w:r><w:tab/></w:r><w:r><w:t>Jun. 2025 &amp; on</w:t></w:r></w:p>'
       '<w:p><w:pPr><w:numPr/></w:pPr><w:r><w:t xml:space="preserve">Built Kotlin features </w:t></w:r>'
       '<w:r><w:t>for 2 million customers</w:t></w:r></w:p>'
       '</w:body></w:document>')


@pytest.fixture
def where(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "ROOT", tmp_path)
    monkeypatch.setattr(brand, "IMPORT", tmp_path / "brand" / "import")
    return tmp_path


def test_extract_docx_keeps_lines_tabs_and_bullets(where):
    f = where / "My Resume.docx"
    with zipfile.ZipFile(f, "w") as z:
        z.writestr("word/document.xml", DOC)
    out = brand.extract(f)
    assert out["text"] == "brand/import/My-Resume.txt" and out["status"] == "little_text"   # tiny sample
    text = (where / out["text"]).read_text(encoding="utf-8")
    assert text.splitlines() == ["Sam Example", "Example Bank\tJun. 2025 & on",
                                 "- Built Kotlin features for 2 million customers"]


def test_extract_text_unsupported_and_missing(where):
    md = where / "cv.md"
    md.write_text("# Sam\n" + "Built things.\n" * 30, encoding="utf-8")
    assert brand.extract(md)["status"] == "ok"
    (where / "cv.pages").write_text("x")
    assert brand.extract(where / "cv.pages")["status"] == "unsupported"
    assert brand.extract(where / "nope.pdf")["status"] == "not_found"


def test_diff_lists_added_changed_removed_and_ids_in_use(tmp_path):
    d = yaml.safe_load(SAMPLE.read_text(encoding="utf-8"))
    d["roles"][0]["bullets"][0]["text"] = "Built Kotlin features for a banking app"     # changed
    d["roles"][1]["bullets"] = []                                                       # role-consult.b1 removed
    d["roles"].append({"id": "role-new", "employer": "New Co", "title": "Dev", "start": "2020-01", "end": "2020-06"})
    new = tmp_path / "draft.yaml"
    new.write_text(yaml.safe_dump(d), encoding="utf-8")
    conn = db.connect(tmp_path / "t.db")
    conn.execute("INSERT INTO variants (id, kind, brand_version, schema_version, data, created_at) "
                 "VALUES ('v1', 'resume', 'x', 2, ?, 'now')",
                 (json.dumps({"selection": {"experience": [{"role": "role-consult", "bullets": ["role-consult.b1"]}]}}),))
    out = brand.diff(new, SAMPLE, conn=conn)
    assert out["status"] == "ok" and not out["new_brand"]
    assert out["added"] == ["role-new"]
    assert out["changed"] == {"role-bank.b1": ["text"]}
    assert out["removed"] == ["role-consult.b1"] and out["removed_in_use"] == ["role-consult.b1"]


def test_diff_against_no_brand_is_a_new_brand(tmp_path):
    out = brand.diff(SAMPLE, tmp_path / "missing.yaml")
    assert out["new_brand"] and "role-bank.b1" in out["added"] and out["removed"] == []
    assert brand.diff(tmp_path / "none.yaml")["status"] == "no_draft"
