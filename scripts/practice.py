"""Turn a separate copy of this repo into a practice copy: a made-up person, made-up jobs, nothing real.

    git clone ... data/practice && cd data/practice
    python scripts/practice.py person      # the made-up person's approved background
    python scripts/practice.py search      # what they look for: the shipped rules, but only the practice jobs
    python scripts/practice.py ready       # both, plus a pause after every step; only Find, Sort and Score switched on

It refuses to run where a real brand or resume is, so it can't replace the owner's.
"""
from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

MARK = ROOT / "data" / "PRACTICE"


def guard() -> str | None:
    if MARK.exists():
        return None
    for p in ("brand/brand.yaml", "brand/brand.draft.yaml", "brand/answers.yaml", "references"):
        if (ROOT / p).exists():
            return f"{p} exists: this looks like the real folder, not a practice copy"
    MARK.parent.mkdir(exist_ok=True)
    MARK.write_text("made-up data only\n", encoding="utf-8")
    return None


def person() -> dict:
    from elastic_match import brand
    brand.BRAND.parent.mkdir(exist_ok=True)
    shutil.copy2(ROOT / "practice" / "person.yaml", brand.DRAFT)
    return brand.approve()


def search() -> dict:
    text = (ROOT / "config" / "profiles" / "tech-vancouver.toml").read_text(encoding="utf-8")
    text = text[:text.index("\n[sources.")].replace('name = "tech-vancouver"', 'name = "practice"')
    (ROOT / "config" / "profiles" / "practice.toml").write_text(
        text + '\n[sources.practice]\nenabled = true\nmode = "local"\n', encoding="utf-8")
    settings = ROOT / "config" / "settings.toml"
    s = settings.read_text(encoding="utf-8")
    settings.write_text(re.sub(r'(?m)^default_profile = .*$', 'default_profile = "practice"', s, count=1), encoding="utf-8")
    return {"status": "ok", "profile": "practice"}


def ready() -> dict:
    out = person()
    if out["status"] != "ok":
        return out
    search()
    # Picking, writing and submitting stay off: they would look for these jobs on a real application site.
    on = {"find": True, "sort": True, "score": True, "write": False, "mail": False, "browser": False, "hold": True,
          "score_limit": 5}
    (ROOT / "data" / "ui.json").write_text(json.dumps(on), encoding="utf-8")
    return {"status": "ok", "profile": "practice", "on": [k for k, v in on.items() if v is True]}


def main() -> int:
    what = {"person": person, "search": search, "ready": ready}.get(sys.argv[1] if len(sys.argv) == 2 else "")
    if what is None:
        print(__doc__)
        return 2
    if why := guard():
        print(json.dumps({"status": "refused", "notes": why}))
        return 1
    print(json.dumps(what()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
