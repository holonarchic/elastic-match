"""Spike: verify the Workday CXS JSON access method with plain HTTP.

Every Workday career site (https://{tenant}.{wdN}.myworkdayjobs.com/{site}) is a client app
over an undocumented but public JSON API ("CXS"), no auth or cookies:

    POST https://{tenant}.{wdN}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs
         {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": ""}
    GET  https://{tenant}.{wdN}.myworkdayjobs.com/wday/cxs/{tenant}/{site}{externalPath}

Measures, per board: list shape, `total`, page-size cap, pagination end, facets (location
facets), whether searchText narrows by role, postedOn strings, detail fields, and status codes.
Boards are Vancouver/Canada Workday boards from the tracker-repo registry (spikes/results/registry.json).

Usage: python spikes/workday_probe.py
Writes spikes/results/workday_probe.json.
"""
import collections, json, re, sys, time
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from elastic_match.search_map import load  # the profile's include rule, to measure the cut

sys.stdout.reconfigure(encoding="utf-8")
HERE = Path(__file__).parent
UA = {"User-Agent": "Mozilla/5.0 (compatible; elastic-match-probe/0.1)", "Accept": "application/json"}
DELAY = 3
MAX_PAGES = 6
BOARDS = [
    "autodesk/wd1/Ext", "bdo/wd3/BDO", "bestbuycanada/wd3/BestBuyCA_Career", "cae/wd3/career",
    "motorolasolutions/wd5/Careers", "rbc/wd3/rbcglobal1", "lifeworks/wd3/External",
    "triumf/wd10/careers-at-triumf-job-postings", "ubc/wd10/ubcstaffjobs", "mastercard/wd1/CorporateCareers",
    "expedia/wd108/search", "danaher/wd1/DanaherJobs",
]
PROFILE = load("tech-vancouver")
QUERIES = ["software engineer", "developer"]
log = []   # (host, method, status, seconds)


def call(method, url, body=None):
    time.sleep(DELAY)
    t = time.monotonic()
    r = requests.request(method, url, json=body, headers=UA, timeout=30)
    host = url.split("/")[2]
    log.append((host, method, r.status_code, round(time.monotonic() - t, 2)))
    if r.status_code in (403, 429) or "just a moment" in r.text[:2000].lower() or "captcha" in r.text[:2000].lower():
        print(f"HTTP {r.status_code} from {host}: stopping (never push past bot protection)")
        return None, r.status_code
    try:
        return r.json(), r.status_code
    except ValueError:
        return None, r.status_code


def body(offset=0, limit=20, text="", facets=None):
    return {"appliedFacets": facets or {}, "limit": limit, "offset": offset, "searchText": text}


def flat_facets(facets, out=None):
    """facetParameter -> [(descriptor, id, count)], descending into nested groups (locationMainGroup)."""
    out = {} if out is None else out
    for f in facets or []:
        vals = f.get("values") or []
        if vals and "facetParameter" in vals[0]:
            flat_facets(vals, out)
        else:
            out[f.get("facetParameter")] = [(v.get("descriptor"), v.get("id"), v.get("count")) for v in vals]
    return out


