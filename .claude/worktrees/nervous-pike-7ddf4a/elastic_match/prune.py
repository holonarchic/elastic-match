"""Automatic pruning (decision 18). Runs at the start of every coordinator run.

    python -m elastic_match.prune [--dry-run]

Limits come from `[retention]` in config/settings.toml:
- post_expiry_days: a post is expired when its source has fetched successfully more than this
  many days after the post was last seen (so it's gone from the source, not just unchecked
  while the owner was away). Expired posts are deleted, with their raw pages and dup links,
  unless they were queued or applied to: those are experiment records and are kept.
- raw_page_days: raw_pages rows go once extracted, or after this many days regardless.
- log_days: files in data/logs older than this are deleted.
The run log (fetch_runs, data/fetch_runs.jsonl) is the audit trail and is never pruned.
Prints counts only.
"""
from __future__ import annotations

import argparse
import json
import sys
import time

from elastic_match import db

DEFAULTS = {"post_expiry_days": 30, "raw_page_days": 14, "log_days": 30}


def prune(conn, dry_run: bool = False, limits: dict | None = None) -> dict:
    lim = DEFAULTS | db.settings().get("retention", {}) | (limits or {})
    keep = ",".join("?" * len(db.KEEP_STAGES))
    expired_sql = f"""
        SELECT p.id FROM posts p
        JOIN (SELECT source, MAX(at) at FROM fetch_runs WHERE status = 'ok' GROUP BY source) f ON f.source = p.source
        WHERE julianday(f.at) - julianday(p.last_seen_at) > ? AND p.stage NOT IN ({keep})
          AND p.id NOT IN (SELECT post_id FROM applications)"""
    expired = [r[0] for r in conn.execute(expired_sql, (lim["post_expiry_days"], *db.KEEP_STAGES))]
    raw = conn.execute("SELECT COUNT(*) FROM raw_pages WHERE extracted_at IS NOT NULL "
                       "OR julianday('now') - julianday(fetched_at) > ?", (lim["raw_page_days"],)).fetchone()[0]
    cutoff = time.time() - lim["log_days"] * 86400
    old_logs = [p for p in db.LOGS.glob("*.log") if p.stat().st_mtime < cutoff] if db.LOGS.exists() else []

    if not dry_run:
        for i in range(0, len(expired), 500):
            chunk = expired[i:i + 500]
            ph = ",".join("?" * len(chunk))
            conn.execute(f"DELETE FROM dup_links WHERE canonical_id IN ({ph})", chunk)
            conn.execute(f"DELETE FROM posts WHERE id IN ({ph})", chunk)  # cascades raw_pages, own dup_links
        conn.execute("DELETE FROM raw_pages WHERE extracted_at IS NOT NULL "
                     "OR julianday('now') - julianday(fetched_at) > ?", (lim["raw_page_days"],))
        for p in old_logs:
            p.unlink(missing_ok=True)
        conn.commit()
    return {"stage": "prune", "dry_run": dry_run, "expired_posts": len(expired), "raw_pages": raw,
            "logs": len(old_logs), "limits": lim}


def main(argv=None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="python -m elastic_match.prune")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--db")
    a = ap.parse_args(argv)
    print(json.dumps(prune(db.connect(a.db), a.dry_run)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
