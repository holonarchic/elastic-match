"""Starting an agent for the steps that need one (decisions 36 and 38).

Scoring asks through elastic_match.score instead (decision 39). These run an agent the owner has installed, on the owner's own
sign-in. `[agent] runner` in config/settings.toml picks it. An agent runs only the steps it lists here; Claude
Code does the others.

What a step may do is decided by elastic_match.stepguard, for every agent. Each adapter adds what its agent
can enforce itself:

    claude       allows only the step's commands; can't open the private files
    codex        sandbox: no network, writes only under data/, can't open the private files
    antigravity  sandbox: no network; approves only the step's commands; can't open the private files or
                 change the code
"""
from __future__ import annotations

import json
import os
import re
import shutil
import tomllib
from dataclasses import dataclass, field

from elastic_match import db, stepguard

SCRATCH = "data/agent-io"                   # where a background session puts JSON for a command
PRIVATE = ("references", "brand/brand.yaml", "brand/brand.draft.yaml", "brand/answers.yaml", ".env",
           "portfolio/developerFolio/.env")
CODE = ("elastic_match", "config", "scripts", "templates", "tests", ".agents", ".claude", ".codex", ".git")
REFUSALS = f"{SCRATCH}/refused.txt"       # commands stepguard turned down in this run
DEFAULT = "claude"


class UnknownRunner(ValueError):
    """`[agent] runner` names an agent there is no adapter for."""


@dataclass
class Call:
    argv: list[str]
    env: dict[str, str]
    stdin: str | None = None


@dataclass
class Result:
    ok: bool
    text: str = ""                          # what the agent said, for the report
    why: str = ""                           # when not ok: a short reason for the feed
    log: str = ""


@dataclass
class Runner:
    id: str
    title: str
    exe: str
    steps: frozenset = field(default_factory=lambda: frozenset(stepguard.COMMANDS))

    def installed(self) -> bool:
        return shutil.which(self.exe) is not None

    def call(self, step: str, prompt: str, db_path=None) -> Call | None:
        """The command that runs a step, or None when the agent isn't installed."""
        exe = shutil.which(self.exe)
        if exe is None:
            return None
        prompt += (f" If your shell refuses a heredoc or pipe holding JSON, write it to a file under {SCRATCH}/ and add "
                   f"--input FILE. Tell each subagent this.")
        call = self.build(exe, step, prompt)
        call.env["ELASTIC_MATCH_STEP"] = step
        call.env["ELASTIC_MATCH_REFUSALS"] = str(db.ROOT / REFUSALS)
        if db_path:
            call.env["ELASTIC_MATCH_DB"] = os.path.abspath(db_path)
        return call

    def run(self, step: str, prompt: str, execute, db_path=None) -> Result | None:
        """Run a step with execute(argv, stdin=, env=) -> (code, out, err). None when the agent isn't installed."""
        call = self.call(step, prompt, db_path)
        if call is None:
            return None
        shutil.rmtree(db.ROOT / SCRATCH, ignore_errors=True)
        (db.ROOT / SCRATCH).mkdir(parents=True, exist_ok=True)
        code, out, err = execute(call.argv, stdin=call.stdin, env=call.env)
        r = self.result(code, out, err)
        r.log = err or out
        try:
            refused = sorted(set((db.ROOT / REFUSALS).read_text(encoding="utf-8").splitlines()))
        except OSError:
            refused = []
        if refused:
            r.ok, r.why = False, f"it tried to run what this step may not: {', '.join(refused)[:200]}"
        return r

    def build(self, exe: str, step: str, prompt: str) -> Call:
        raise NotImplementedError

    def result(self, code: int, out: str, err: str) -> Result:
        return Result(True, out.strip()) if code == 0 else Result(False, out.strip(), "it stopped with an error")


