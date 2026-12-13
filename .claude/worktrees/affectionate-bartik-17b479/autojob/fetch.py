"""Run one source's fetcher for one search profile and print a one-line JSON summary.

This is the deterministic entry point the source-fetcher subagent calls (dispatched by the
fetch-manager skill; see decisions 11 and 13). It never prints
posts, only counts, and appends every run to data/fetch_runs.jsonl (decision 1, "everything
is logged"). No LLM calls and no API key: LLM work happens in Claude Code sessions.

    python -m autojob.fetch --list [--profile P]          # sources the profile uses + readiness
    python -m autojob.fetch SOURCE [--profile P] [--since ISO|all] [--run-id ID] [--db PATH]

Without --since, the source resumes from its last successful fetch for this profile
(decision 16); `--since all` forces a full fetch. Every run is recorded in the SQLite
fetch_runs table and data/fetch_runs.jsonl. Tracebacks go to data/logs/ and only the log
path is returned (decision 19).

Statuses: ok | skipped (profile doesn't use it) | no_fetcher (module not built yet) |
not_ready (source not probed/passed) | blocked | schema_changed | error.
"""
from __future__ import annotations

import argparse
import importlib
import json
import sys
import time
import tomllib
import traceback
from datetime import datetime, timezone
from pathlib import Path

from autojob import db
from autojob.search_map import CONFIG, load
from autojob.sources import Blocked, SchemaChanged

ROOT = CONFIG.parent
RUN_LOG = ROOT / "data" / "fetch_runs.jsonl"


def registry() -> dict:
    with open(CONFIG / "sources.toml", "rb") as f:
        return tomllib.load(f)


def has_fetcher(source: str) -> bool:
    return (ROOT / "autojob" / "sources" / f"{source}.py").exists()


def list_sources(profile_name: str | None) -> list[dict]:
    p, reg = load(profile_name), registry()
    out = []
    for name, s in p.sources().items():
        meta = reg.get(name, {})
        out.append({"source": name, "mode": s.get("mode"), "uses": p.uses(name), "access": meta.get("access", "unknown"),
                    "status": meta.get("status", "unregistered"), "role": meta.get("role"), "skill": meta.get("skill"),
                    "fetcher": has_fetcher(name), "intents_mapped": sorted(p.plan(name))})
    return out


def run(source: str, profile_name: str | None, since: str | None, run_id: str | None, db_path: str | None = None) -> dict:
    p = load(profile_name)
    meta = registry().get(source, {})
    conn = db.connect(db_path)
    if since is None:
        since = db.last_good_fetch(conn, source, p.name)
    elif since == "all":
        since = None
    base = {"source": source, "profile": p.name, "run_id": run_id, "since": since,
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "access": meta.get("access", "unknown")}
    t0 = time.monotonic()
    if not p.uses(source):
        res = {"status": "skipped", "notes": "profile does not use this source"}
    elif meta.get("status") != "passed":
        res = {"status": "not_ready", "notes": f"source status is {meta.get('status', 'unregistered')}; probe it first (source-probe skill)"}
    elif not has_fetcher(source):
        res = {"status": "no_fetcher", "notes": f"autojob/sources/{source}.py not built yet; access method is in skill {meta.get('skill')}"}
    else:
        try:
            res = {"status": "ok", **importlib.import_module(f"autojob.sources.{source}").fetch(p, since, conn=conn, run_id=run_id)}
        except Blocked as e:
            res = {"status": "blocked", "notes": str(e)}
        except SchemaChanged as e:
            res = {"status": "schema_changed", "notes": str(e)}
        except Exception as e:  # noqa: BLE001 - report, don't crash the run
            res = {"status": "error", "notes": f"{type(e).__name__}: {str(e)[:200]}",
                   "log": db.write_log(run_id, source, traceback.format_exc())}
    out = base | res | {"duration_s": round(time.monotonic() - t0, 1)}
    db.record_fetch_run(conn, out)
    conn.commit()
    log = Path(db_path).parent / "fetch_runs.jsonl" if db_path else RUN_LOG   # a scratch DB keeps its own run log
    log.parent.mkdir(exist_ok=True)
    with open(log, "a", encoding="utf-8") as f:
        f.write(json.dumps(out, ensure_ascii=False) + "\n")
    return out


def main(argv=None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="python -m autojob.fetch")
    ap.add_argument("source", nargs="?")
    ap.add_argument("--profile")
    ap.add_argument("--since")
    ap.add_argument("--run-id")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--db", help="SQLite file (default data/autojob.db); for tests and dry runs")
    a = ap.parse_args(argv)
    if a.list or not a.source:
        print(json.dumps(list_sources(a.profile), indent=1))
        return 0
    out = run(a.source, a.profile, a.since, a.run_id, a.db)
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out["status"] in ("ok", "skipped") else 2


if __name__ == "__main__":
    sys.exit(main())
