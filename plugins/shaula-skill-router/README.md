# Shaula Skill Router plugin

Lets an agent find the skill that fits a task among the skills already installed on the machine,
for Claude Code and for Codex. The search runs on the machine. The plugin adds:

- the `shaula` MCP server (`search_skills`, `get_skill`, `list_variants`), which runs on your
  machine;
- the skill `shaula-skill-router`, which teaches the agent when to search and how to read the
  results;
- the skill `shaula-write-triggers`, which teaches it to write trigger phrases for skills you add
  yourself.

The same folder is a plugin for Claude Code and for Codex.

## Before you install

The plugin starts the command `shaula-mcp`, so the Python package has to be on the machine first,
and `shaula-mcp` has to be on `PATH`:

```bash
pip install "shaula-skill-router[mcp]"          # small: no model, about 80 MB
pip install "shaula-skill-router[mcp,onnx]"     # or with the compressed search model: about 337 MB, plus a 265 MB model folder
pip install "shaula-skill-router[mcp,local]"    # or with the full search model, about 2 GB
```

If the agent started before `shaula-mcp` was on `PATH`, the server shows as failed. Claude Code
then waits 15 minutes before it tries again, also after a restart.

Without a model, installed skills are matched by keyword: a request has to share words with a
skill's name or description, and up to five skills come back as one line each. With a model,
closeness in meaning, across Chinese and English, counts as well. The compressed model needs no PyTorch; it is a
folder made once with `benchmark/make_onnx_model.py` and named in `SHAULA_ONNX_MODEL`. The
repository's `README.md` says how to make it and what was measured.

The skills are looked for in `~/.claude/skills`, `~/.codex/skills`, `~/.agents/skills`, the plugins
installed for Claude Code and for Codex, the `.claude/skills`, `.agents/skills` and `.codex/skills`
folders of the project you work in, and every folder named in `SHAULA_SKILL_DIRS`. Skills added
with `shaula-add` are searched too. With a model, an index in `~/.shaula/indices`
(`shaula-get-index SOURCE --sha256 HEX`, or `shaula-build-index`) is searched as well.

The server answers the agent within a few seconds. With a model installed it loads in a process
of its own meanwhile, so only the first search of a session waits for it; later ones take well
under a second.

## Claude Code

```
/plugin marketplace add shaula-ai/Shaula-Skill-Router
/plugin install shaula-skill-router@shaula
```

## Codex

```bash
codex plugin marketplace add shaula-ai/Shaula-Skill-Router
codex plugin add shaula-skill-router@shaula
```

## Update

Run `pip install --upgrade shaula-skill-router`, then update the plugin and restart the agent:

```bash
claude plugin marketplace update shaula
claude plugin update shaula-skill-router@shaula
```

```bash
codex plugin marketplace upgrade shaula
codex plugin add shaula-skill-router@shaula
```

## Have the agent look for a skill before every task

Asked to find a skill, the agent searches. Given a task and no word about skills, it often starts
without searching. To have it look first, add this to `AGENTS.md` (Codex) or `CLAUDE.md` (Claude
Code):

```
Before you start a task, other than a quick question or a small edit, use the shaula-skill-router
skill to look for an installed skill that covers it.
```

## Claude Desktop, Cursor and other MCP clients

These take the server without the plugin. Add it to the client's MCP settings
(`claude_desktop_config.json` for Claude Desktop):

```json
{
  "mcpServers": {
    "shaula": { "command": "shaula-mcp" }
  }
}
```

Copy the two folders under `skills/` into the client's skills directory if it has one.

ChatGPT and claude.ai in the browser reach an MCP server from the provider's cloud, so a server on
your own machine is out of their reach.

## What it sends where

A search runs on your machine: only each skill's name and description are read, and nothing about
them or about the request is sent anywhere. `shaula-mcp --no-installed` leaves the installed
skills out. `shaula-mcp --external` (off unless you start the server with it) adds three tools
that do use the network: two send keywords, or a repository and a skill's name, to skills.sh, and
one fetches a skill from GitHub to scan it. This version sends no usage data: it has no report
address (`docs/usage-data.md` in the repository). Skills are written by third parties: read one
before following it. See `SECURITY.md` in the repository.
