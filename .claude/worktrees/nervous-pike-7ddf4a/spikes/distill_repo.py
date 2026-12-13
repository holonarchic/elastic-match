"""Spike: distill a company -> primary-source board registry from GitHub job-tracker repos.

The repos are used only for *discovery*. We keep each company's ATS and exact board
identifier (parsed from the apply URLs) and then fetch from that primary source ourselves.

Usage: python spikes/distill_repo.py
Writes spikes/results/registry.json.
"""
import json
import re
from collections import Counter
from pathlib import Path

import requests

HERE = Path(__file__).parent
SOURCES = [
    "https://raw.githubusercontent.com/SimplifyJobs/New-Grad-Positions/dev/.github/scripts/listings.json",
]

# ATS -> regex capturing the board identifier from an apply URL
BOARD = {
    "greenhouse": re.compile(r"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/(?:embed/job_board\?for=)?([\w-]+)", re.I),
    "lever": re.compile(r"jobs\.lever\.co/([\w.-]+)", re.I),
    "ashby": re.compile(r"jobs\.ashbyhq\.com/([^/?#]+)", re.I),
    "workday": re.compile(r"([\w-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([\w-]+)", re.I),
    "smartrecruiters": re.compile(r"(?:jobs|careers)\.smartrecruiters\.com/([\w-]+)", re.I),
    "workable": re.compile(r"apply\.workable\.com/([\w-]+)", re.I),
    "icims": re.compile(r"([\w-]+)\.icims\.com", re.I),
    "rippling": re.compile(r"ats\.rippling\.com/([\w-]+)", re.I),
    "bamboohr": re.compile(r"([\w-]+)\.bamboohr\.com", re.I),
}
CANADA = re.compile(r"canada|vancouver|burnaby|richmond, bc|toronto|montreal|ottawa|waterloo|calgary|\b(BC|ON|AB|QC)\b")
VAN = re.compile(r"vancouver|burnaby|richmond, bc|\bBC\b|british columbia", re.I)


def board_of(url):
    for ats, pat in BOARD.items():
        m = pat.search(url or "")
        if m:
            return ats, "/".join(m.groups())
    return "custom", None


def main():
    registry = {}
    for src in SOURCES:
        for l in requests.get(src, timeout=120).json():
            name = l["company_name"].strip()
            ats, board = board_of(l.get("url", ""))
            locs = " | ".join(l.get("locations") or [])
            e = registry.setdefault(name, {"company": name, "boards": set(), "canada": False, "vancouver": False,
                                           "company_url": l.get("company_url"), "sources": set()})
            e["boards"].add(f"{ats}:{board}" if board else "custom")
            e["canada"] |= bool(CANADA.search(locs))
            e["vancouver"] |= bool(VAN.search(locs))
            e["sources"].add(src.split("/")[4])

    rows = []
    for e in registry.values():
        e["boards"] = sorted(e["boards"])
        e["sources"] = sorted(e["sources"])
        rows.append(e)
    out = HERE / "results" / "registry.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(sorted(rows, key=lambda r: r["company"].lower()), indent=1), encoding="utf-8")

    fetchable = lambda r: any(not b.startswith("custom") for b in r["boards"])
    for label, subset in [("all", rows), ("canada", [r for r in rows if r["canada"]]),
                          ("vancouver", [r for r in rows if r["vancouver"]])]:
        ats = Counter(b.split(":")[0] for r in subset for b in r["boards"])
        print(f"{label:10} companies={len(subset):5}  with parsed board={sum(map(fetchable, subset)):5}  {dict(ats.most_common(6))}")
    print(f"\nwrote {out}")


if __name__ == "__main__":
    main()
