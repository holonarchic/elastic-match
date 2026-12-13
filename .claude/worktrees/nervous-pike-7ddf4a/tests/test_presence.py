"""elastic_match.presence: review artifacts + the brand_changes audit trail (M7). Fully offline."""
import json
from pathlib import Path

import pytest
import yaml

from elastic_match import brand, db, presence

SAMPLE = Path(__file__).parent / "fixtures" / "brand_sample.yaml"
PRIVATE = ["555-0100", "5550100", "1 Private Lane"]


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(presence, "OUT", tmp_path / "presence")
    monkeypatch.setattr(db, "ROOT", tmp_path)
    c = db.connect(tmp_path / "t.db")
    yield c
    c.close()


def _brand_file(tmp_path, name="brand.yaml", mutate=None):
    data = yaml.safe_load(SAMPLE.read_text(encoding="utf-8"))
    if mutate:
        mutate(data)
    p = tmp_path / name
    p.write_text(yaml.safe_dump(data), encoding="utf-8")
    return p


def _no_private(text):
    for v in PRIVATE:
        assert v not in text


@pytest.mark.parametrize("target", list(presence.TARGETS))
def test_render_uses_only_brand_facts_and_no_private_fields(target):
    b = brand.load(SAMPLE)
    text, warnings = presence.render(target, b)
    _no_private(text)
    assert warnings == []
    assert "Mobile and data developer" in text
    assert ("Sam Example" in text) == (target == "github_readme")
    assert "Android Developer" in text and "Example Bank" in text
    assert "Jun 2025 – Present" in text and "May 2024 – May 2025" in text
    assert "https://github.com/example/pipeline-lab" in text
    # every bullet-like line is a brand fact, verbatim
    facts = {x.text.rstrip(".") for _, x in brand.bullets(b)} | {a.text for a in b.achievements}
    for line in text.splitlines():
        if line.startswith("• "):
            body = line[2:]
            assert any(body.startswith(f) for f in facts), body


def test_readme_skills_need_evidence_unless_all_skills(tmp_path):
    p = _brand_file(tmp_path, mutate=lambda d: d["skills"].append(
        {"id": "cobol", "name": "COBOL", "category": "language", "evidence": []}))
    b = brand.load(p)
    assert "COBOL" not in presence.render("github_readme", b)[0]
    assert "COBOL" in presence.render("github_readme", b, all_skills=True)[0]


def test_ended_role_without_end_date_is_flagged_not_shown_current(tmp_path):
    p = _brand_file(tmp_path, mutate=lambda d: d["roles"][1].pop("end"))
    text, warnings = presence.render("linkedin", brand.load(p))
    assert "May 2024 – [end date missing]" in text
    assert warnings == ["role-consult: not current and no end date"]


def test_generate_records_proposed_then_unchanged_then_diff(env, tmp_path):
    p = _brand_file(tmp_path)
    r1 = presence.generate(env, "github_readme", p)
    assert r1["status"] == "proposed" and r1["first_version"] and r1["previous_id"] is None
    art = tmp_path / r1["artifact"]
    assert art.exists() and art.is_relative_to(tmp_path / "presence")
    _no_private(art.read_text(encoding="utf-8"))

    r2 = presence.generate(env, "github_readme", p)
    assert r2["status"] == "unchanged" and r2["id"] == r1["id"]
    assert env.execute("SELECT COUNT(*) FROM brand_changes").fetchone()[0] == 1

    p2 = _brand_file(tmp_path, mutate=lambda d: d["identity"].update(headline="Android and data developer"))
    r3 = presence.generate(env, "github_readme", p2)
    assert r3["status"] == "proposed" and r3["previous_id"] == r1["id"] and r3["added"] >= 1 and r3["removed"] >= 1
    diff = env.execute("SELECT diff FROM brand_changes WHERE id=?", (r3["id"],)).fetchone()[0]
    assert "-Mobile and data developer" in diff and "+Android and data developer" in diff
    _no_private(diff)
    # other targets are independent
    assert presence.generate(env, "linkedin", p)["status"] == "proposed"