class Claude(Runner):
    def build(self, exe, step, prompt):
        mail = _mail() if step == "mail" else None
        allowed = ["Agent", "Task", "Read", f"Write({SCRATCH}/**)", f"Edit({SCRATCH}/**)",
                   *([f"mcp__{mail['server']}__{t}" for t in mail["tools"]] if mail else []),
                   *[f"Bash(python -m elastic_match.{c}:*)" for c in stepguard.COMMANDS[step]]]
        denied = [f"Read(./{p})" for p in PRIVATE] + ["Read(./references/**)"]
        return Call([exe, "-p", prompt, "--output-format", "json", "--allowedTools", *allowed,
                     "--disallowedTools", *denied], {})

    def result(self, code, out, err):
        # Refusals are normal here (a heredoc, a look around); only one for a command off the step's list,
        # or for a private file, says the run went wrong.
        try:
            data = json.loads(out)
        except ValueError:
            data = None
        if not isinstance(data, dict):
            return super().result(code, out, err)
        text = str(data.get("result") or "").strip()
        if code or data.get("is_error"):
            return Result(False, text, "it stopped with an error")
        asked = json.dumps([d.get("tool_input") for d in data.get("permission_denials") or [] if isinstance(d, dict)])
        if re.search(r"elastic_match\.(autoapply run|submit|codes|ui)\b|references[/\\]|brand\.yaml|answers\.yaml|\.env\b", asked):
            return Result(False, text, "it was refused something off its task")
        return Result(True, text)


class Codex(Runner):
    def build(self, exe, step, prompt):
        workspace = {".": "read", "data": "write", **{p: "deny" for p in PRIVATE}}
        files = f'{{":root"="read", ":workspace_roots"={_inline(workspace)}}}'
        # A permission profile, not --sandbox: the two don't combine, and only a profile can deny reads.
        return Call([exe, "exec", "-c", 'default_permissions="elastic-step"',
                     "-c", f"permissions.elastic-step.filesystem={files}",
                     "-c", "permissions.elastic-step.network={enabled=false}",
                     "--web-search", "disabled", "--ephemeral", "-"], {}, stdin=prompt)


class Antigravity(Runner):
    def build(self, exe, step, prompt):
        root = re.sub(r"^[A-Za-z]:", "", db.ROOT.as_posix())       # it drops drive letters before matching
        modules = [f"python -m elastic_match.{c}" for c in stepguard.COMMANDS[step]]
        # Windows shells match the whole line as one regex; elsewhere a rule matches word by word from the start.
        allow = ([f"command(regex:{re.escape(m).replace(chr(92) + ' ', ' ')}( .*)?)" for m in modules] if os.name == "nt"
                 else [f"command({m})" for m in modules])
        deny = [f"read_file({root}/{p})" for p in PRIVATE] + [f"write_file({root}/{p})" for p in CODE]
        settings = db.DATA / f"agent-settings-{step}.json"       # for this run only; the person's own settings stay as they are
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text(json.dumps({"permissions": {"allow": allow, "deny": [*deny, "mcp(*)"]}}, indent=1), encoding="utf-8")
        return Call([exe, "-p", prompt, "--sandbox", "--settings", str(settings), "--output-format", "json",
                     "--print-timeout", "60m"], {})

    def result(self, code, out, err):
        # It exits 0 even when it was refused something, and says so on stderr.
        try:
            data = json.loads(out)
        except ValueError:
            data = {}
        text = str(data.get("response") or "").strip()
        if code or data.get("status") != "SUCCESS":
            return Result(False, text, "it stopped with an error")
        if re.search(r"permission|denied|not allowed|blocked", err, re.I):
            return Result(False, text, "it was refused something it asked to do")
        return Result(True, text)


def _inline(d: dict) -> str:
    return "{" + ", ".join(f"{json.dumps(k)}={json.dumps(v)}" for k, v in d.items()) + "}"


def _mail() -> dict:
    with open(db.ROOT / "config" / "agents.toml", "rb") as f:
        return tomllib.load(f)["mail"]


RUNNERS = {r.id: r for r in (
    Claude("claude", "Claude Code", "claude"),
    # Score only, until the refusals below have been seen to hold with each agent signed in (decision 38).
    Codex("codex", "Codex", "codex", frozenset({"score", "select"})),
    Antigravity("antigravity", "Antigravity", "agy", frozenset({"score", "select"})),
)}


def title(step: str) -> str:
    """Its name for the page, which must load even when the setting is wrong."""
    try:
        return for_step(step).title
    except UnknownRunner:
        return "An unknown agent"


def for_step(step: str) -> Runner:
    """The chosen agent, or Claude Code for a step the chosen one doesn't run."""
    name = db.settings().get("agent", {}).get("runner", DEFAULT)
    if name not in RUNNERS:
        raise UnknownRunner(f"[agent] runner must be one of {', '.join(RUNNERS)}, not {name!r}")
    chosen = RUNNERS[name]
    return chosen if step in chosen.steps else RUNNERS[DEFAULT]
