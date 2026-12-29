"""The generated agent files match their shared sources (decision 37)."""
import importlib.util
import json
import re
import shutil
import tomllib
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("sync_agents", ROOT / "scripts" / "sync_agents.py")
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)

ROLES = sorted(p.stem for p in (ROOT / ".agents/roles").glob("*.md"))
SKILLS = sorted(p.parent.name for p in (ROOT / ".agents/skills").glob("*/SKILL.md"))


def front(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8").split("---\n")[1])


@pytest.fixture
def copy(tmp_path):
    for d in (".agents", ".claude/agents", ".claude/skills", ".codex"):
        shutil.copytree(ROOT / d, tmp_path / d)
    (tmp_path / "config").mkdir()
    shutil.copy(ROOT / "config/agents.toml", tmp_path / "config")
    return tmp_path


def test_nothing_is_stale():
    assert sync.stale(ROOT, sync.build(ROOT)) == ([], []), "run: python scripts/sync_agents.py"


def test_an_edited_copy_is_caught_and_restored(copy):
    f = copy / ".claude/skills/coordinator/SKILL.md"
    f.write_text(f.read_text(encoding="utf-8").replace("Coordinator", "Conductor"), encoding="utf-8")
    assert sync.main(["--check"], copy) == 1
    assert sync.main([], copy) == 0
    assert sync.main(["--check"], copy) == 0


def test_windows_line_endings_are_not_drift(copy):
    f = copy / ".codex/agents/post-ranker.toml"
    f.write_bytes(f.read_bytes().replace(b"\n", b"\r\n"))
    assert sync.main(["--check"], copy) == 0


def test_a_removed_role_takes_its_copies_with_it_but_not_other_files(copy):
    (copy / ".agents/roles/post-ranker.md").unlink()
    own = copy / ".claude/agents/mine.md"
    own.write_text("---\nname: mine\n---\n", encoding="utf-8")
    assert sync.main(["--check"], copy) == 1
    assert sync.main([], copy) == 0
    assert not (copy / ".codex/agents/post-ranker.toml").exists() and own.exists()


def test_every_agent_gets_every_role_with_the_same_instructions():
    for name in ROLES:
        body = (ROOT / f".agents/roles/{name}.md").read_text(encoding="utf-8").split("---\n", 2)[2]
        steps = body.replace("{model}", "M").strip()
        with open(ROOT / f".codex/agents/{name}.toml", "rb") as f:
            codex = tomllib.load(f)
        assert codex["name"] == name and codex["description"]
        for text in (codex["developer_instructions"], (ROOT / f".claude/agents/{name}.md").read_text(encoding="utf-8"),
                     (ROOT / f".agents/agents/{name}.md").read_text(encoding="utf-8")):
            assert steps in re.sub(r"--model \S+", "--model M", text), name
        assert front(ROOT / f".agents/agents/{name}.md")["tools"]
        assert front(ROOT / f".claude/agents/{name}.md")["tools"]


def test_scores_are_saved_under_the_model_that_ran():
    labels = {re.search(r"rank save --model (\S+)", (ROOT / f).read_text(encoding="utf-8"))[1]
              for f in (".claude/agents/post-ranker.md", ".codex/agents/post-ranker.toml", ".agents/agents/post-ranker.md")}
    assert len(labels) == 3


def test_skills_kept_quiet_for_one_agent_are_quiet_for_all():
    for name in SKILLS:
        meta = front(ROOT / f".agents/skills/{name}/SKILL.md")
        policy = ROOT / f".agents/skills/{name}/agents/openai.yaml"
        assert bool(meta.get("disable-model-invocation")) == policy.exists(), name
        if policy.exists():
            assert yaml.safe_load(policy.read_text(encoding="utf-8")) == {"policy": {"allow_implicit_invocation": False}}
            assert "Don't load it unless" in meta["description"]


def test_shared_files_name_no_single_agent():
    tied = re.compile(r"mcp__|run_in_background|\.claude/|\.codex/|CLAUDE\.md|\bClaude\b|\bCodex\b|--model (sonnet|haiku|opus)|[A-Z]:\\", re.I)
    for p in [*(ROOT / ".agents/skills").glob("*/SKILL.md"), *(ROOT / ".agents/roles").glob("*.md")]:
        assert not tied.search(p.read_text(encoding="utf-8")), p


def test_all_rules_are_in_the_shared_file():
    assert (ROOT / "CLAUDE.md").read_text(encoding="utf-8").strip() == "@AGENTS.md"
    logged = set(re.findall(r"^\| (\d+) \|", (ROOT / "docs/decisions.md").read_text(encoding="utf-8"), re.M))
    listed = set(re.findall(r"^(\d+)\. ", (ROOT / "AGENTS.md").read_text(encoding="utf-8"), re.M))
    assert logged <= listed


def test_mail_server_is_written_once_it_has_an_address(copy):
    assert not (ROOT / ".codex/config.toml").exists() or tomllib.loads((ROOT / "config/agents.toml").read_text(encoding="utf-8"))["mail"]["url"]
    cfg = copy / "config/agents.toml"
    cfg.write_text(re.sub(r'(?m)^url = ".*"$', 'url = "https://mail.example/mcp"', cfg.read_text(encoding="utf-8")), encoding="utf-8")
    assert sync.main([], copy) == 0
    server = tomllib.loads((copy / ".codex/config.toml").read_text(encoding="utf-8"))["mcp_servers"]["jobs-gmail"]
    other = json.loads((copy / ".agents/mcp_config.json").read_text(encoding="utf-8"))["mcpServers"]["jobs-gmail"]
    assert server["url"] == other["serverUrl"] == "https://mail.example/mcp"
    assert server["enabled_tools"] == other["enabledTools"] and not any("send" in t for t in server["enabled_tools"])
