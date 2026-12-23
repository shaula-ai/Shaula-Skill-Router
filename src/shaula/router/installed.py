"""The skills already installed on this machine, for Claude Code and for Codex.

    shaula-installed                         list what is found, as JSON

They are searched before any catalog: a skill that is already here needs no download, and a
request it answers never leaves the machine. Only each SKILL.md's name and description are read;
nothing is run, changed or sent.

Where they are looked for:

    Claude Code   ~/.claude/skills, ~/.claude/plugins/cache (installed plugins),
                  ~/.claude/plugins/synced (plugins the desktop app keeps in step with the account),
                  .claude/skills in the working folder and the folders above it
    Codex         ~/.codex/skills, ~/.agents/skills, ~/.codex/plugins/cache (installed plugins),
                  .agents/skills and .codex/skills in the working folder and the folders above it
    yours         every folder in SHAULA_SKILL_DIRS (separated like PATH; a relative path is a folder
                  of the project)

Marketplace snapshots (plugins that are offered but not installed) are not read.
"""
import argparse
import os
import sys
from pathlib import Path

from . import safety, user_skills

MOST = {False: 3000, True: 500}            # skills taken: the user's own, and those of the project worked in
_FOLDERS = {False: 100_000, True: 2_000}   # folders looked into for them
_DEPTH = 6                  # folders below a root: marketplace/plugin/version/skills/name
_SKIP = {"node_modules", ".git", "__pycache__", ".venv", "venv", ".trash"}   # .trash: deleted skills
_OURS = {"shaula-skill-router", "shaula-write-triggers"}   # the skills that call this search
_ABOVE = 6                  # how far above the working folder a project's skills are looked for


def roots(home=None, cwd=None, env=None):
    """(folder, agent, project) for every place skills are installed: the user's own places, the ones
    named in SHAULA_SKILL_DIRS, then those of the project worked in (project=True), which someone
    else may have filled. A relative entry of SHAULA_SKILL_DIRS is one of the project's."""
    home = Path(home) if home else Path.home()
    env = os.environ if env is None else env
    own = [(home / ".claude" / "skills", "claude"), (home / ".claude" / "plugins" / "cache", "claude"),
           (home / ".claude" / "plugins" / "synced", "claude"), (home / ".codex" / "skills", "codex"), (home / ".agents" / "skills", "codex"),
           (home / ".codex" / "plugins" / "cache", "codex")]
    found, named = [], []
    for extra in (env.get("SHAULA_SKILL_DIRS") or "").split(os.pathsep):
        extra = os.path.expanduser(extra.strip())
        try:                                  # a relative one means another folder in every project worked in
            if extra:                         # Python 3.13 no longer calls \\x absolute on Windows
                (own if os.path.isabs(extra) or extra[0] in "/\\" else named).append((Path(os.path.abspath(extra)), "other"))
        except OSError:                       # the working folder was deleted
            pass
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
    return [(*root, False) for root in own] + [(*root, True) for root in found + named]


def _real(path):
    return os.path.normcase(os.path.realpath(path))


def _within(path, folder):
    return (path + os.sep).startswith(folder.rstrip(os.sep) + os.sep)


def _skill_files(root, left, project=False):
    """Every SKILL.md up to _DEPTH folders below root; a skill's own subfolders are not entered. A
    link to a folder is followed once, and never back up to a folder it lies in. `left` counts down
    the folders that may still be looked into."""
    followed, waiting = set(), [(str(root), 0)]
    while waiting and left[project]:
        folder, depth = waiting.pop()
        left[project] -= 1
        if not left[project]:
            print(f"Only {_FOLDERS[project]} folders were looked into for skills{' of this project' if project else ''}; "
                  f"the rest of {safety.printable(root)} was left out.", file=sys.stderr)
        try:
            entries = sorted(os.scandir(folder), key=lambda entry: entry.name, reverse=True)
        except OSError:
            continue
        if any(entry.name == "SKILL.md" for entry in entries) and os.path.isfile(os.path.join(folder, "SKILL.md")):
            yield Path(folder) / "SKILL.md"
            continue
        if depth >= _DEPTH:
            continue
        for entry in entries:
            try:
                if entry.name in _SKIP or not entry.is_dir():
                    continue
                if safety.is_link(entry.path):
                    target = _real(entry.path)
                    if target in followed or _within(_real(folder), target):
                        continue
                    followed.add(target)
            except OSError:                   # a link this system cannot follow
                continue
            waiting.append((entry.path, depth + 1))


def find(home=None, cwd=None, env=None):
    """One entry per installed skill: name, description, where its SKILL.md is, and which agents
    have it (`installed`). The same skill installed twice, or for both agents, is one entry, with the
    files of the others in `copies`. A skill of the project worked in (`project`) with the words of
    one of the user's own is a second one."""
    skills, files, left, count, full = {}, {}, dict(_FOLDERS), {False: 0, True: 0}, set()
    places = roots(home, cwd, env)
    theirs = [_real(root) for root, _, project in places if project]
    walked = {}
    for root, agent, project in places:
        if not os.path.isdir(root):
            continue
        if _real(root) in walked:             # the user's own folder is the project's as well, or named twice
            for skill in walked[_real(root)]:
                if agent not in skill["installed"]:
                    skill["installed"].append(agent)
            continue
        inside = walked[_real(root)] = []
        # A folder the user named may hold the project; what lies in the project's own places is
        # still the project's, unless the user named that very place.
        around = [] if project or agent != "other" else [place for place in theirs if not _within(_real(root), place)]
        for path in _skill_files(root, left, project):
            try:
                str(path).encode("utf8")      # a folder name that is no text could not be sent in a reply
                real = _real(path)
                if real in files:             # found before, through a link or another place
                    inside.append(files[real])
                    if agent not in files[real]["installed"]:
                        files[real]["installed"].append(agent)
                    continue
                with path.open(encoding="utf8", errors="replace") as stream:
                    meta = user_skills.front_matter(stream.read(1 << 16))
            except (OSError, ValueError):
                continue
            if meta["name"] in _OURS or not meta["description"].strip():
                continue
            whose = project or any(_within(real, place) for place in around)
            key = (whose, meta["name"].casefold(), " ".join(meta["description"].split()).casefold())
            if key not in skills:
                if count[whose] >= MOST[whose]:
                    if whose not in full:
                        print(f"Only the first {MOST[whose]} skills {'of this project' if whose else 'on this machine'} "
                              "are searched.", file=sys.stderr)
                        full.add(whose)
                    if whose == project:
                        break
                    continue
                count[whose] += 1
                skills[key] = {**meta, "source": {"path": str(path)}, "installed": [], **({"project": True} if whose else {})}
            else:
                skills[key].setdefault("copies", []).append(str(path))
            files[real] = skills[key]
            inside.append(skills[key])
            if agent not in skills[key]["installed"]:
                skills[key]["installed"].append(agent)
    return sorted(skills.values(), key=lambda skill: bool(skill.get("project")))


def main():
    argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter).parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print(safety.as_json([{"name": s["name"], "installed": s["installed"], "path": s["source"]["path"],
                           **({"project": True} if s.get("project") else {})} for s in find()]))


if __name__ == "__main__":
    main()
