"""ELM-57: several processes write to one SQLite file at once (parallel source fetchers, stage commands)."""
import subprocess
import sys
import threading
import time
from pathlib import Path

from elastic_match import db

ROOT = Path(__file__).resolve().parent.parent

WRITER = """
import sys, time
sys.path.insert(0, {root!r})
from elastic_match import db
conn = db.connect({path!r})
for b in range(20):
    for j in range(25):
        db.upsert_post(conn, {src!r}, f"{{b}}-{{j}}", {{"title": "t", "description_text": "d" * 2000}}, run_id="r", profile="p")
    conn.commit()
db.record_fetch_run(conn, {{"source": {src!r}, "at": db.now(), "status": "ok"}})
conn.commit()
"""


def test_write_waits_out_a_long_lock(tmp_path, monkeypatch):
    """A writer that finds the lock held past its busy timeout retries instead of failing."""
    monkeypatch.setattr(db, "LOCK_BACKOFF", 0.05)
    path = tmp_path / "t.db"
    db.connect(path).close()
    locked, done = threading.Event(), threading.Event()

    def holder():
        a = db.connect(path)
        a.execute("BEGIN IMMEDIATE")
        a.execute("INSERT INTO stage_runs (stage, at) VALUES ('hold', ?)", (db.now(),))
        locked.set()
        time.sleep(0.8)
        a.commit()
        a.close()
        done.set()

    t = threading.Thread(target=holder)
    t.start()
    locked.wait(5)
    b = db.connect(path, timeout=0.05)          # gives up on SQLite's own wait almost at once
    assert db.upsert_post(b, "greenhouse", "1", {"title": "x"}, run_id="r", profile="p")
    b.commit()
    t.join()
    assert done.is_set()
    assert b.execute("SELECT COUNT(*) FROM stage_runs").fetchone()[0] == 1


def test_other_errors_are_not_retried(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    t0 = time.monotonic()
    try:
        conn.execute("SELECT * FROM no_such_table")
    except Exception as e:  # noqa: BLE001
        assert "no such table" in str(e)
    assert time.monotonic() - t0 < 0.5


def test_parallel_writer_processes(tmp_path):
    path = str(tmp_path / "t.db")
    sources = ["greenhouse", "lever", "ashby", "workday", "careers", "s6"]
    procs = [subprocess.Popen([sys.executable, "-c", WRITER.format(root=str(ROOT), path=path, src=s)],
                              stderr=subprocess.PIPE, text=True) for s in sources]
    errs = [p.communicate(timeout=120)[1] for p in procs]
    assert [p.returncode for p in procs] == [0] * len(sources), errs
    conn = db.connect(path)
    assert conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 500 * len(sources)
    assert conn.execute("SELECT COUNT(*) FROM fetch_runs").fetchone()[0] == len(sources)


def test_legacy_database_is_adopted_after_the_rename(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "elastic-match.db")
    monkeypatch.setattr(db, "LEGACY_DB_PATH", tmp_path / "autojob.db")
    old = db.connect(tmp_path / "autojob.db")
    db.upsert_post(old, "greenhouse", "1", {"title": "x"}, run_id="r", profile="p")
    old.commit()
    old.close()
    conn = db.connect()
    assert conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 1
    assert not (tmp_path / "autojob.db").exists()
    assert not db.adopt_legacy_db()


def test_a_new_database_can_be_opened_by_several_at_once(tmp_path):
    """Each one used to look for missing columns first and add them after, so two could add the same one."""
    errs = []

    def opener(path, gate):
        gate.wait()
        try:
            db.connect(path).close()
        except Exception as e:  # noqa: BLE001
            errs.append(str(e))

    for n in range(15):
        gate = threading.Barrier(6)
        ts = [threading.Thread(target=opener, args=(tmp_path / f"{n}.db", gate)) for _ in range(6)]
        [t.start() for t in ts]
        [t.join() for t in ts]
    assert not errs
