"""One job at a time, and the autopilot that presses the buttons.

Once started, the autopilot keeps going until it is paused: announce the next step (the page moves its marker
there), wait long enough for the person to stop it, run it, move on, and when nothing is left, watch for new
work. A step is tried again only when the amount of work waiting for it has changed, its switch was turned
back on, or its time to look again has come (REPEAT_S), so one that fails or can't progress never loops.
Every step has its own switch: stopping one leaves the others running. Running a step yourself pauses it.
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

REPEAT_S = {"find": 24 * 3600, "mail": 3600}     # look outside again after this long, whatever is waiting
IDLE_S = 2.0            # how often it looks for new work when there is none
ANNOUNCE_S = 1.8        # how long the page's marker takes to reach a step before it starts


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
            dropped = sum((d.get("dropped") or {}).values())
            return f"{cmd[1]}: {d.get('new', 0)} new" + (f", {dropped} didn't fit your search" if dropped else "")
        return f"{cmd[1]}: {status or 'failed'}" + (f" ({d['notes']})" if d.get("notes") else "")
    if name == "dedupe" and "canonical" in d:
        return f"Sorted {d['checked']} job(s): {d['canonical']} kept, {d['duplicates']} duplicate(s) removed"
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
        self.next: str | None = None            # the step the marker is heading for
        self.on = False
        self.held: str | None = None            # the step that just finished, while the person checks it
        self.note = ""                          # why the autopilot stopped
        self._generation = 0                    # a new pass or a pause retires the old thread
        self._proc = None
        self._cancel = False
        self._tried: dict[str, tuple[int, float]] = {}     # step -> (what was still waiting after it ran, when)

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
            return {"on": self.on, "held": self.held, "next": self.next, "note": self.note, "job": job, "feed": list(self.feed)[::-1],
                    "report": self.report, "again": self._again()}

    def _again(self) -> int | None:
        """Seconds until the autopilot searches for jobs again by itself."""
        if not self.on or "find" not in self._tried or not self.valves.local()["find"]:
            return None
        return max(0, int(REPEAT_S["find"] - (time.monotonic() - self._tried["find"][1])))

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
                return {"status": "closed", "notes": "Switch Submit on first"}
            self.job = {"step": step.id, "title": step.title, "by": by, "started": time.monotonic(),
                        "done": 0, "total": 0, "doing": "", "part": None, "waiting": 0}
            self._cancel = False
        thread = threading.Thread(target=self._run, args=(step, app_ids), daemon=True)
        thread.start()
        return {"status": "ok", "thread": thread}

    def _run(self, step: steps.Step, app_ids) -> None:
        try:
            conn = db.connect(self.db_path)
            try:
                ctx = self.context(conn, app_ids)
                self.job["waiting"] = step.pending(ctx)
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
            self.job.update(part=n, doing=("Asking " if cmd[0] == "fetch" else "") + steps.part(cmd)[0])
            extra = ["--db", str(self.db_path)] if self.db_path else []
            code, out, err = self._exec([sys.executable, "-m", f"elastic_match.{cmd[0]}", *cmd[1:], *extra])
            data = last_json(out)
            self.job["done"] = n + 1
            if code and data is None:
                log = db.write_log("ui", step.id, err or out)
                self.say(f"{' '.join(cmd[:2])} failed, details in {log}", "bad")
            elif cmd[0] in ("fetch", "dedupe", "apply", "autoapply"):
                self.say(describe(cmd, data), "bad" if code else "info")

    def _agent(self, step: steps.Step, ctx: steps.Ctx) -> None:
        agent = runner.for_step(step.id)
        if not agent.installed():
            self.say(f"{step.title} needs {agent.title}, which isn't installed", "bad")
            return
        waiting = step.pending(ctx)
        self.job.update(total=1, doing=f"{agent.title} is working")
        try:
            r = agent.run(step.id, step.prompt(ctx), self._exec, self.db_path)
        finally:
            shutil.rmtree(db.ROOT / runner.SCRATCH, ignore_errors=True)    # it held answers and resume picks
        self.job["done"] = 1
        if self._cancel:
            return
        if r.text:
            self.report = {"step": step.id, "title": step.title, "at": db.now(), "text": r.text[:8000]}
        if not r.ok:
            self.say(f"{step.title} failed: {r.why}. Details in {db.write_log('ui', step.id, r.log)}", "bad")
        elif step.id == "score" and waiting and step.pending(ctx) >= waiting:       # its word isn't enough
            self.say(f"{step.title}: {agent.title} finished, but nothing was scored. See the report", "bad")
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

    def switch(self, name: str, value) -> None:
        """Turn a valve. Closing a step's own valve while it runs stops that step; the others carry on."""
        self.valves.set(name, value)
        with self.lock:
            step = next((s for s in steps.STEPS if s.valve == name), None)
            if step is None:
                return
            if value:
                self._tried.pop(step.id, None)
                self.say(f"{step.title}: resumed")
                return
            self.say(f"{step.title}: stopped")
            if self.job and self.job["step"] == step.id:
                if step.id == "send":           # never killed mid-click, see stop_job
                    self.say("Finishing the application it is on first")
                    return
                self._cancel = True
                if self._proc is not None:
                    kill_tree(self._proc)

    # --- the autopilot -----------------------------------------------------------------------

    def resume(self) -> dict:
        with self.lock:
            if self.on:
                return {"status": "ok"}
            self.on, self.note = True, ""
            self._tried.clear()
            self._generation += 1
            generation = self._generation
        thread = threading.Thread(target=self._drive, args=(generation,), daemon=True)
        thread.start()
        return {"status": "ok", "thread": thread}

    def carry_on(self) -> dict:
        """The person has looked at the step that just finished."""
        self.held = None
        return {"status": "ok"}

    def _hold(self, generation: int, step: steps.Step) -> None:
        """With "pause after every step" on, wait here until the person continues, pauses or turns it off."""
        with self.lock:
            if not self._live(generation) or not self.valves.local()["hold"]:
                return
            self.held = step.id
        while self._live(generation) and self.held and self.valves.local()["hold"]:
            time.sleep(0.1)
        with self.lock:
            if self._live(generation):
                self.held = None

    def pause(self, why: str = "Paused.") -> dict:
        with self.lock:
            if self.on:
                self.on, self.next, self.held, self.note = False, None, None, why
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

    def _show(self, generation: int, *, next: str | None = None, note: str = "") -> bool:
        """What the page says, unless a pause got there first."""
        with self.lock:
            if self._live(generation):
                self.next, self.note = next, note
                return True
            return False

    def _due(self, step: steps.Step) -> bool:
        waiting = self._pending(step)
        if not waiting or not self._allowed(step):
            return False
        left, at = self._tried.get(step.id, (None, 0.0))
        if left is None:
            return True
        repeat = REPEAT_S.get(step.id)
        if repeat and time.monotonic() - at >= repeat:
            return True
        return step.id != "find" and waiting != left      # what waits for "find" is sites, not work

    def _drive(self, generation: int) -> None:
        try:
            while self._live(generation):
                ran = False
                for step in steps.STEPS:
                    while self.job and self._live(generation):        # something the person started
                        time.sleep(0.2)
                    if not self._live(generation):
                        return
                    if not self._due(step):
                        continue
                    if not self._show(generation, next=step.id):
                        return
                    if not self._wait(generation, self.announce_s):
                        return
                    if not self._allowed(step):                        # stopped while the marker was on its way
                        self.next = None
                        continue
                    r = self.start(step.id, by="autopilot")
                    self.next = None
                    if r["status"] == "ok":
                        ran = True
                        r["thread"].join()
                        if self._allowed(step):                        # one stopped midway starts afresh when resumed
                            self._tried[step.id] = (self._pending(step), time.monotonic())
                        self._hold(generation, step)
                if not ran:
                    self._show(generation, note="Nothing to do right now. Watching for new work.")
                    self._wait(generation, IDLE_S)
        except Exception as e:  # noqa: BLE001
            self.note = f"Stopped on an error ({type(e).__name__})."
            db.write_log("ui", "pilot", repr(e))
        finally:
            with self.lock:
                if generation == self._generation:
                    self.on, self.next, self.held = False, None, None
