"""What an unattended agent step may run (decision 38).

The control room starts an agent for some steps and sets ELASTIC_MATCH_STEP to the step's name. Agents and
everything they start inherit it, and importing this package then refuses any `python -m elastic_match.*`
command that isn't on the step's list. So the limit is the same whichever agent runs. The agent's own
permission settings (elastic_match/ui/runner.py) are a second layer.

It guards against a model wandering off its task or being talked into something by a posting or an email. It
isn't a sandbox: a process that clears the variable gets around it.
"""
from __future__ import annotations

import json
import os
import sys

# step -> command prefixes after "python -m elastic_match."
COMMANDS = {
    "score": ("extract", "normalize", "dedupe", "tag", "rank", "status"),
    "write": ("apply list", "apply resume", "resume", "answers", "autoapply prepare", "autoapply settle", "status"),
    "select": (),               # scripts/compare_agents.py: files only
    "mail": ("mail", "apply list", "apply outcome", "apply submitted", "apply silence", "status"),
}
EXIT = 77


def command(argv: list[str]) -> list[str] | None:
    """["apply", "list", ...] from a full `python -m elastic_match.apply list ...` command line, else None."""
    for i, arg in enumerate(argv[:-1]):
        if arg == "-m":
            package, _, module = argv[i + 1].partition(".")
            return [module, *argv[i + 2:]] if package == "elastic_match" and module else None
        if arg == "-c":
            return None
    return None


def allowed(step: str, argv: list[str]) -> bool:
    cmd = command(argv)
    return cmd is not None and any(cmd[:len(p)] == p for p in (c.split() for c in COMMANDS.get(step, ())))


def enforce() -> None:
    step = os.environ["ELASTIC_MATCH_STEP"]
    if not allowed(step, sys.orig_argv):
        if log := os.environ.get("ELASTIC_MATCH_REFUSALS"):       # so the control room doesn't call the run a success
            try:
                with open(log, "a", encoding="utf-8") as f:
                    f.write(" ".join((command(sys.orig_argv) or ["other code"])[:2]) + "\n")
            except OSError:
                pass
        print(json.dumps({"status": "refused", "notes": f"the unattended {step!r} step may not run this command"}))
        raise SystemExit(EXIT)
