"""One job at a time, and the autopilot that presses the buttons.

The autopilot makes one pass over the steps: announce the next one (the page moves its cursor there),
wait long enough for the person to stop it, run it, move on. Each step is tried at most once per pass, so
a step that fails or can't progress never loops. It stops the moment the person runs a step themselves.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from collections import deque

from elastic_match import db
from elastic_match.ui import runner, steps

ANNOUNCE_S = 1.8        # how long the cursor takes to reach a button before the step starts


def run_process(argv: list[str], on_start, on_line, *, stdin: str | None = None, env: dict | None = None) -> tuple[int, str, str]:
    """Run a command; stderr lines are passed on as they come. Returns (exit code, stdout, stderr)."""
    proc = subprocess.Popen(argv, cwd=db.ROOT, stdin=subprocess.DEVNULL if stdin is None else subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, encoding="utf-8", errors="replace",
                            env={**os.environ, "PYTHONIOENCODING": "utf-8", **(env or {})})
    on_start(proc)
    err: list[str] = []

    def drain():
        for line in proc.stderr:
            err.append(line)
            on_line(line.rstrip())

    t = threading.Thread(target=drain, daemon=True)
    t.start()
    if stdin is not None:
        try:
            proc.stdin.write(stdin)
            proc.stdin.close()
        except OSError:         # it ended before reading; its exit code says why
            pass
    out = proc.stdout.read()
    proc.wait()
    t.join(timeout=5)
    return proc.returncode, out, "".join(err)


def kill_tree(proc) -> None:
    """Stop a command this server started, with the processes under it."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
    else:
        proc.terminate()


def last_json(text: str):
    """The commands print one JSON value, sometimes after other lines."""
    for chunk in (text.strip(), *reversed(text.strip().splitlines())):
        try:
            return json.loads(chunk)
        except ValueError:
            continue
    return None


def describe(cmd: list[str], data) -> str:
    """One plain sentence for the activity feed."""
    d = data if isinstance(data, dict) else {}
    status, name = d.get("status"), cmd[0]
    if name == "fetch":
        if status == "ok":
            return f"{cmd[1]}: {d.get('new', 0)} new"
        return f"{cmd[1]}: {status or 'failed'}" + (f" ({d['notes']})" if d.get("notes") else "")
    if name == "score":
        what = "Read" if cmd[1] == "extract" else "Scored"
        done = f"{what} {d.get('saved', 0)} of {d.get('posts', 0)} job(s)" if "posts" in d else (
            "Scoring needs your background first: brand/inventory.md is missing" if status == "no_brand" else f"{what} nothing")
        return done + (f". {d['notes'][:1].upper()}{d['notes'][1:]}" if d.get("notes") else "")
    if name == "apply":
        return f"Picked {d.get('queued', 0)} job(s)" if status == "ok" else f"Picking: {status}"
    if cmd[:2] == ["autoapply", "prepare"]:
        waiting = len({i if isinstance(i, int) else i["app_id"] for v in d.get("needs", {}).values() for i in v})
        return f"Forms read: {d.get('ready', 0)} ready, {d.get('parked', 0)} need you, {waiting} need writing"
    if cmd[:2] == ["autoapply", "run"]:
        if status == "off":
            return "Submitting is switched off"
        return (f"Submitted {d.get('submitted', 0)}, set aside {d.get('parked', 0)}, "
                f"unsure {d.get('unconfirmed', 0)}, failed {d.get('failed', 0)}")
    return f"{' '.join(cmd[:2])}: {status or 'done'}"


