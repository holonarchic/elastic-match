# Elastic Match

An automated resume pipeline and personal brand engine. It sources job posts, applies with the best-fitting materials, A/B tests what improves callbacks, and keeps the portfolio, GitHub and public profiles consistent.

See [AGENTS.md](AGENTS.md) for the mandate and ground rules, [docs/](docs/) for the spec, decision log and development handoff.

## Working with agents

Claude Code, Codex and Antigravity can all work here. Edit only the shared files: rules in `AGENTS.md`, skills in `.agents/skills/`, helper roles in `.agents/roles/`, and models per agent in `config/agents.toml`. Then run `python scripts/sync_agents.py`, which rebuilds the copies each agent needs; the tests fail if you forget. The control room (`python -m elastic_match.ui`) still starts only Claude Code.

## Project alignment

- Tracker: [Jira project ELM](https://holonarchic.atlassian.net/jira/software/projects/ELM)
- Diagrams: [docs/diagrams/](docs/diagrams/)
- Manifest: [.alignment.yml](.alignment.yml)
