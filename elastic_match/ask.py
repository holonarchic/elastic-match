"""Ask one of the owner's AI subscriptions a question from code, as if it were an API (decision 40).

    from elastic_match import ask
    a = ask.ask("Which of these ...? Reply with JSON.", agent="codex")
    a.json(), a.model

    python -m elastic_match.ask --agent claude "Say hi"      # a quick check that an agent is signed in

acpx (https://github.com/openclaw/acpx) starts the agent's own program under the owner's sign-in and hands back
what it said. This module makes that a plain question and answer:

  - the agent starts in an empty folder, can't use this project's files, and every permission it asks for is denied;
  - an answer is thrown away when the agent used any tool, because the prompts carry text strangers wrote;
  - API keys are taken out of its environment, so a call spends the subscription and never a paid key.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path

from elastic_match import db

AGENTS = {"claude": "Claude Code", "codex": "Codex", "antigravity": "Antigravity"}
INSTALL = "npm install -g acpx"
TIMEOUT_S = 600
API_KEYS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "CODEX_API_KEY", "GEMINI_API_KEY",
            "GOOGLE_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS")
_CLAUDE_TOOLS = ("Agent", "Bash", "Edit", "Glob", "Grep", "NotebookEdit", "PowerShell", "Read", "Skill", "Task",
                 "WebFetch", "WebSearch", "Write")


class AskError(RuntimeError):
    """No usable answer. str() is a short reason that is safe to show; `log` has the details."""

    def __init__(self, why: str, log: str = ""):
        super().__init__(why)
        self.log = log


@dataclass
class Answer:
    text: str
    model: str                               # what the agent says it ran, else the agent's id

    def json(self):
        """The JSON value in the answer, with or without a code fence or a sentence around it."""
        decoder = json.JSONDecoder()
        found = []
        i = 0
        while i < len(self.text):
            if self.text[i] in "[{":
                try:
                    value, i = decoder.raw_decode(self.text, i)
                    found.append(value)
                    continue
                except ValueError:
                    pass
            i += 1
        if not found:
            raise AskError("the answer held no JSON", self.text)
        return max(found, key=lambda v: len(json.dumps(v)))


def missing(agent: str) -> str | None:
    """What has to be installed before this agent can be asked, or None."""
    if shutil.which("acpx") is None:
        return f"acpx isn't installed: run `{INSTALL}` (it needs Node.js 22.13 or newer)"
    if agent == "antigravity" and shutil.which("agy") is None:
        return "Antigravity's command-line program (agy) isn't installed"
    return None


def _model(agent: str) -> str:
    with open(db.ROOT / "config" / "agents.toml", "rb") as f:
        return tomllib.load(f).get("models", {}).get("ask", {}).get(agent, "")


def command(agent: str, folder: str, model: str, timeout_s: int) -> list[str]:
    return [shutil.which("acpx") or "acpx", "--cwd", folder, "--format", "json", "--json-strict", "--deny-all",
            "--non-interactive-permissions", "deny", "--no-fs", "--no-terminal", "--allowed-tools", "",
            "--timeout", str(timeout_s), *(["--model", model] if model else []), agent, "exec", "--file", "-"]


def environment(agent: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k.upper() not in API_KEYS}
    env["NO_BROWSER"] = "1"                  # an unattended run must fail, not open a sign-in page
    if agent == "codex":
        env["INITIAL_AGENT_MODE"] = "read-only"
        env["CODEX_CONFIG"] = json.dumps({"web_search": "disabled"})
    return env


def _prepare(folder: Path, agent: str) -> None:
    """What the agent finds in its empty folder: Claude Code's own deny list, and how to start Antigravity."""
    if agent == "claude":
        (folder / ".claude").mkdir()
        (folder / ".claude" / "settings.json").write_text(json.dumps({"permissions": {"deny": list(_CLAUDE_TOOLS)}}),
                                                          encoding="utf-8")
    if agent == "antigravity":               # acpx's own entry wants a separate download; agy speaks ACP itself
        (folder / ".acpxrc.json").write_text(json.dumps({"agents": {"antigravity": {"argv": [shutil.which("agy") or "agy", "acp"]}}}),
                                             encoding="utf-8")


