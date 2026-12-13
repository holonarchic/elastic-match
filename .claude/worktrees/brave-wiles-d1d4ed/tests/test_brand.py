"""elastic_match.brand: the brand source of truth (decision 23)."""
import json
from pathlib import Path

import pytest
import yaml

from elastic_match import brand

SAMPLE = Path(__file__).parent / "fixtures" / "brand_sample.yaml"


@pytest.fixture
def bdir(tmp_path, monkeypatch):
    for name, val in {"DIR": tmp_path, "BRAND": tmp_path / "brand.yaml", "DRAFT": tmp_path / "brand.draft.yaml",
                      "INVENTORY": tmp_path / "inventory.md", "HISTORY": tmp_path / "history"}.items():
        monkeypatch.setattr(brand, name, val)
    monkeypatch.setattr(brand.db, "ROOT", tmp_path)
    return tmp_path


def _write(path, mutate=None):
    data = yaml.safe_load(SAMPLE.read_text(encoding="utf-8"))
    if mutate:
        mutate(data)
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def test_sample_is_valid():
    res = brand.check(SAMPLE)
    assert res["status"] == "ok" and res["roles"] == 2 and res["bullets"] == 4


@pytest.mark.parametrize("mutate, needle", [
    (lambda d: d["skills"][0].update(evidence=["role-nowhere"]), "unknown references"),
    (lambda d: d["roles"][0]["bullets"][0].update(skills=["cobol"]), "unknown references"),
    (lambda d: d["projects"][0].update(id="role-bank"), "duplicate ids"),
    (lambda d: d["roles"][1].update(start="2025-07"), "before start"),
    (lambda d: d["roles"][1].update(end="May 2025"), "YYYY or YYYY-MM"),
    (lambda d: d["roles"][0].update(end="2026-01"), "current role with an end date"),
    (lambda d: d["roles"][0].update(salary=1), "Extra inputs"),
])
def test_invalid_brands_are_rejected(tmp_path, mutate, needle):
    res = brand.check(_write(tmp_path / "b.yaml", mutate))
    assert res["status"] == "invalid" and needle in json.dumps(res)


def test_inventory_is_citeable_and_public_only():
    text = brand.inventory_text(brand.load(SAMPLE))
    assert "[role-bank.b1] Built Kotlin features" in text and "(skills: Kotlin, Android SDK)" in text
    assert "2025-06 – present" in text and "[proj-pipe]" in text
    assert "555-0100" not in text and "Private Lane" not in text


def test_approve_promotes_draft_and_keeps_history(bdir):
    assert brand.approve()["status"] == "missing"
    _write(brand.DRAFT)
    out = brand.approve()
    assert out["status"] == "ok" and brand.BRAND.exists() and not brand.DRAFT.exists() and brand.INVENTORY.exists()
    _write(brand.DRAFT, lambda d: d["achievements"].clear())
    assert brand.approve()["achievements"] == 0
    assert len(list(brand.HISTORY.glob("brand-*.yaml"))) == 1


def test_invalid_draft_is_not_promoted(bdir):
    _write(brand.DRAFT, lambda d: d["skills"][0].update(evidence=["nope"]))
    assert brand.approve()["status"] == "invalid" and not brand.BRAND.exists()


def _with_generated(d):
    b = d["roles"][0]["bullets"][0]
    b["text"] += ", cutting build time by 60%"
    b["unconfirmed"] = ["60%"]


def test_unconfirmed_numbers_must_be_in_text(tmp_path):
    res = brand.check(_write(tmp_path / "b.yaml", lambda d: d["roles"][0]["bullets"][0].update(unconfirmed=["99%"])))
    assert res["status"] == "invalid" and "not in the text" in json.dumps(res)


def test_unconfirmed_blocks_approve_until_confirmed(bdir):
    _write(brand.DRAFT, _with_generated)
    bid = brand.check(brand.DRAFT)["unconfirmed"]
    assert list(bid.values()) == [["60%"]]
    out = brand.approve()
    assert out["status"] == "unconfirmed" and not brand.BRAND.exists()
    assert brand.confirm(["role-nowhere.b1"])["status"] == "invalid"
    text = brand.DRAFT.read_text(encoding="utf-8")
    brand.DRAFT.write_text("# owner comment\n" + text, encoding="utf-8")
    res = brand.confirm()
    assert res["status"] == "ok" and res["unconfirmed"] == {} and res["confirmed"] == list(bid)
    assert brand.DRAFT.read_text(encoding="utf-8").startswith("# owner comment")
    log = (brand.HISTORY / "confirmations.jsonl").read_text(encoding="utf-8").splitlines()
    assert json.loads(log[0])["numbers"] == ["60%"]
    assert brand.approve()["status"] == "ok"
    assert "60%" in brand.INVENTORY.read_text(encoding="utf-8")


def test_confirm_handles_flow_style(bdir):
    _write(brand.DRAFT, _with_generated)
    t = brand.DRAFT.read_text(encoding="utf-8")
    t = t.replace("unconfirmed:\n    - 60%\n", 'unconfirmed: ["60%"]   # generated\n')
    brand.DRAFT.write_text(t, encoding="utf-8")
    assert 'unconfirmed: ["60%"]' in brand.DRAFT.read_text(encoding="utf-8")
    assert brand.confirm()["status"] == "ok" and "unconfirmed" not in brand.DRAFT.read_text(encoding="utf-8")