def probe(key):
    tenant, wd, site = key.split("/")
    base = f"https://{tenant}.{wd}.myworkdayjobs.com/wday/cxs/{tenant}/{site}"
    res = {"board": key}
    d, st = call("POST", base + "/jobs", body())
    res["status"] = st
    if d is None:
        return res, st in (403, 429)
    res["keys"] = sorted(d)
    res["total"] = d.get("total")
    first = d.get("jobPostings") or []
    res["item_keys"] = sorted({k for j in first for k in j})
    facets = flat_facets(d.get("facets"))
    res["facets"] = {k: len(v) for k, v in facets.items()}
    res["posted_on"] = collections.Counter(j.get("postedOn") for j in first).most_common()
    res["locations_text"] = [j.get("locationsText") for j in first[:8]]
    # page-size cap
    d2, st2 = call("POST", base + "/jobs", body(limit=50))
    res["limit50"] = {"status": st2, "n": len((d2 or {}).get("jobPostings") or [])}
    # pagination walk: stop on a page with no new paths
    seen = {j["externalPath"] for j in first}
    totals = [d.get("total")]
    pages = 1
    titles = [(j.get("title"), j.get("locationsText")) for j in first]
    for p in range(1, MAX_PAGES):
        if len(seen) >= (d.get("total") or 0):
            break
        dp, _ = call("POST", base + "/jobs", body(offset=20 * p))
        if dp is None:
            break
        new = [j for j in dp.get("jobPostings") or [] if j["externalPath"] not in seen]
        totals.append(dp.get("total"))
        pages += 1
        if not new:
            break
        seen |= {j["externalPath"] for j in new}
        titles += [(j.get("title"), j.get("locationsText")) for j in new]
    res["pages"] = pages
    res["totals_by_page"] = totals
    res["walked"] = len(seen)
    # searchText narrowing
    res["search"] = {}
    for q in QUERIES:
        dq, _ = call("POST", base + "/jobs", body(text=q))
        if dq is None:
            continue
        jp = dq.get("jobPostings") or []
        res["search"][q] = {"total": dq.get("total"),
                            "role_ok_share": round(sum(bool(PROFILE.match_title(j.get("title") or "")) for j in jp) / len(jp), 2) if jp else None}
    dz, _ = call("POST", base + "/jobs", body(text="zzqxnonsense"))
    res["search"]["nonsense"] = (dz or {}).get("total")
    # location facet: country Canada if offered
    for param in ("locationCountry", "Location_Country", "locations"):
        can = [v for v in facets.get(param, []) if re.search(r"canada|vancouver", v[0] or "", re.I)]
        if can:
            dl, _ = call("POST", base + "/jobs", body(facets={param: [can[0][1]]}))
            res["facet_test"] = {"param": param, "value": can[0][0], "facet_count": can[0][2], "total": (dl or {}).get("total")}
            break
    # details: two posts, one multi-location if any
    sample = [j for j in first if re.match(r"\d+ Locations", j.get("locationsText") or "")][:1] + first[:1]
    res["details"] = []
    for j in sample:
        dd, std = call("GET", base + j["externalPath"])
        if dd is None:
            res["details"].append({"status": std})
            continue
        info = dd.get("jobPostingInfo") or {}
        desc = info.get("jobDescription") or ""
        res["details"].append({
            "status": std, "keys": sorted(info), "top_keys": sorted(dd),
            "location": info.get("location"), "additionalLocations": info.get("additionalLocations"),
            "timeType": info.get("timeType"), "remoteType": info.get("remoteType"), "startDate": info.get("startDate"),
            "postedOn": info.get("postedOn"), "country": (info.get("country") or {}).get("descriptor"),
            "desc_len": len(desc), "pay_in_desc": bool(re.search(r"\$\s?\d[\d,]{2,}", desc)),
            "externalUrl": info.get("externalUrl"), "hiringOrganization": (dd.get("hiringOrganization") or {}).get("name"),
        })
    # include-rule cut on what was walked (locationsText only; "N Locations" can't be judged without details)
    kept = [t for t in titles if PROFILE.include(t[0] or "", t[1] or "").keep]
    multi = sum(bool(re.match(r"\d+ Locations", t[1] or "")) for t in titles)
    res["cut"] = {"walked": len(titles), "role_ok": sum(bool(PROFILE.match_title(t[0] or "")) for t in titles),
                  "kept": len(kept), "multi_location_text": multi, "kept_titles": kept[:8]}
    return res, False


def main():
    out = {"boards": []}
    # robots.txt on one host
    r = requests.get("https://autodesk.wd1.myworkdayjobs.com/robots.txt", headers=UA, timeout=30)
    out["robots"] = r.text[:600]
    for key in BOARDS:
        res, blocked = probe(key)
        out["boards"].append(res)
        s = res.get("search", {})
        print(f"{key:45} st={res.get('status')} total={res.get('total')} walked={res.get('walked')} "
              f"pages={res.get('pages')} totals={res.get('totals_by_page')} lim50={res.get('limit50')} "
              f"search={s} facet={res.get('facet_test')} cut={ {k: v for k, v in res.get('cut', {}).items() if k != 'kept_titles'} }")
        if blocked:
            print("blocked: stopping on this host")
    # case sensitivity of the site name (registry holds DanaherJobs and danaherjobs)
    d, st = call("POST", "https://danaher.wd1.myworkdayjobs.com/wday/cxs/danaher/danaherjobs/jobs", body())
    out["case_test"] = {"status": st, "total": (d or {}).get("total")}
    # a deep offset on a large board
    d, st = call("POST", "https://motorolasolutions.wd5.myworkdayjobs.com/wday/cxs/motorolasolutions/Careers/jobs",
                 body(offset=2000))
    out["deep_offset"] = {"status": st, "n": len((d or {}).get("jobPostings") or []), "total": (d or {}).get("total")}
    # a board that doesn't exist
    d, st = call("POST", "https://autodesk.wd1.myworkdayjobs.com/wday/cxs/autodesk/NoSuchSite123/jobs", body())
    out["missing_site"] = {"status": st, "body": str(d)[:200]}
    out["requests"] = len(log)
    out["status_counts"] = collections.Counter(s for _, _, s, _ in log).most_common()
    out["mean_latency_s"] = round(sum(t for *_, t in log) / len(log), 2)
    print("case_test", out["case_test"], "deep_offset", out["deep_offset"], "missing", out["missing_site"])
    print("requests", out["requests"], out["status_counts"], "mean latency", out["mean_latency_s"])
    (HERE / "results").mkdir(exist_ok=True)
    (HERE / "results" / "workday_probe.json").write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")
    print("wrote results/workday_probe.json")


if __name__ == "__main__":
    main()
