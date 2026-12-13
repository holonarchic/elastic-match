"""elastic_match.site: static portfolio from the brand (milestone M7). Offline."""
import json
import re
from pathlib import Path

import pytest
import yaml

from elastic_match import brand, site

SAMPLE = Path(__file__).parent / "fixtures" / "brand_sample.yaml"


def _brand_file(tmp_path, mutate=None):
    data = yaml.safe_load(SAMPLE.read_text(encoding="utf-8"))
    if mutate:
        mutate(data)
    p = tmp_path / "brand.yaml"
    p.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return p


def _build(tmp_path, file=SAMPLE):
    out = tmp_path / "dist"
    res = site.build(file, out)
    assert res["status"] == "ok", res
    return out, (out / "index.html").read_text(encoding="utf-8")


def test_sections_render(tmp_path):
    out, html = _build(tmp_path)
    for sec in ("experience", "projects", "skills", "education", "achievements"):
        assert f'id="{sec}"' in html and f'href="#{sec}"' in html
    assert "<h1 id=\"name\">Sam Example</h1>" in html
    assert "Mobile and data developer" in html
    assert 'href="mailto:sam@example.com"' in html and "Vancouver, BC" in html
    assert 'href="https://github.com/example"' in html
    assert "Built Kotlin features for a banking app used by 2 million customers" in html
    assert re.search(r"Jun 2025</time> &ndash; Present", html)                     # current role
    assert re.search(r"May 2024</time> &ndash; <time datetime=\"2025-05\">May 2025", html)
    assert 'href="https://github.com/example/pipeline-lab"' in html
    assert "<dt>Languages</dt>" in html and "Android SDK" in html
    assert "MS, Computer Science" in html and "Won a regional hackathon" in html
    assert 'og:title' in html and '<meta name="description" content="Mobile and data developer">' in html
    assert {p.name for p in out.iterdir()} == {"index.html", "style.css", "manifest.json", ".nojekyll"}


def test_empty_sections_are_left_out(tmp_path):
    def mutate(d):
        del d["projects"], d["achievements"]
        for s in d["skills"]:
            s["evidence"] = [e for e in s["evidence"] if e != "proj-pipe"]
    _, html = _build(tmp_path, _brand_file(tmp_path, mutate))
    assert 'id="projects"' not in html and 'href="#achievements"' not in html
    assert 'id="experience"' in html


def test_private_contact_never_rendered(tmp_path):
    def mutate(d):
        d["identity"]["private"] = {"email": "secret-mail@private.test", "phone": "555-0199",
                                    "city": "Hiddenville", "address": "1 Private Lane",
                                    "links": {"blog": "https://private.test/blog"}}
        d["identity"]["public"]["address"] = "99 Public Street"   # public, but a website doesn't show addresses
    out, _ = _build(tmp_path, _brand_file(tmp_path, mutate))
    secrets = ["secret-mail", "private.test", "555-0199", "Hiddenville", "Private Lane", "99 Public Street"]
    for p in out.iterdir():
        text = p.read_text(encoding="utf-8")
        for s in secrets:
            assert s not in text, f"{s!r} leaked into {p.name}"
    view = json.dumps(site.public_view(brand.load(tmp_path / "brand.yaml")))
    assert not any(s in view for s in secrets)


def test_unsafe_links_dropped(tmp_path):
    def mutate(d):
        d["identity"]["public"]["links"]["evil"] = "javascript:alert(1)"
        d["projects"][0]["url"] = "javascript:alert(2)"
    out, html = _build(tmp_path, _brand_file(tmp_path, mutate))
    assert "javascript:" not in html
    assert "links.evil" not in (out / "manifest.json").read_text(encoding="utf-8")


def test_internal_project_not_linked(tmp_path):
    def mutate(d):
        d["projects"][0]["public"] = False
    _, html = _build(tmp_path, _brand_file(tmp_path, mutate))
    assert "pipeline-lab" not in html and "Internal" in html and "Pipeline Lab" in html


def test_manifest(tmp_path):
    out, html = _build(tmp_path)
    m = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    b = brand.load(SAMPLE)
    assert m["brand_version"] == brand.version(SAMPLE)
    assert f'<meta name="brand-version" content="{m["brand_version"]}">' in html
    assert sorted(m["facts"]) == sorted(brand.all_ids(b))
    assert m["contact_fields"] == ["email", "city", "links.github"]
    assert set(m["files"]) == {"index.html", "style.css", ".nojekyll"}


def test_html_escaped(tmp_path):
    def mutate(d):
        d["identity"]["name"] = 'Sam <b>"Bold"</b> & Co'
        d["roles"][0]["bullets"][0]["text"] = "Shipped <script>alert('x')</script> & more"
        d["achievements"][0]["text"] = "Won <img src=x onerror=alert(1)>"
    _, html = _build(tmp_path, _brand_file(tmp_path, mutate))
    assert "<script>" not in html and "<img" not in html and "<b>" not in html
    assert "Shipped &lt;script&gt;alert(&#39;x&#39;)&lt;/script&gt; &amp; more" in html
    assert "Sam &lt;b&gt;&#34;Bold&#34;&lt;/b&gt; &amp; Co" in html


def test_rebuild_replaces_previous_build(tmp_path):
    out, _ = _build(tmp_path)
    (out / "stale.html").write_text("old", encoding="utf-8")
    _build(tmp_path)
    assert not (out / "stale.html").exists()


def test_refuses_foreign_folder(tmp_path):
    out = tmp_path / "dist"
    out.mkdir()
    (out / "keep.txt").write_text("mine", encoding="utf-8")
    with pytest.raises(SystemExit):
        site.build(SAMPLE, out)
    assert (out / "keep.txt").exists()


def test_refuses_draft_into_default_dist(tmp_path, monkeypatch):
    draft = tmp_path / "brand.draft.yaml"
    draft.write_text(SAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(brand, "DRAFT", draft)
    monkeypatch.setattr(site, "DIST", tmp_path / "dist")
    assert site.build(draft)["status"] == "refused"
    assert not (tmp_path / "dist").exists()
    assert site.build(draft, tmp_path / "preview")["status"] == "ok"


def test_invalid_brand_reported(tmp_path):
    f = _brand_file(tmp_path, lambda d: d["roles"][1].update(end="May 2025"))
    assert site.build(f, tmp_path / "dist")["status"] == "invalid"
