"""Pipeline state from SQLite: the run report and the backlog to resume (decision 16).

The coordinator calls this instead of remembering subagent results:

    python -m elastic_match.status --run-id ID     # one run: per-source fetch counts + where its new posts got to
    python -m elastic_match.status                 # resume view: last good fetch per source + backlog by stage
    python -m elastic_match.status --churn [--days N]   # per source per day: kept, new, gone (last N days, default 14)
    python -m elastic_match.status --funnel [--weeks N] # applications: states, reply/callback/offer rates by source,
                                                  # seniority, origin and experiment arm, weekly volume (decision 23)

Output is one compact JSON object: counts only, never post content.
"""
from __future__ import annotations

import argparse
import json
import sys

from elastic_match import db, rank

PRE_TAG_STAGES = ("fetched", "needs_extraction", "normalized", "deduped")


def _stage_counts(conn, where: str, args: tuple) -> dict:
    out: dict = {}
    for r in conn.execute(f"SELECT source, stage, COUNT(*) n FROM posts WHERE {where} GROUP BY source, stage", args):
        out.setdefault(r["source"], {})[r["stage"]] = r["n"]
    return out


def run_report(conn, run_id: str) -> dict:
    fetch = []
    for r in conn.execute("SELECT * FROM fetch_runs WHERE run_id = ? ORDER BY id", (run_id,)):
        row = {k: r[k] for k in ("source", "status", "fetched", "kept", "new", "gone", "needs_extraction", "duration_s")
               if r[k] is not None}
        if r["status"] not in ("ok", "skipped"):
            row["notes"] = r["notes"]
            if r["log"]:
                row["log"] = r["log"]
        fetch.append(row)
    stages = [dict(r) for r in conn.execute(
        "SELECT stage, SUM(n_in) n_in, SUM(n_out) n_out, SUM(n_failed) n_failed FROM stage_runs "
        "WHERE run_id = ? GROUP BY stage", (run_id,))]
    return {"run_id": run_id, "fetch": fetch, "stage_runs": stages,
            "new_posts_by_stage": _stage_counts(conn, "run_id = ?", (run_id,))}


def resume_view(conn, profile: str | None = None) -> dict:
    """Backlog = posts a stage worker would pick up now. Finished posts (`scored`, including hard-filter
    failures) aren't backlog, but ones scored against an older brand are counted under `waiting`. Hard-filter
    passes waiting for the LLM read are backlog only once the brand inventory exists, and are reported under
    `waiting` until then so they don't vanish."""
    last = {r["source"]: r["at"] for r in conn.execute(
        "SELECT source, MAX(at) at FROM fetch_runs WHERE status = 'ok' AND (? IS NULL OR profile = ?) GROUP BY source",
        (profile, profile))}
    ph = ",".join("?" * len(PRE_TAG_STAGES))
    by_profile = "(? IS NULL OR profile = ?)"
    backlog = _stage_counts(conn, f"stage IN ({ph}) AND {by_profile}", (*PRE_TAG_STAGES, profile, profile))
    _merge(backlog, _stage_counts(conn, f"stage = 'tagged' AND hard_pass IS NULL AND {by_profile}", (profile, profile)))
    awaiting_llm = _stage_counts(conn, f"stage = 'tagged' AND hard_pass = 1 AND {by_profile}", (profile, profile))
    waiting: dict = {}
    if rank.brand_version():
        _merge(backlog, awaiting_llm)
        if stale := rank.awaiting(conn, profile)["stale"]:
            waiting["llm_rank_out_of_date"] = stale     # scored against an older brand; `rank pull` hands them out again
    elif awaiting_llm:
        waiting["llm_rank_needs_brand"] = {s: c["tagged"] for s, c in awaiting_llm.items()}
    queued = conn.execute("SELECT COUNT(*) FROM posts WHERE stage = 'queued'").fetchone()[0]
    out = {"last_good_fetch": last, "backlog": backlog, "queued_for_owner": queued}
    if waiting:
        out["waiting"] = waiting
    return out


def _merge(into: dict, more: dict) -> None:
    for src, stages in more.items():
        for stage, n in stages.items():
            into.setdefault(src, {})[stage] = into.get(src, {}).get(stage, 0) + n


