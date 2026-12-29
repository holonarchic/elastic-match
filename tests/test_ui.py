"""The control room (decision 36). No command, browser or model runs: a stand-in runs instead."""
import io
import json
import sys
import threading
import time
import tomllib
import urllib.error
import urllib.request

import pytest

from elastic_match import apply, db
from elastic_match.ui import pilot, runner, server, steps

TOML = """default_profile = "tech-vancouver"

[autoapply]
enabled = false         # fill and submit
channels = []           # e.g. ["greenhouse", "ashby"]; listing a channel is permission
autoqueue = false
daily_limit = 10

[other]
enabled = false
"""


@pytest.fixture
def env(tmp_path, monkeypatch):
    settings = tmp_path / "settings.toml"
    settings.write_text(TOML, encoding="utf-8")
    monkeypatch.setattr(steps, "SETTINGS", settings)
    monkeypatch.setattr(db, "settings", lambda: tomllib.loads(settings.read_text(encoding="utf-8")))
    monkeypatch.setattr(db, "LOGS", tmp_path / "logs")
    path = str(tmp_path / "t.db")
    conn = db.connect(path)
    db.upsert_post(conn, "greenhouse", "1", {"company": "Acme", "title": "Engineer", "url": "https://x.test/1",
                                             "ats": "greenhouse"}, run_id="r", profile="tech-vancouver")
    conn.commit()
    return tmp_path, path, conn, settings


class Fake:
    def __init__(self):
        self.ran = []

    def __call__(self, argv, on_start, on_line, **kw):
        self.ran.append(argv[2].removeprefix("elastic_match."))
        return 0, json.dumps({"status": "ok"}), ""


def until(test, seconds=10):
    end = time.monotonic() + seconds
    while not test():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.02)


def make_pilot(env, fake=None):
    tmp, path, _, _ = env
    return pilot.Pilot(path, steps.Valves(tmp / "ui.json"), "tech-vancouver", run=fake or Fake(), announce_s=0.01)


def test_valves_keep_comments_and_touch_only_autoapply(env):
    tmp, _, _, settings = env
    valves = steps.Valves(tmp / "ui.json")
    valves.set("send", True)
    valves.set("channels", ["ashby", "workday"])
    valves.set("daily_limit", 500)
    valves.set("min_score", 55)                        # a key the file didn't have
    valves.set("score", True)
    text = settings.read_text(encoding="utf-8")
    data = tomllib.loads(text)
    assert data["autoapply"] == {"enabled": True, "channels": ["ashby"], "autoqueue": False, "daily_limit": 100,
                                 "min_score": 55}
    assert data["other"]["enabled"] is False
    assert "# fill and submit" in text and '# e.g. ["greenhouse", "ashby"]' in text
    assert valves.read()["score"] is True
    with pytest.raises(ValueError):
        valves.set("nope", 1)


def test_autopilot_runs_only_what_the_valves_allow(env, monkeypatch):
    monkeypatch.setattr(steps, "_sources", lambda ctx: ["greenhouse"])
    monkeypatch.setattr(steps.fetch, "list_sources", lambda p: [])
    fake = Fake()
    p = make_pilot(env, fake)
    p.valves.set("find", False)
    driving = p.resume()["thread"]
    until(lambda: "Watching" in p.note)
    assert fake.ran == ["normalize", "dedupe", "tag", "rank"]        # the only step switched on; not tried again
    assert p.on is True                                              # it keeps watching until paused
    p.switch("find", True)
    until(lambda: "fetch" in fake.ran)
    until(lambda: "Watching" in p.note)
    assert fake.ran.count("fetch") == 1
    p.pause()
    driving.join(10)
    assert p.on is False and not driving.is_alive()


def test_stopping_one_step_leaves_the_autopilot_running(env, monkeypatch):
    monkeypatch.setattr(steps, "_sources", lambda ctx: ["greenhouse", "ashby"])
    monkeypatch.setattr(steps.fetch, "list_sources", lambda p: [])
    ran, inside, go = [], threading.Event(), threading.Event()

    def slow(argv, on_start, on_line, **kw):
        ran.append(argv[2].removeprefix("elastic_match."))
        if ran[-1] == "fetch":
            inside.set()
            go.wait(10)
        return 0, '{"status": "ok"}', ""

    p = make_pilot(env, slow)
    p.resume()
    assert inside.wait(10)
    p.switch("find", False)
    go.set()
    until(lambda: "rank" in ran)
    assert p.on is True and ran.count("fetch") == 1                  # the second site was never asked
    p.pause()


def test_pausing_after_every_step_waits_for_the_person(env, monkeypatch):
    monkeypatch.setattr(steps, "_sources", lambda ctx: ["greenhouse"])
    monkeypatch.setattr(steps.fetch, "list_sources", lambda p: [])
    fake = Fake()
    p = make_pilot(env, fake)
    p.valves.set("hold", True)
    p.resume()
    until(lambda: p.held == "find")
    time.sleep(0.3)
    assert "normalize" not in fake.ran and p.on is True
    p.carry_on()
    until(lambda: p.held == "sort")
    p.pause()
    assert p.held is None and p.on is False


def test_a_person_takes_over_and_submit_needs_its_valve(env):
    p = make_pilot(env)
    p.announce_s = 30
    driving = p.resume()["thread"]
    assert p.start("send")["status"] == "closed"
    driving.join(5)
    assert not driving.is_alive() and p.on is False and p.note == "You took over."