def read_stream(out: str) -> tuple[str, str | None, bool, str | None, str | None]:
    """acpx's JSON lines -> (text, model, used a tool, stop reason, error). Pure."""
    text, model, tool, stop, error = [], None, False, None, None
    for line in out.splitlines():
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if not isinstance(msg, dict):
            continue
        if msg.get("method") == "session/request_permission":
            tool = True
        if msg.get("method") == "session/update":
            update = (msg.get("params") or {}).get("update") or {}
            kind = update.get("sessionUpdate")
            if kind == "agent_message_chunk":
                text.append((update.get("content") or {}).get("text") or "")
            elif kind in ("tool_call", "tool_call_update"):
                tool = True
            elif kind == "config_option_update":
                model = _named_model(update) or model
        result = msg.get("result")
        if isinstance(result, dict):
            model = _named_model(result) or model
            stop = result.get("stopReason") or stop
        if isinstance(msg.get("error"), dict):
            error = str(msg["error"].get("message") or "error")
    return "".join(text), model, tool, stop, error


def _named_model(result: dict) -> str | None:
    for option in result.get("configOptions") or []:
        if isinstance(option, dict) and "model" in (option.get("category"), option.get("id")):
            return option.get("currentValue")
    return (result.get("models") or {}).get("currentModelId")


def ask(prompt: str, agent: str = "claude", *, model: str | None = None, timeout_s: int = TIMEOUT_S) -> Answer:
    if agent not in AGENTS:
        raise AskError(f"the agent must be one of {', '.join(AGENTS)}, not {agent!r}")
    if why := missing(agent):
        raise AskError(why)
    with tempfile.TemporaryDirectory(prefix="elastic-ask-", ignore_cleanup_errors=True) as folder:
        _prepare(Path(folder), agent)
        try:
            p = subprocess.run(command(agent, folder, _model(agent) if model is None else model, timeout_s), cwd=folder,
                               env=environment(agent), input=prompt, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=timeout_s + 60)
        except subprocess.TimeoutExpired as e:
            raise AskError(f"{AGENTS[agent]} took too long") from e
    text, ran, tool, stop, error = read_stream(p.stdout)
    said = [line for line in p.stdout.splitlines() if '"session/prompt"' not in line]      # the prompt holds the inventory
    log = "\n".join([f"exit {p.returncode}", p.stderr[-4000:], *said])[-12000:]
    if p.returncode == 3:
        raise AskError(f"{AGENTS[agent]} took too long", log)
    if tool or p.returncode == 5:
        raise AskError(f"{AGENTS[agent]} tried to use a tool, so its answer was thrown away", log)
    if p.returncode or error:
        signed_out = re.search(r"\bauth(entication|enticate|enticated|orized)?\b|unauthorized|sign(ed)? in|\blog ?in\b",
                               f"{error} {p.stderr}", re.I)
        raise AskError(f"{AGENTS[agent]} isn't signed in" if signed_out else f"{AGENTS[agent]} stopped with an error", log)
    if stop != "end_turn" or not text.strip():
        raise AskError(f"{AGENTS[agent]} gave no complete answer", log)
    return Answer(text, ran or agent)


def main(argv=None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="python -m elastic_match.ask")
    ap.add_argument("prompt")
    ap.add_argument("--agent", choices=list(AGENTS), default="claude")
    a = ap.parse_args(argv)
    try:
        r = ask(a.prompt, a.agent)
    except AskError as e:
        print(json.dumps({"status": "failed", "notes": str(e), "log": db.write_log("ask", a.agent, e.log) if e.log else None}))
        return 1
    print(json.dumps({"status": "ok", "model": r.model, "answer": r.text}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