def churn(conn, profile: str | None = None, days: int = 14) -> dict:
    """How fast posts turn over, from fetch_runs (never pruned). Per source per day (UTC): kept = live
    matching posts at the day's last good run, new = first seen, gone = seen by the previous good run but
    not this one (null for sources that can't tell). A run with no `since` (first or forced full fetch) is
    a baseline: everything looks new, so its `new` isn't churn and is reported as `baseline` instead. The
    summary gives average daily new/gone as a share of the average kept count."""
    rows = conn.execute(
        "SELECT source, substr(at, 1, 10) day, at, since, kept, new, gone FROM fetch_runs WHERE status = 'ok' "
        "AND (? IS NULL OR profile = ?) AND julianday('now') - julianday(at) <= ? ORDER BY source, at",
        (profile, profile, days)).fetchall()
    by_src: dict = {}
    for r in rows:
        d = by_src.setdefault(r["source"], {}).setdefault(r["day"], {"runs": 0, "kept": None, "new": 0, "gone": None})
        d["runs"] += 1
        d["kept"] = r["kept"]
        if r["since"] is None:
            d["baseline"] = d.get("baseline", 0) + (r["new"] or 0)
        else:
            d["new"] += r["new"] or 0
        if r["gone"] is not None:
            d["gone"] = (d["gone"] or 0) + r["gone"]
    summary = {}
    for src, by_day in by_src.items():
        ds = list(by_day.values())
        kept = [d["kept"] for d in ds if d["kept"] is not None]
        gone = [d["gone"] for d in ds if d["gone"] is not None]
        avg_kept = sum(kept) / len(kept) if kept else 0
        s = {"days": len(ds), "avg_kept": round(avg_kept, 1), "avg_new": round(sum(d["new"] for d in ds) / len(ds), 1)}
        s["avg_gone"] = round(sum(gone) / len(gone), 1) if gone else None
        if avg_kept:
            s["new_pct_per_day"] = round(100 * s["avg_new"] / avg_kept, 1)
            if s["avg_gone"] is not None:
                s["gone_pct_per_day"] = round(100 * s["avg_gone"] / avg_kept, 1)
        summary[src] = s
    return {"days": days, "summary": summary, "by_day": by_src}


CALLBACK_STATES = ("interviewing", "offer")   # the north-star event: any callback, screen, interview or offer
NOT_SUBMITTED = ("queued", "ready", "parked", "submitting", "unconfirmed", "closed")   # never in a rate


def _rates(states: list[str], days_to_reply: list[float]) -> dict:
    """careerindex's funnel numbers for one group of submitted applications, plus callback rate."""
    n = len(states)
    replied = sum(s in ("interviewing", "offer", "rejected") for s in states)
    called = sum(s in CALLBACK_STATES for s in states)
    out = {"submitted": n, "replied": replied, "callbacks": called}
    if n:
        out["reply_rate"] = round(replied / n, 3)
        out["callback_rate"] = round(called / n, 3)
        out["offer_rate"] = round(states.count("offer") / n, 3)
    if days_to_reply:
        out["avg_days_to_reply"] = round(sum(days_to_reply) / len(days_to_reply), 1)
    return out


def _beta(k: int, n: int, draws: int, rng) -> list[float]:
    return [rng.betavariate(1 + k, 1 + n - k) for _ in range(draws)]


def arm_stats(arms: dict[str, tuple[int, int]], min_n: int = 30, draws: int = 20000, seed: int = 7) -> dict:
    """Beta(1,1)-Binomial posterior per arm (spec 5.3): mean, 95% interval, P(arm beats control). The
    first arm named `control` (else the first listed) is the baseline. A verdict needs n >= min_n in every
    arm and P > 0.95; anything else is `insufficient` or `no_difference_yet`, never a winner from noise."""
    import random
    rng = random.Random(seed)
    samples = {a: _beta(k, n, draws, rng) for a, (k, n) in arms.items()}
    base = "control" if "control" in arms else next(iter(arms), None)
    out: dict = {}
    for a, (k, n) in arms.items():
        s = sorted(samples[a])
        row = {"n": n, "callbacks": k, "mean": round(sum(s) / draws, 3),
               "ci95": [round(s[int(0.025 * draws)], 3), round(s[int(0.975 * draws) - 1], 3)]}
        if a != base and base is not None:
            row["p_beats_control"] = round(sum(x > y for x, y in zip(samples[a], samples[base])) / draws, 3)
        out[a] = row
    if base is None or len(arms) < 2:
        verdict = "insufficient"
    elif any(n < min_n for _, n in arms.values()):
        verdict = "insufficient"
    else:
        best = max((a for a in arms if a != base), key=lambda a: out[a]["p_beats_control"])
        p = out[best]["p_beats_control"]
        verdict = f"{best}_wins" if p > 0.95 else (f"{base}_wins" if p < 0.05 else "no_difference_yet")
    return {"baseline": base, "min_n": min_n, "verdict": verdict, "arms": out}


