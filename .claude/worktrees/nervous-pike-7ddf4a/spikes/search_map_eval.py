"""Spike: measure the search-map include rule of a search profile (config/profiles/) on real, unfiltered posts.

Fetches every title + location on the 25 known Greenhouse/Lever/Ashby boards (one request each,
0.3 s apart) and reuses the Wellfound probe output. Reports how much the rule cuts, why, and
samples of borderline drops for a manual false-negative check.

Usage: python spikes/search_map_eval.py [profile]   (default: config/settings.toml default_profile)
Writes spikes/results/search_map_eval.json.
"""
import json, re, sys, time
from collections import Counter
from pathlib import Path

import requests

sys.stdout.reconfigure(encoding="utf-8")
HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent))
from elastic_match.search_map import load  # noqa: E402

UA = {"User-Agent": "Mozilla/5.0 (compatible; elastic-match-probe/0.1)"}
TECHY = re.compile(r"engineer|developer|software|data|ml\b|machine|\bai\b|mobile|android|programmer|qa\b|test", re.I)


def board(ats, slug):
    time.sleep(0.3)
    if ats == "greenhouse":
        r = requests.get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs", headers=UA, timeout=20)
        return [(j["title"], (j.get("location") or {}).get("name", "")) for j in r.json().get("jobs", [])]
    if ats == "lever":
        r = requests.get(f"https://api.lever.co/v0/postings/{slug}?mode=json", headers=UA, timeout=20)
        out = []
        for j in r.json():
            c = j.get("categories", {})
            loc = " / ".join(filter(None, c.get("allLocations") or [c.get("location", "")]))
            out.append((j["text"], loc + (" remote" if j.get("workplaceType") == "remote" else "")))
        return out
    r = requests.get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}", headers=UA, timeout=20)
    return [(j["title"], j.get("location", "") + " " + " ".join(s.get("location", "") for s in j.get("secondaryLocations", []))
             + (" remote" if j.get("isRemote") else "")) for j in r.json().get("jobs", [])]


def evaluate(name, rows, sm):
    res = [(t, l, sm.include(t, l)) for t, l in rows]
    kept = [x for x in res if x[2].keep]
    reasons = Counter(m.reason for _, _, m in res)
    scopes = Counter(m.scope for _, _, m in res if m.keep)
    intents = Counter(i for _, _, m in kept for i in m.intents)
    role_drops_techy = sorted({t for t, _, m in res if m.reason == "role" and TECHY.search(t)})
    loc_drops = Counter(m.scope for _, _, m in res if m.reason == "location")
    print(f"\n== {name}: {len(rows)} posts -> kept {len(kept)} ({len(kept) / max(len(rows), 1):.0%})")
    print("   drop reasons:", dict(reasons), "| location drops by scope:", dict(loc_drops))
    print("   kept by scope:", dict(scopes), "| by intent:", dict(intents))
    return {"total": len(rows), "kept": len(kept), "reasons": reasons, "kept_scopes": scopes, "intents": intents,
            "kept_titles": sorted({f"{t} | {l}" for t, l, _ in kept}),
            "role_drops_techy": role_drops_techy,
            "unscoped_remote_kept": sorted({f"{t} | {l}" for t, l, m in kept if m.scope == "remote_unscoped"})}


def main():
    sm = load(sys.argv[1] if len(sys.argv) > 1 else None)
    boards = [x for x in json.load(open(HERE / "results/ats_probe.json", encoding="utf-8")) if x.get("ats")]
    rows = []
    for b in boards:
        try:
            rows += board(b["ats"], b["slug"])
        except Exception as e:  # noqa: BLE001
            print("skip", b["company"], e)
    wf = json.load(open(HERE / "results/wellfound_probe.json", encoding="utf-8"))["jobs"]
    wf_rows = [(j["title"], " / ".join(j["locations"] + j["remote_ok"]) + (" remote" if j["remote_kind"] != "ONSITE" else ""))
               for j in wf]
    out = {"ats_boards": evaluate("ATS boards (25)", rows, sm), "wellfound": evaluate("Wellfound probe", wf_rows, sm)}
    (HERE / "results/search_map_eval.json").write_text(json.dumps(out, indent=1, ensure_ascii=False, default=dict), encoding="utf-8")
    for k, v in out.items():
        print(f"\n-- {k}: techy-looking titles dropped by the role rule ({len(v['role_drops_techy'])}), first 40:")
        print("   " + "\n   ".join(v["role_drops_techy"][:40]))


if __name__ == "__main__":
    main()
