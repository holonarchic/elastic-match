# Elastic Match

An automated resume pipeline and personal brand engine. It sources job posts, applies with the best-fitting materials, A/B tests what improves callbacks, and keeps the portfolio, GitHub and public profiles consistent.

See [AGENTS.md](AGENTS.md) for the mandate and ground rules, [docs/](docs/) for the spec, decision log and development handoff.

## Working with agents

Claude Code, Codex and Antigravity can all work here. Edit only the shared files: rules in `AGENTS.md`, skills in `.agents/skills/`, helper roles in `.agents/roles/`, and models per agent in `config/agents.toml`. Then run `python scripts/sync_agents.py`, which rebuilds the copies each agent needs; the tests fail if you forget. CI checks this too. To check before each commit, run `git config core.hooksPath .githooks` once.

The control room (`python -m elastic_match.ui`) starts Claude Code unless `[agent] runner` in `config/settings.toml` says `codex` or `antigravity`. Whichever you pick scores the jobs; Claude Code still does the resumes and the mail.

Scoring asks that subscription through [acpx](https://github.com/openclaw/acpx), so install it once: `npm install -g acpx` (Node.js 22.13 or newer). Check a sign-in with `python -m elastic_match.ask --agent claude "Say hi"` (or `codex`, `antigravity`), and score a few jobs with `python -m elastic_match.score posts --limit 3`.

`python scripts/compare_agents.py` gives each installed agent the same small job on a copy of the database: see [docs/agent-comparison.md](docs/agent-comparison.md).

## Project alignment

- Tracker: [Jira project ELM](https://holonarchic.atlassian.net/jira/software/projects/ELM)
- Diagrams: [docs/diagrams/](docs/diagrams/)
- Manifest: [.alignment.yml](.alignment.yml)
