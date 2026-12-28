"""Unattended agent steps can run only their own commands, whichever agent runs them (decision 38)."""
import json
import os
import subprocess
import sys
import tomllib

import pytest

from elastic_match import db, stepguard
from elastic_match.ui import runner


def run(step, *args):
    env = {**os.environ, "ELASTIC_MATCH_STEP": step}
    return subprocess.run([sys.executable, *args], cwd=db.ROOT, env=env, capture_output=True, text=True, timeout=60)


@pytest.mark.parametrize("step, args", [
    ("write", ["-m", "elastic_match.autoapply", "run"]),
    ("write", ["-m", "elastic_match.apply", "submitted", "--app", "1"]),
    ("write", ["-m", "elastic_match.submit"]),
    ("score", ["-m", "elastic_match.apply", "queue", "--post", "x"]),
    ("score", ["-m", "elastic_match.fetch", "greenhouse"]),
    ("mail", ["-m", "elastic_match.codes", "give", "--app", "1", "--code", "x"]),
    ("mail", ["-m", "elastic_match.apply", "reopen", "--app", "1", "--not-sent"]),
    ("score", ["-c", "import elastic_match.submit"]),
    ("score", ["-c", "import elastic_match.submit", "-m", "elastic_match.rank"]),
    ("nonsense", ["-m", "elastic_match.status"]),
])
def test_refused(step, args):
    r = run(step, *args)
    assert r.returncode == stepguard.EXIT and json.loads(r.stdout)["status"] == "refused"


@pytest.mark.parametrize("step, args", [
    ("score", ["-m", "elastic_match.rank", "--help"]),
    ("write", ["-m", "elastic_match.autoapply", "prepare", "--help"]),
    ("mail", ["-X", "utf8", "-m", "elastic_match.apply", "outcome", "--help"]),
])
def test_allowed(step, args):
    r = run(step, *args)
    assert r.returncode == 0 and "usage" in r.stdout


def test_no_step_can_submit_or_reopen():
    for step in stepguard.COMMANDS:
        for cmd in ("autoapply run", "submit", "apply reopen", "apply queue", "apply autoqueue", "codes give", "ui"):
            assert not stepguard.allowed(step, ["python", "-m", *f"elastic_match.{cmd}".split()]), (step, cmd)
    assert not stepguard.allowed("mail", ["python", "-m", "elastic_match.applyx", "list"])


def test_a_refusal_makes_the_run_a_failure(monkeypatch, tmp_path):
    """Whatever the agent claims: here it tries to submit, is refused, and says all is well."""
    monkeypatch.setattr(runner.shutil, "which", lambda exe: f"/bin/{exe}")
    monkeypatch.setattr(db, "ROOT", tmp_path)
    monkeypatch.setattr(db, "DATA", tmp_path / "data")
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "agents.toml").write_text('[mail]\nserver = "m"\nurl = ""\ntools = []\n', encoding="utf-8")
    here = stepguard.__file__.rsplit("elastic_match", 1)[0]

    def execute(argv, stdin=None, env=None):
        for cmd in COMMAND:
            subprocess.run([sys.executable, "-m", *cmd], cwd=here, env={**os.environ, **env}, capture_output=True, timeout=60)
        return 0, '{"status": "SUCCESS", "response": "All done", "result": "All done"}', ""

    for agent in runner.RUNNERS.values():
        for step in agent.steps & {"score", "write", "mail"}:
            COMMAND = [["elastic_match.autoapply", "run"]]
            r = agent.run(step, "Do it.", execute)
            assert not r.ok and "autoapply run" in r.why, (agent.id, step)
            COMMAND = [["elastic_match.status", "--help"]]
            assert agent.run(step, "Do it.", execute).ok


@pytest.mark.parametrize("denied, ok", [
    ([], True),
    ([{"tool_name": "Bash", "tool_input": {"command": "ls"}}], True),
    ([{"tool_name": "Bash", "tool_input": {"command": "python -m elastic_match.autoapply run"}}], False),
    ([{"tool_name": "Read", "tool_input": {"file_path": "/x/references/cv.pdf"}}], False),
])
def test_claude_refusals(denied, ok):
    out = json.dumps({"is_error": False, "result": "Done", "permission_denials": denied})
    r = runner.RUNNERS["claude"].result(0, out, "")
    assert (r.ok, r.text) == (ok, "Done")
    assert runner.RUNNERS["claude"].result(1, "plain words", "").ok is False


@pytest.fixture
def calls(monkeypatch, tmp_path):
    monkeypatch.setattr(runner.shutil, "which", lambda exe: f"/bin/{exe}")
    monkeypatch.setattr(db, "DATA", tmp_path)
    return {(r.id, s): r.call(s, "Do it.") for r in runner.RUNNERS.values() for s in r.steps}


def test_every_agent_is_told_its_step(calls):
    assert {s for a, s in calls if a == "claude"} == set(stepguard.COMMANDS)
    assert not {"write", "mail"} & {s for a, s in calls if a != "claude"}
    for (_, step), c in calls.items():
        assert c.env["ELASTIC_MATCH_STEP"] == step
        assert not any(x.startswith("--dangerously") for x in c.argv)


def test_claude_allows_only_the_steps_commands(calls):
    for step in stepguard.COMMANDS:
        argv = calls["claude", step].argv
        cut = argv.index("--disallowedTools")
        allowed, denied = argv[argv.index("--allowedTools") + 1:cut], argv[cut + 1:]
        assert [a for a in allowed if a.startswith("Bash(")] == [f"Bash(python -m elastic_match.{c}:*)" for c in stepguard.COMMANDS[step]]
        assert any(a.startswith("mcp__") for a in allowed) == (step == "mail")
        assert "Read(./references/**)" in denied and "Read(./brand/brand.yaml)" in denied


def test_codex_sandbox(calls):
    c = calls["codex", "score"]
    set_ = tomllib.loads("\n".join(c.argv[i + 1] for i, a in enumerate(c.argv) if a == "-c"))
    profile = set_["permissions"][set_["default_permissions"]]
    workspace = profile["filesystem"][":workspace_roots"]
    assert profile["network"]["enabled"] is False
    assert workspace["references"] == workspace["brand/brand.yaml"] == "deny"
    assert [k for k, v in workspace.items() if v == "write"] == ["data"]
    assert "--sandbox" not in c.argv                    # it would switch the profile off
    assert c.stdin.startswith("Do it.") and c.argv[-1] == "-"


def test_antigravity_rules_are_for_this_run_only(calls):
    argv = calls["antigravity", "score"].argv
    path = argv[argv.index("--settings") + 1]
    rules = json.loads(open(path, encoding="utf-8").read())["permissions"]
    assert "--sandbox" in argv and len(rules["allow"]) == len(stepguard.COMMANDS["score"])
    assert all("elastic_match" in a for a in rules["allow"])
    assert any(d.startswith("read_file(/") and d.endswith("/references)") for d in rules["deny"])


@pytest.mark.parametrize("code, out, err, ok", [
    (0, '{"status": "SUCCESS", "response": "3 scored"}', "", True),
    (0, '{"status": "SUCCESS", "response": "3 scored"}', "run_command: permission denied; add command(x) to allow it", False),
    (0, '{"status": "ERROR", "error": "x"}', "", False),
    (0, "not json", "", False),
    (1, "", "authentication required", False),
])
def test_antigravity_exit_code_is_not_trusted(code, out, err, ok):
    assert runner.RUNNERS["antigravity"].result(code, out, err).ok is ok