def test_one_job_at_a_time_and_stopping_a_submit_closes_its_valve(env):
    go = threading.Event()

    def slow(argv, on_start, on_line):
        go.wait(10)
        return 0, '{"status": "ok"}', ""

    p = make_pilot(env, slow)
    p.valves.set("send", True)
    first = p.start("send")
    assert p.start("sort")["status"] == "busy"
    p.stop_job()
    assert p.valves.read()["send"] is False
    go.set()
    first["thread"].join(10)
    assert p.job is None


def test_server_needs_its_token_and_host(env):
    tmp, path, conn, _ = env
    s = server.make_server(path, "tech-vancouver", 0, run=Fake())
    threading.Thread(target=s.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{s.server_address[1]}"

    def call(route, body=None, token=s.token, host=None):
        headers = {"X-Token": token, **({"Host": host} if host else {})}
        req = urllib.request.Request(url + route, headers=headers, data=None if body is None else json.dumps(body).encode())
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    try:
        assert call("/api/state", token="wrong")[0] == 403
        assert call("/api/item", {"do": "queue"}, token="")[0] == 403
        assert call("/", host="evil.example")[0] == 403
        assert s.token.encode() in call("/", token="")[1]
        post_id = conn.execute("SELECT id FROM posts").fetchone()[0]
        assert json.loads(call("/api/item", {"do": "queue", "post": post_id})[1])["status"] == "ok"
        state = json.loads(call("/api/state")[1])
        assert [x["id"] for x in state["steps"]] == [x.id for x in steps.STEPS]
        assert state["applications"][0]["summary"] == "Engineer @ Acme"
        app_id = state["applications"][0]["app_id"]
        call("/api/item", {"do": "submitted", "app": app_id})
        call("/api/item", {"do": "outcome", "app": app_id, "stage": "interview"})
        assert apply.listing(conn)[0]["state"] == "interviewing"
        assert call("/api/item", {"do": "withdraw", "app": "x"})[0] == 400
        assert call(f"/resume?app={app_id}&t={s.token}", token="")[0] == 404
    finally:
        s.shutdown()
        s.server_close()


def use(env, name):
    env[3].write_text(TOML + f'\n[agent]\nrunner = "{name}"\n', encoding="utf-8")


@pytest.fixture
def installed(env, monkeypatch, tmp_path):
    monkeypatch.setattr(runner.shutil, "which", lambda exe: f"/bin/{exe}")
    monkeypatch.setattr(db, "DATA", tmp_path)
    monkeypatch.setattr(runner, "SCRATCH", str(tmp_path / "agent-io"))
    monkeypatch.setattr(runner, "REFUSALS", str(tmp_path / "agent-io" / "refused.txt"))
    return env


def test_what_the_agent_says_is_kept_as_the_report(installed):
    reply = "## Mail\n\n| Application | Now |\n|---|---|\n| 3 | interview |\n"
    seen = {}

    def ran(argv, on_start, on_line, **kw):
        seen.update(kw)
        return 0, reply, ""

    p = make_pilot(installed, ran)
    p.start("mail")["thread"].join(10)
    assert p.state()["report"]["text"] == reply.strip() and p.report["title"] == "Check replies"
    assert seen["env"]["ELASTIC_MATCH_STEP"] == "mail"
    assert seen["env"]["ELASTIC_MATCH_DB"] == installed[1]


def test_a_score_run_that_scored_nothing_is_not_called_done(installed):
    installed[2].execute("UPDATE posts SET stage = 'needs_extraction'")
    installed[2].commit()
    p = make_pilot(installed, lambda *a, **kw: (0, "All done!", ""))
    p.start("score")["thread"].join(10)
    assert "nothing was scored" in p.feed[-1]["text"] and p.feed[-1]["kind"] == "bad"


def test_other_agents_score_and_claude_does_the_rest(installed):
    for name in ("codex", "antigravity"):
        use(installed, name)
        assert {s: runner.for_step(s).id for s in ("score", "write", "mail")} == {"score": name, "write": "claude", "mail": "claude"}
    use(installed, "gpt")
    with pytest.raises(ValueError):
        runner.for_step("score")


def test_an_agent_that_is_missing_is_said_so(installed, monkeypatch):
    monkeypatch.setattr(runner.shutil, "which", lambda exe: None)
    use(installed, "codex")
    p = make_pilot(installed)
    p.start("score")["thread"].join(10)
    assert "needs Codex" in p.feed[-1]["text"]


def test_a_process_gets_its_prompt_and_environment():
    code, out, _ = pilot.run_process([sys.executable, "-c", "import os, sys; print(os.environ['X'] + sys.stdin.read())"],
                                     lambda p: None, lambda s: None, stdin="ask", env={"X": "1"})
    assert (code, out.strip()) == (0, "1ask")


def test_a_save_command_reads_a_file_when_given_one(env, tmp_path, monkeypatch):
    from elastic_match import mail
    f = tmp_path / "m.json"
    f.write_text("[]", encoding="utf-8")
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"not json")))   # must be replaced by the file
    assert mail.main(["sort", "--db", env[1], "--input", str(f)]) == 0
    sys.stdin.close()
