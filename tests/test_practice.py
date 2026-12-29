"""A practice run uses made-up data only, and never replaces the real thing."""
import json

from elastic_match import brand, db
from elastic_match.search_map import load
from elastic_match.sources import practice as source
from scripts import practice


def test_it_refuses_a_folder_with_a_real_brand(tmp_path, monkeypatch):
    (tmp_path / "brand").mkdir()
    (tmp_path / "brand" / "brand.yaml").write_text("version: 1")
    monkeypatch.setattr(practice, "ROOT", tmp_path)
    monkeypatch.setattr(practice, "MARK", tmp_path / "data" / "PRACTICE")
    assert "real folder" in practice.guard() and not practice.MARK.exists()


def test_the_made_up_person_is_valid_and_the_jobs_stay_on_this_computer(tmp_path):
    assert brand.check(practice.ROOT / "practice" / "person.yaml")["status"] == "ok"
    conn = db.connect(str(tmp_path / "t.db"))
    r = source.fetch(load("tech-vancouver"), None, conn=conn, run_id="r", pace_s=0)
    assert (r["fetched"], r["new"], r["dropped"]) == (10, 8, {"role": 1, "location": 1})
    assert all(u.startswith("http://127.0.0.1:") for (u,) in map(tuple, conn.execute("SELECT apply_url FROM posts")))
    assert all("(practice)" in j["company"] for j in json.loads(source.JOBS.read_text(encoding="utf-8")))
