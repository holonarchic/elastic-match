"""Spike: verify the HN "Who is hiring?" access method via the official Algolia API.

Usage: python spikes/hn_probe.py
Writes spikes/results/hn_probe.json.
"""
import json, re, sys, time
from pathlib import Path
import requests

sys.stdout.reconfigure(encoding="utf-8")
HERE = Path(__file__).parent
API = "https://hn.algolia.com/api/v1"
UA = {"User-Agent": "elastic-match-hn-probe/0.1"}

def get(path, **params):
    r = requests.get(f"{API}/{path}", params=params, headers=UA, timeout=30)
    r.raise_for_status()
    return r.json()

stories = get("search_by_date", tags="story,author_whoishiring", hitsPerPage=20)["hits"]
for s in stories[:6]:
    print(s["objectID"], s["created_at"][:10], s["title"])
hiring = [s for s in stories if s["title"].startswith("Ask HN: Who is hiring?")]
story = hiring[0]
sid = int(story["objectID"])
print("\nthread:", story["title"], sid, "num_comments", story.get("num_comments"))

time.sleep(1)
res = get("search", tags=f"comment,story_{sid}", hitsPerPage=1000)
hits = res["hits"]
top = [h for h in hits if h.get("parent_id") == sid]
print("search: nbHits", res["nbHits"], "returned", len(hits), "nbPages", res["nbPages"], "top-level", len(top))
print("comment keys:", sorted(hits[0].keys()))

time.sleep(1)
item = get(f"items/{sid}")
kids = [c for c in item["children"] if c.get("text")]
print("items: children", len(item["children"]), "with text", len(kids), "child keys", sorted(item["children"][0].keys()))

can = re.compile(r"canada|vancouver|toronto|\bBC\b", re.I)
van = re.compile(r"vancouver", re.I)
print("canada mentions", sum(bool(can.search(c["text"])) for c in kids), "vancouver", sum(bool(van.search(c["text"])) for c in kids))
print("sample first line:", re.sub("<[^>]+>", " ", kids[0]["text"])[:160])

(HERE / "results").mkdir(exist_ok=True)
(HERE / "results" / "hn_probe.json").write_text(json.dumps({"story": story, "n_top": len(top), "n_children_text": len(kids)}, indent=1), encoding="utf-8")