class Pilot:
    def __init__(self, db_path, valves: steps.Valves, profile: str, *, run=run_process, announce_s: float = ANNOUNCE_S):
        self.db_path, self.valves, self.profile = db_path, valves, profile
        self.run, self.announce_s = run, announce_s
        self.lock = threading.RLock()
        self.feed: deque = deque(maxlen=60)
        self.report: dict | None = None         # what an agent last said, as the terminal would show it
        self.job: dict | None = None            # the step running now
        self.next: str | None = None            # the step the cursor is heading for
        self.on = False
        self.note = ""                          # why the autopilot stopped
        self._generation = 0                    # a new pass or a pause retires the old thread
        self._proc = None
        self._cancel = False

    def say(self, text: str, kind: str = "info") -> None:
        self.feed.append({"at": db.now(), "text": text, "kind": kind})

    def context(self, conn, app_ids=()) -> steps.Ctx:
        run_id = time.strftime("%Y%m%d-%H%M")
        return steps.Ctx(conn, self.valves.read(), self.profile, run_id, tuple(app_ids))

    def state(self) -> dict:
        with self.lock:
            job = None
            if self.job:
                job = {**self.job, "seconds": int(time.monotonic() - self.job["started"])}
                del job["started"]
            return {"on": self.on, "next": self.next, "note": self.note, "job": job, "feed": list(self.feed)[::-1],
                    "report": self.report}

    # --- a step ----------------------------------------------------------------------------

    def start(self, step_id: str, app_ids=(), *, by: str = "you") -> dict:
        """Run a step in the background. The person doing it takes over from the autopilot."""
        step = steps.BY_ID.get(step_id)
        if step is None:
            return {"status": "not_found"}
        with self.lock:
            if by == "you" and self.on:
                self.pause("You took over.")
            if self.job:
                return {"status": "busy", "notes": f"'{self.job['title']}' is still running"}
            if step.id == "send" and not self.valves.read()["send"]:
                return {"status": "closed", "notes": "Open the Submit valve first"}
            self.job = {"step": step.id, "title": step.title, "by": by, "started": time.monotonic(),
                        "done": 0, "total": 0, "doing": ""}
            self._cancel = False
        thread = threading.Thread(target=self._run, args=(step, app_ids), daemon=True)
        thread.start()
        return {"status": "ok", "thread": thread}

    def _run(self, step: steps.Step, app_ids) -> None:
        try:
            conn = db.connect(self.db_path)
            try:
                ctx = self.context(conn, app_ids)
                if step.prompt:
                    self._agent(step, ctx)
                else:
                    self._commands(step, ctx)
            finally:
                conn.close()
        except Exception as e:  # noqa: BLE001 - shown in the feed; the page stays up
            self.say(f"{step.title} failed: {e if isinstance(e, runner.UnknownRunner) else type(e).__name__}", "bad")
            db.write_log("ui", step.id, repr(e))
        finally:
            with self.lock:
                self.job = None

    def _exec(self, argv: list[str], **kw):
        def started(proc):
            self._proc = proc

        def line(text):
            if text.startswith("[autoapply]"):
                self.say(text.removeprefix("[autoapply] "), "you")

        try:
            return self.run(argv, started, line, **kw)
        finally:
            self._proc = None

    def _commands(self, step: steps.Step, ctx: steps.Ctx) -> None:
        commands = step.commands(ctx)
        self.job["total"] = len(commands)
        for n, cmd in enumerate(commands):
            if self._cancel:
                return
            self.job["doing"] = cmd[1] if cmd[0] == "fetch" else " ".join(cmd[:2])
            extra = ["--db", str(self.db_path)] if self.db_path else []
            code, out, err = self._exec([sys.executable, "-m", f"elastic_match.{cmd[0]}", *cmd[1:], *extra])
            data = last_json(out)
            self.job["done"] = n + 1
            if code and data is None:
                log = db.write_log("ui", step.id, err or out)
                self.say(f"{' '.join(cmd[:2])} failed, details in {log}", "bad")
            elif cmd[0] in ("fetch", "score", "apply", "autoapply"):
                short = cmd[0] == "score" and (data or {}).get("status") != "ok"        # some or all weren't scored
                self.say(describe(cmd, data), "bad" if code or short else "info")

    def _agent(self, step: steps.Step, ctx: steps.Ctx) -> None:
        agent = runner.for_step(step.id)
        if not agent.installed():
            self.say(f"{step.title} needs {agent.title}, which isn't installed", "bad")
            return
        self.job.update(total=1, doing=f"{agent.title} is working")
        try:
            r = agent.run(step.id, step.prompt(ctx), self._exec, self.db_path)
        finally:
            shutil.rmtree(db.ROOT / runner.SCRATCH, ignore_errors=True)    # it held answers and resume picks
        self.job["done"] = 1
        if self._cancel:
            return
        if r.text:
            self.report = {"title": step.title, "at": db.now(), "text": r.text[:8000]}
        if not r.ok:
            self.say(f"{step.title} failed: {r.why}. Details in {db.write_log('ui', step.id, r.log)}", "bad")
        else:
            self.say(f"{step.title}: done, see the report")

    def stop_job(self) -> dict:
        """Stop what is running. A submit run isn't killed mid-click: closing its valve ends it after the
        application it is on (elastic_match.apply reads the settings before each one)."""
        with self.lock:
            self.pause("Stopped by you.")
            if not self.job:
                return {"status": "ok"}
            if self.job["step"] == "send":
                self.valves.set("send", False)
                self.say("Submit valve closed: stopping after the current application")
                return {"status": "ok", "notes": "stopping after the current application"}
            self._cancel = True
            if self._proc is not None:
                kill_tree(self._proc)
            self.say(f"Stopped: {self.job['title']}")
            return {"status": "ok"}

    # --- the autopilot -----------------------------------------------------------------------

    def resume(self) -> dict:
        with self.lock:
            if self.on:
                return {"status": "ok"}
            self.on, self.note = True, ""
            self._generation += 1
            generation = self._generation
        thread = threading.Thread(target=self._drive, args=(generation,), daemon=True)
        thread.start()
        return {"status": "ok", "thread": thread}

    def pause(self, why: str = "Paused.") -> dict:
        with self.lock:
            if self.on:
                self.on, self.next, self.note = False, None, why
                self._generation += 1
        return {"status": "ok"}

    def _live(self, generation: int) -> bool:
        return self.on and generation == self._generation

    def _allowed(self, step: steps.Step) -> bool:
        return step.valve is None or bool(self.valves.read()[step.valve])

    def _pending(self, step: steps.Step) -> int:
        conn = db.connect(self.db_path)
        try:
            return step.pending(self.context(conn))
        finally:
            conn.close()

    def _wait(self, generation: int, seconds: float) -> bool:
        end = time.monotonic() + seconds
        while time.monotonic() < end and self._live(generation):
            time.sleep(min(0.1, seconds))
        return self._live(generation)

    def _drive(self, generation: int) -> None:
        try:
            for step in steps.STEPS:
                while self.job and self._live(generation):        # something the person started
                    time.sleep(0.2)
                if not self._live(generation):
                    return
                if not self._allowed(step) or not self._pending(step):
                    continue
                self.next = step.id
                if not self._wait(generation, self.announce_s):
                    return
                if not self._allowed(step):                        # closed while the cursor was on its way
                    continue
                r = self.start(step.id, by="autopilot")
                self.next = None
                if r["status"] == "ok":
                    r["thread"].join()
            if self._live(generation):
                self.note = "Done for now."
        except Exception as e:  # noqa: BLE001
            self.note = f"Stopped on an error ({type(e).__name__})."
            db.write_log("ui", "pilot", repr(e))
        finally:
            with self.lock:
                if generation == self._generation:
                    self.on, self.next = False, None