def test_rejected_change_is_not_the_diff_base(env, tmp_path):
    p = _brand_file(tmp_path)
    r1 = presence.generate(env, "linkedin", p)
    assert presence.transition(env, "reject", r1["id"])["change"] == "rejected"
    r2 = presence.generate(env, "linkedin", p)
    assert r2["status"] == "proposed" and r2["first_version"]


def test_approve_applied_reject_flow(env, tmp_path):
    rid = presence.generate(env, "github_readme", _brand_file(tmp_path))["id"]
    assert presence.transition(env, "applied", rid)["status"] == "error"     # must be approved first
    ok = presence.transition(env, "approve", rid, by="owner")
    assert ok == {"status": "ok", "id": rid, "target": "github_readme", "change": "approved"}
    assert presence.transition(env, "approve", rid)["status"] == "error"     # no double approval
    assert presence.transition(env, "applied", rid)["change"] == "applied"
    row = env.execute("SELECT * FROM brand_changes WHERE id=?", (rid,)).fetchone()
    assert row["approved_by"] == "owner" and row["approved_at"] and row["applied_at"]
    assert presence.transition(env, "reject", rid)["status"] == "error"      # applied is final
    assert presence.transition(env, "approve", 999)["status"] == "error"
    lst = presence.list_changes(env)
    assert lst["counts"]["applied"] == 1 and lst["changes"][0]["id"] == rid


def test_draft_changes_cannot_be_approved(env, tmp_path):
    r = presence.generate(env, "linkedin", _brand_file(tmp_path, "brand.draft.yaml"))
    assert r["status"] == "proposed" and r["draft"] and r["brand_version"].startswith("draft:")
    res = presence.transition(env, "approve", r["id"])
    assert res["status"] == "error" and "draft" in res["error"]


def test_artifact_with_private_value_is_refused(env, tmp_path):
    p = _brand_file(tmp_path, mutate=lambda d: d["identity"].update(headline="Call 555-0100"))
    r = presence.generate(env, "github_readme", p)
    assert r == {"status": "refused", "target": "github_readme", "reason": "private fields in artifact",
                 "fields": ["phone"]}
    assert env.execute("SELECT COUNT(*) FROM brand_changes").fetchone()[0] == 0
    assert not (tmp_path / "presence").exists()


def test_shared_public_private_value_is_not_a_leak(tmp_path):
    p = _brand_file(tmp_path, mutate=lambda d: d["identity"]["private"].update(city="Vancouver, BC"))
    b = brand.load(p)
    assert presence.leaks("Based in Vancouver, BC", b) == []
    p2 = _brand_file(tmp_path, "b2.yaml", mutate=lambda d: d["identity"]["private"].update(city="Toronto, ON"))
    assert presence.leaks("Example Bank · Toronto, ON", brand.load(p2)) == []   # role location, a brand fact


def test_invalid_brand_is_reported(env, tmp_path):
    p = _brand_file(tmp_path, mutate=lambda d: d["roles"][1].update(end="May 2025"))
    assert presence.generate(env, "linkedin", p)["status"] == "invalid"


def test_cli_prints_counts_and_ids_only(env, tmp_path, capsys):
    p = _brand_file(tmp_path)
    dbp = str(tmp_path / "t.db")
    assert presence.main(["github-readme", "--file", str(p), "--db", dbp]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "proposed" and isinstance(out["id"], int)
    raw = json.dumps(out)
    assert "Example Bank" not in raw and "sam@example.com" not in raw
    _no_private(raw)
    assert presence.main(["approve", "--id", str(out["id"]), "--db", dbp]) == 0
    assert presence.main(["list", "--status", "approved", "--db", dbp]) == 0
    lst = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert lst["counts"]["approved"] == 1 and len(lst["changes"]) == 1
