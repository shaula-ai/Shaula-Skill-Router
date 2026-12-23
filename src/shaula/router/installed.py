"""The skills already installed on this machine, for Claude Code and for Codex.

    python -m shaula.router.installed        list what is found, as JSON

They are searched before any catalog: a skill that is already here needs no download, and a
request it answers never leaves the machine. Only each SKILL.md's name and description are read;
nothing is run, changed or sent.

Where they are looked for:

    Claude Code   ~/.claude/skills, ~/.claude/plugins/cache (installed plugins),
                  ~/.claude/plugins/synced (plugins the desktop app keeps in step with the account),
                  .claude/skills in the working folder and the folders above it
    Codex         ~/.codex/skills, ~/.agents/skills, ~/.codex/plugins/cache (installed plugins),
                  .agents/skills and .codex/skills in the working folder and the folders above it
    yours         every folder in SHAULA_SKILL_DIRS (separated like PATH)

Marketplace snapshots (plugins that are offered but not installed) are not read.
"""
import json
import os
import sys
from pathlib import Path

from . import user_skills

MOST = 3000                 # skills taken from one machine
_DEPTH = 6                  # folders below a root: marketplace/plugin/version/skills/name
_SKIP = {"node_modules", ".git", "__pycache__", ".venv", "venv", ".trash"}   # .trash: deleted skills
_OURS = {"shaula-skill-router", "shaula-write-triggers"}   # the skills that call this search
_ABOVE = 6                  # how far above the working folder a project's skills are looked for


def roots(home=None, cwd=None, env=None):
    """(folder, agent) for every place skills are installed, most specific first."""
    home = Path(home) if home else Path.home()
    env = os.environ if env is None else env
    found = []
    try:
        folder = Path(cwd) if cwd else Path.cwd()
        for _ in range(_ABOVE):
            found += [(folder / ".claude" / "skills", "claude"), (folder / ".agents" / "skills", "codex"),
                      (folder / ".codex" / "skills", "codex")]
            if (folder / ".git").exists() or folder.parent == folder or folder == home:
                break
            folder = folder.parent
    except OSError:
        pass
    found += [(home / ".claude" / "skills", "claude"), (home / ".claude" / "plugins" / "cache", "claude"),
              (home / ".claude" / "plugins" / "synced", "claude"), (home / ".codex" / "skills", "codex"), (home / ".agents" / "skills", "codex"),
              (home / ".codex" / "plugins" / "cache", "codex")]
    found += [(Path(extra).expanduser(), "other")
              for extra in (env.get("SHAULA_SKILL_DIRS") or "").split(os.pathsep) if extra.strip()]
    return found


def _skill_files(root):
    """Every SKILL.md up to _DEPTH folders below root; a skill's own subfolders are not entered."""
    base = len(Path(root).parts)
    for folder, names, files in os.walk(root):
        names[:] = sorted(name for name in names if name not in _SKIP)
        if "SKILL.md" in files:
            names[:] = []
            yield Path(folder) / "SKILL.md"
        elif len(Path(folder).parts) - base >= _DEPTH:
            names[:] = []


def find(home=None, cwd=None, env=None):
    """One entry per installed skill: name, description, where its SKILL.md is, and which agents
    have it (`installed`). The same skill installed twice, or for both agents, is one entry."""
    skills = {}
    for root, agent in roots(home, cwd, env):
        if not root.is_dir():
            continue
        for path in _skill_files(root):
            try:
                with path.open(encoding="utf8", errors="replace") as stream:
                    meta = user_skills.front_matter(stream.read(1 << 16))
            except (OSError, ValueError):
                continue
            if meta["name"] in _OURS or not meta["description"].strip():
                continue
            key = (meta["name"].casefold(), " ".join(meta["description"].split()).casefold())
            if key not in skills:
                if len(skills) >= MOST:
                    return list(skills.values())
                skills[key] = {**meta, "source": {"path": str(path)}, "installed": []}
            if agent not in skills[key]["installed"]:
                skills[key]["installed"].append(agent)
    return list(skills.values())


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print(json.dumps([{"name": s["name"], "installed": s["installed"], "path": s["source"]["path"]} for s in find()],
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