def funnel(conn, profile: str | None = None, weeks: int = 12) -> dict:
    """Application funnel (careerindex analytics + Elastic Match experiments): counts by state, rates overall,
    by source, by seniority, by origin (manual | match; a promoted pick is manual) and per experiment arm,
    and weekly volume. Counts only. `by_state` covers every application; everything else covers submitted
    ones only. `unconfirmed` shows up in by_state alone: whether it went out isn't known, so it stays out
    of the rates until the owner marks it submitted."""
    from datetime import datetime
    from elastic_match import apply
    from elastic_match.tag import get_tags
    rows = conn.execute("SELECT a.*, p.source, p.profile FROM applications a JOIN posts p ON p.id = a.post_id "
                        "WHERE (? IS NULL OR p.profile = ?)", (profile, profile)).fetchall()
    by_state: dict[str, int] = {}
    groups: dict[str, dict[str, list]] = {"source": {}, "seniority": {}, "origin": {}}
    overall: list[str] = []
    overall_days: list[float] = []
    arms: dict[str, dict[str, list[int]]] = {}
    weekly: dict[str, int] = {}
    for r in rows:
        s = apply.state(conn, r)
        by_state[s] = by_state.get(s, 0) + 1
        if not r["submitted_at"] or s in NOT_SUBMITTED:
            continue
        days = None
        if r["first_response_at"]:
            days = (datetime.fromisoformat(r["first_response_at"]) - datetime.fromisoformat(r["submitted_at"])
                    ).total_seconds() / 86400
        overall.append(s)
        if days is not None:
            overall_days.append(days)
        sen = (get_tags(conn, r["post_id"]).get("seniority") or ["unknown"])[0]
        for kind, key in (("source", r["source"]), ("seniority", sen), ("origin", r["origin"])):
            g = groups[kind].setdefault(key, [[], []])
            g[0].append(s)
            if days is not None:
                g[1].append(days)
        if r["hypothesis_id"]:
            k_n = arms.setdefault(r["hypothesis_id"], {}).setdefault(r["arm"], [0, 0])
            k_n[0] += s in CALLBACK_STATES
            k_n[1] += 1
        wk = datetime.fromisoformat(r["submitted_at"]).strftime("%G-W%V")
        weekly[wk] = weekly.get(wk, 0) + 1
    out = {"applications": len(rows), "by_state": by_state, "overall": _rates(overall, overall_days),
           "by_source": {k: _rates(*v) for k, v in sorted(groups["source"].items())},
           "by_seniority": {k: _rates(*v) for k, v in sorted(groups["seniority"].items())},
           "by_origin": {k: _rates(*v) for k, v in sorted(groups["origin"].items())},
           "weekly_submitted": dict(sorted(weekly.items())[-weeks:])}
    if arms:
        hyp = {r["id"]: r for r in conn.execute("SELECT id, status FROM hypotheses")}
        out["experiments"] = {h: {"status": hyp[h]["status"] if h in hyp else None,
                                  **arm_stats({a: tuple(v) for a, v in by_arm.items()})}
                              for h, by_arm in arms.items()}
    return out


def main(argv=None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="python -m elastic_match.status")
    ap.add_argument("--run-id")
    ap.add_argument("--profile")
    ap.add_argument("--churn", action="store_true")
    ap.add_argument("--funnel", action="store_true")
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--weeks", type=int, default=12)
    ap.add_argument("--db")
    a = ap.parse_args(argv)
    conn = db.connect(a.db)
    if a.funnel:
        out = funnel(conn, a.profile, a.weeks)
    elif a.churn:
        out = churn(conn, a.profile, a.days)
    else:
        out = run_report(conn, a.run_id) if a.run_id else resume_view(conn, a.profile)
    print(json.dumps(out, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
